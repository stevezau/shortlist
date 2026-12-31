"""What a person's row wants that no library holds, filed as request demand."""

from __future__ import annotations

from typing import NamedTuple

from loguru import logger

from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.models import (
    Candidate,
    MediaType,
    PickPool,
    PoolTitle,
    RequestWhy,
    is_blocked,
)
from shortlist.engine.picking import limits as limits_mod
from shortlist.engine.picking import ranking
from shortlist.engine.requests import missing as requests_mod
from shortlist.engine.requests.config import resolve_request_config
from shortlist.engine.requests.offers import MIN_VOTES
from shortlist.engine.rows import placeholders
from shortlist.engine.rows.pools import RowPolicy
from shortlist.engine.rows.settings import is_muted
from shortlist.engine.rows.targets import target_sections
from shortlist.engine.rows.titles import render_row_name, resolve_row_template

#: How many of a person's missing titles are kept for the channels that offer them. Kept without regard to age, so
#: each channel can lean on release date by its own setting: a smaller cut would drop newer titles before one does.
POOL_SIZE = 200


class Found(NamedTuple):
    """A missing title, and the row of one person's that liked it best."""

    title: Candidate
    row_slug: str


def keep_pool(policy: RowPolicy, wanted: dict[tuple[int, MediaType], Found], gathered: bool) -> None:
    """File this person's own missing titles on their report, best first.

    Partial (added to what is stored, not replacing it) when a row of theirs was not gathered or a source
    failed: a title missing from such a run says nothing about whether they still want it.
    """
    if not gathered:
        return
    user, cfg, report = policy.user, policy.cfg, policy.report
    unbuilt = any(
        not cfg.should_build(spec)
        for spec in cfg.per_person_rows()
        if spec.is_for(user.plex_account_id)
        and not is_muted(user, spec)
        and not (spec.dormant or spec.ledger_row or spec.theme is not None or spec.agent is not None)
    )
    excluded = {g.lower() for g in user.excluded_genres}
    offerable = [
        c
        for c, _row_slug in wanted.values()
        if not is_blocked(user.blocked_seeds, c.tmdb_id, c.media_type) and not excluded & {g.lower() for g in c.genres}
    ]
    # `offers.choose` never offers these, so they would only take places from titles it can.
    voted = [c for c in offerable if c.vote_count >= MIN_VOTES]
    if len(voted) < len(offerable):
        logger.debug("demand: left out {} missing titles with too few votes", len(offerable) - len(voted))
    offerable = sorted(voted, key=lambda c: (-ranking.score(c), -c.rating, c.title))
    titles = [
        PoolTitle(
            tmdb_id=c.tmdb_id,
            media_type=c.media_type,
            title=c.title,
            year=c.year,
            rating=c.rating,
            votes=c.vote_count,
            poster_path=c.poster_path,
            overview=c.overview,
            genres=tuple(c.genres),
            seed_title=c.top_seed.title if c.top_seed else "",
            score=ranking.score(c),
            row_slug=wanted[c.key].row_slug,
        )
        for c in offerable[:POOL_SIZE]
    ]
    partial = unbuilt or bool(policy.pool_failures) or bool(report.failed_sources)
    report.missing_picks = PickPool(titles, partial=partial)


def requestable_in_enabled_libraries(
    missing: list[Candidate], group_sections: list, row_targets: list, skipped: frozenset[str]
) -> list[Candidate]:
    """The missing titles a row may still ask for once the owner has turned some of its libraries off (#169).

    ``group_sections`` are the libraries of the one group that surfaced ``missing``; ``row_targets`` are all
    the row's. For a title of media type T:

    - The group holds a library of type T: keep it while one of those is still on.
    - The group holds none of type T: keep it only when the row has a library of type T and NONE of them is
      skipped. After a #162 split the main group keeps the unchanged spec, so its pool spans every library's
      seeds and carries titles of types it holds no library for. Those are also surfaced by the split groups
      that do hold the type, so a title is asked for here only when no library of its type is off (a show led
      to by a TV watch must not go through the main group just because Anime is on), and never when the row
      has no library of the type at all.

    Only called when something is skipped, so a row with nothing turned off never reaches it.
    """
    kept = []
    for c in missing:
        in_group = [s for s in group_sections if section_kind(s) is c.media_type]
        if in_group:
            wanted = any(str(s.key) not in skipped for s in in_group)
        else:
            in_row = [s for s in row_targets if section_kind(s) is c.media_type]
            wanted = bool(in_row) and all(str(s.key) not in skipped for s in in_row)
        if wanted:
            kept.append(c)
    return kept


def record_demand(policy: RowPolicy, demand: requests_mod.RowDemand) -> tuple[dict[tuple[int, MediaType], Found], bool]:
    """Record what this user wanted that the server doesn't have, for the run-wide request pass.

    A missing title is attributed to exactly the rows whose pool surfaced it: it gets the user's own
    request tag plus the tag of each such row. Deduped per user AND PER ROW, so demand counts each
    person once within a row.

    Kept in a separate map per row, not one flat map, because ``min_demand`` is a per-row floor. One
    shared map would have a row set to "3 people" counting wanters from rows it has nothing to do
    with — the number would silently change meaning the moment the setting became per-row, and change
    it in a direction nobody would notice.

    Returns this person's own missing titles, without those in a language their row never asks for, and whether any
    row of theirs was gathered, for `keep_pool`.
    """
    ctx, user, cfg = policy.ctx, policy.user, policy.cfg
    # An EXPLICIT per-user tag always wins: the owner typed it, so it replaces the automatic slug
    # rather than stacking with it — carrying both clutters the request app's tags.
    # Only when there is no explicit tag does `auto_user_tag` supply the slug,
    # and that decision is per row, so it is resolved inside the loop.
    explicit_tag = {user.request_tag} if user.request_tag else set()
    auto_tag = {user.slug} if user.slug else set()
    global_auto = bool(cfg.requests and cfg.requests.auto_user_tag)
    first_seen: dict[str, dict[tuple[int, MediaType], Candidate]] = {}
    title_tags: dict[str, dict[tuple[int, MediaType], set[str]]] = {}
    title_why: dict[str, dict[tuple[int, MediaType], list[RequestWhy]]] = {}
    wanted: dict[tuple[int, MediaType], Found] = {}
    gathered_any = False
    for spec in policy.gathered_specs():
        if spec.theme is not None:
            # An AI row (#138) is library-only: titles it names that the server lacks are never requested.
            continue
        row_targets = target_sections(ctx.delivery_sections, spec)
        groups = policy.library_groups(spec, row_targets)
        gathers = [
            (group_sections, pools[0]) for s, group_sections in groups if (pools := policy.pools_for(s)) is not None
        ]
        if not gathers:
            continue
        gathered_any = True
        # Only keys that are still one of the row's libraries: a deleted library's stale key must not narrow it.
        skipped = (
            frozenset(spec.request_overrides.skip_library_keys) & {str(s.key) for s in row_targets}
            if spec.request_overrides
            else frozenset()
        )
        # The row's own name, so the inbox can say WHICH row a request came from.
        row_template = resolve_row_template(spec, user, cfg)
        # None -> inherit the global switch; True/False is this row's own answer.
        row_auto = global_auto if spec.auto_user_tag is None else spec.auto_user_tag
        # A missing title still has a media type, so {library_name} renders as the library that
        # type would land in ("TV Shows" for a missing show). Keyed by media type; the first
        # library of that type wins when the row spans several.
        media_library: dict[MediaType, str] = {}
        for section in target_sections(ctx.delivery_sections, spec):
            media_library.setdefault(section_kind(section), getattr(section, "title", "") or "")
        row_seen = first_seen.setdefault(spec.slug, {})
        row_tags = title_tags.setdefault(spec.slug, {})
        row_why = title_why.setdefault(spec.slug, {})
        limits = spec.limits()
        row_requests = resolve_request_config(cfg.requests, spec.request_overrides) if cfg.requests else None
        missing = []
        for group_sections, gathered in gathers:
            group_missing = requests_mod.collect_missing(gathered, policy.library_index)
            if skipped:
                group_missing = requestable_in_enabled_libraries(group_missing, group_sections, row_targets, skipped)
            missing.extend(group_missing)
        if limits.active:
            # A title the row's limits would never show is not this row's to ask for. Year and rating only:
            # runtime needs a TMDB lookup per title, and a missing title is not worth one.
            missing = [c for c in missing if limits_mod.passes_year_and_rating(c, limits)]
        for c in missing:
            key = c.key
            # Nothing after this checks an offered title's language. The request pass applies the rule to `demand`.
            offerable = row_requests is None or requests_mod.language_allowed(row_requests, c.language)
            if offerable and (key not in wanted or ranking.score(c) > ranking.score(wanted[key].title)):
                wanted[key] = Found(c, spec.slug)
            row_seen.setdefault(key, c)
            tags = row_tags.setdefault(key, set())
            # The user wanted it, whatever the row's media — so their tag is not media-gated the way
            # the row's own tag is below.
            tags |= explicit_tag or (auto_tag if row_auto else set())
            # ...but a row's tag only applies to titles that row could actually show, so a
            # shows-only row never tags a missing movie (its pool holds both until delivery).
            if spec.request_tag and spec.media in ("both", c.media_type.value):
                tags.add(spec.request_tag)
            # Provenance for the inbox: this row surfaced it for this user, seeded by the
            # strongest history title behind the candidate ("because you watched …").
            seed_title = c.top_seed.title if c.top_seed else ""
            # {library_name} renders as the library this title's media type lands in.
            library_name = media_library.get(c.media_type, "")
            # Delivery's renderer, so a `{top_seed}` row with no watch to name here is called by its own
            # fallback name. With neither, the delivered name is not knowable yet.
            row_name = render_row_name(
                row_template.replace(placeholders.TOP_SEED, seed_title) if seed_title else row_template,
                user,
                [],
                library_name,
                spec.fallback_name,
            ) or render_row_name(row_template.replace(placeholders.TOP_SEED, "your favourites"), user, [], library_name)
            entry = RequestWhy(
                user=user.username,
                row=row_name,
                seed=seed_title,
                source=(sorted(c.sources)[0] if c.sources else ""),
                row_slug=spec.slug,
                account_id=user.plex_account_id,
            )
            why = row_why.setdefault(key, [])
            # Once per row: a row split by library gathers once per library, and each can surface the title.
            if not any(w.row_slug == entry.row_slug for w in why):
                why.append(entry)
    # `demand` is the run-wide shared map; the per-user tally above is local, so only this
    # merge needs the lock (Stage 3 parallel runs).
    with ctx.write_lock:
        for slug, seen in first_seen.items():
            row_demand = demand.setdefault(slug, {})
            for key, cand in seen.items():
                requests_mod.accumulate(
                    row_demand,
                    [cand],
                    tags=title_tags[slug][key],
                    wanter=user.username,
                    why=title_why[slug][key],
                )
    return wanted, gathered_any
