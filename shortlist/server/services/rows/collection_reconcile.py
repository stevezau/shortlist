"""On-demand Plex reconciles for config changes (row delete/rename/build-flip/audience-shrink).

These run OUTSIDE the nightly pipeline, in response to an owner editing a row, so they live in a
service rather than in the API router (matching run_service). Every one is privacy-neutral or
removal-only: it either deletes an owned collection or retitles one in place, never creates or
promotes a row, never touches an exclude or share filter. So it is gate-exempt, because the
exclude-before-promote ordering of plex-safety rule 1 has nothing to order here. Each is audited
(rule 10) and best-effort: a Plex outage is recorded, never fatal to the request."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace

from loguru import logger
from sqlalchemy import select

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import row_members
from shortlist.engine.models import (
    LABEL_PREFIX,
    SHARED_LABEL_PREFIX,
    SHARED_SLUG_PREFIX,
    EngineConfig,
    RowSpec,
    UserProfile,
    everyone_profile,
)
from shortlist.engine.pipeline import identity_map
from shortlist.engine.plex.delivery import (
    HELD,
    KEPT,
    REBUILD,
    is_name_freeing_helper,
    remove_row_collections,
    rename_or_keep,
    reset_row_posters,
    row_marker,
    strip_marker,
)
from shortlist.engine.rows.delivery import other_rows_keys
from shortlist.engine.rows.placeholders import (
    catalogue_seasons,
    fill_season,
    names_a_seed,
    needs_a_run,
    uses_season,
)
from shortlist.engine.rows.targets import titles_other_rows_build
from shortlist.engine.rows.titles import render_row_name, resolve_row_template
from shortlist.engine.themes.seasons import Catalogue
from shortlist.server.db.models import DEFAULT_SLUG, Collection, Delivery, User
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services.audit import write_audit
from shortlist.server.services.people import names
from shortlist.server.services.people.user_profiles import row_user_profile
from shortlist.server.services.rows.title_clashes import row_template
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.runs.pick_history import latest_delivered
from shortlist.server.services.themes.season_catalogue import load_catalogue
from shortlist.server.settings_store import SettingsStore


def _delivered_titles_by_user(session, slug: str) -> dict[int, set[str]]:
    """{user_id -> the Plex titles THIS row was last delivered under}, from real runs' breakdowns
    (`latest_delivered`): one entry per library, however many runs ago that library was last built.

    A SECONDARY source of candidate titles, never the only one: `DELETE /api/runs` empties it while claiming
    to change nothing on Plex. It is still worth reading because it covers the one case rendering cannot: a
    `{top_seed}` template renders a different title every run.
    """
    result: dict[int, set[str]] = {}
    for user_id in session.scalars(select(User.id)):
        titles = {
            entry["row_title"]
            for entry in latest_delivered(session, user_id)
            if entry.get("row_slug") == slug and entry.get("row_title")
        }
        if titles:
            result[user_id] = titles
    return result


@dataclass(frozen=True)
class _OtherRows:
    """What this person's OTHER rows are titled, read once so the Plex walk runs outside the session."""

    specs: list[RowSpec]
    global_template: str
    #: {(user slug, row slug) -> {(library key, title)}} as the delivery ledger last recorded them.
    delivered: dict[tuple[str, str], set[tuple[str, str]]]
    #: Every season, so a seasonal row claims the title of each one it may be wearing (#124, #137).
    catalogue: Catalogue
    #: The row being reconciled, and the delivery ledger as a run reads it.
    slug: str
    delivered_keys: dict[tuple[str, str, str], int]

    def keys_for(self, user_slug: str) -> dict[str, frozenset[int]]:
        """{section key -> ratingKeys} the ledger gives this person's other rows that exist, enabled or not."""
        return other_rows_keys(self.delivered_keys, user_slug, self.slug)


def _other_rows(session, secrets, slug: str) -> _OtherRows:
    """Every OTHER enabled per-person row: as the specs `titles_other_rows_build` renders, and as the
    titles the delivery ledger last recorded them wearing.

    Only enabled rows: a switched-off row builds nothing, and its own collections are on their way out
    by the same removal this guards.
    """
    account_by_user, audience_by_collection = ContextBuilder.audience_maps(session)
    specs = [
        RowSpec(
            slug=other.slug,
            # Who it builds for, resolved exactly as a run resolves it: a row that builds nothing for a
            # person claims no title of theirs.
            audience=ContextBuilder.subset_audience(other, account_by_user, audience_by_collection),
            # The default row's title is the global template (or that user's own override), which
            # `resolve_row_template` supplies from the profile and config when this is left empty.
            name_template="" if other.slug == DEFAULT_SLUG else (other.name_template or other.name),
            size=0,
            media=other.media,
            library_keys=[str(k) for k in (other.library_keys or [])],
            fallback_name=other.fallback_name or "",
            # An AI row's title is filled from its theme, and on an explore row from each person's OWN current
            # theme (#138): claimed from the row's base theme alone, the title a person's collection really
            # wears is unclaimed and a removal elsewhere can take it (#121).
            theme=ContextBuilder.theme_spec(session, other),
            person_themes=ContextBuilder.person_themes_for(session, other, audience_by_collection),
        )
        for other in session.query(Collection).filter_by(enabled=True, build="per_person")
        if other.slug != slug
    ]
    delivered: dict[tuple[str, str], set[tuple[str, str]]] = {}
    slugs = {spec.slug for spec in specs}
    for row in session.query(Delivery).filter(Delivery.title != ""):
        if row.collection_slug in slugs:
            delivered.setdefault((row.user_slug, row.collection_slug), set()).add((row.library_key, row.title))
    # A deleted row owns nothing: counted, its leftover could never be removed by title again.
    existing = set(session.scalars(select(Collection.slug)))
    delivered_keys = {
        key: rating_key for key, rating_key in ContextBuilder.delivered_keys(session).items() if key[1] in existing
    }
    return _OtherRows(
        specs,
        SettingsStore(session, secrets).get("row.name_template") or "",
        delivered,
        load_catalogue(session),
        slug,
        delivered_keys,
    )


def _claimed_titles(ctx, udata: dict, other_rows: _OtherRows) -> set[tuple[str, str]]:
    """``{(section key, display)}`` another of this person's rows builds under — never this row's (#121).

    All of a person's rows share one label and marker, so every title match below is only as good as
    this: a Movies-only and a TV-only row may share a title, and matching it in every library deleted,
    renamed or reset the other row's collection.
    """
    profile = replace(udata["profile"], row_name_template=udata["prefs"].get("row_name_tpl"))
    config = EngineConfig(row_name_template=other_rows.global_template, seasons=other_rows.catalogue)
    claimed = titles_other_rows_build(ctx.plex.sections(), profile, config, other_rows.specs, slug="")
    # A `{top_seed}` title cannot be rendered without picks, so rendering never claims one — yet two such
    # rows seeded by one watch wear the same title in different libraries. The ledger records what each
    # was last delivered as, in which library, whichever run that was. Here it is read as a CLAIM only, and
    # only for `{top_seed}` rows: a static title is claimed by rendering already, and its ledger title goes
    # stale on a rename, which writes no ledger entry. (Renaming a `{top_seed}` row reads it as the old title,
    # but selects by the ledger KEY — `reconcile_row_rename_iter`.)
    for spec in other_rows.specs:
        if not spec.is_for(profile.plex_account_id):
            continue
        template = resolve_row_template(spec, profile, config)
        if needs_a_run(template):
            claimed |= other_rows.delivered.get((udata["slug"], spec.slug), set())
    return claimed


def _ledger_titles(session, slug: str) -> dict[tuple[str, str], str]:
    """{(user slug, library key) -> the title this row was last delivered under there}, from the ledger.

    The only record of a `{top_seed}` or seasonal row's current title that survives later runs: it is the OLD
    title when such a row is renamed, and what finds its collections when its poster is reset.
    """
    return {
        (row.user_slug, row.library_key): row.title
        for row in session.query(Delivery).filter_by(collection_slug=slug)
        if row.title
    }


def _ledger_keys(session, slug: str) -> dict[str, set[int]]:
    """{user slug -> the Plex ratingKeys the ledger says this row built for them}.

    The PRIMARY way a per-person collection is found. It is the only source that survives a title
    changing, which a ``{top_seed}`` row's does every single run — rendering the template cannot help
    there, and the run breakdown it used to fall back on is scoped to one run and erased by
    ``DELETE /api/runs``.

    Empty for a row delivered before the ledger existed, or never delivered at all; the title-based
    sources below then carry it, exactly as they did before.

    A ratingKey another row also claims for that person is DROPPED, through the same
    `pipeline.identity_map` a run uses. These keys select collections to delete, and an ambiguous one is
    reachable: a leftover copy of this row that a same-titled row in that library adopted is recorded
    under both (issue #121). Dropped, it falls to the title match, which refuses the other row's title.
    """
    rows = list(session.query(Delivery).filter(Delivery.rating_key != 0))
    unambiguous = identity_map({(d.user_slug, d.collection_slug, d.library_key): d.rating_key for d in rows})
    keys: dict[str, set[int]] = {}
    for user_slug, by_key in unambiguous.items():
        for rating_key, row_slug in by_key.items():
            if row_slug == slug:
                keys.setdefault(user_slug, set()).add(rating_key)
    dropped = {d.rating_key for d in rows if d.collection_slug == slug} - {k for ks in keys.values() for k in ks}
    if dropped:
        # A `{top_seed}` row has no other handle, so its collection may now stay on the server — say so,
        # or a row that survived its own removal leaves no trace of why.
        logger.warning(
            "row '{}': {} ledger key(s) are also claimed by another row, so they will not select anything "
            "— those collections are matched by title only",
            slug,
            len(dropped),
        )
    return keys


def remove_and_record(
    ctx,
    removed: list[str],
    forget: Callable[[set[str] | None], None],
    *,
    dry_run: bool,
    in_sections: set[str] | None = None,
    **match,
) -> None:
    """`remove_row_collections`, recording what went even when a later library fails.

    Appends the deleted titles to ``removed`` (rule 10), then calls ``forget`` with the libraries whose ledger
    entries are now dead: ``in_sections`` (None = every library, including ones Plex no longer lists) after a
    full walk, only those a collection was deleted from after a failed one. A dry run forgets nothing.
    """
    gone: list[tuple[str, str]] = []
    done = False
    try:
        removed.extend(remove_row_collections(ctx.plex, dry_run=dry_run, in_sections=in_sections, gone=gone, **match))
        done = True
    finally:
        if not done:
            removed.extend(title for _, title in gone)
        if not dry_run and (done or gone):
            forget(in_sections if done else {key for key, _ in gone})


def forget_user_deliveries(session, user_slug: str, in_sections: set[str] | None = None) -> None:
    """Drop every ledger row for one person — their whole label was just removed from Plex. ``in_sections``
    limits it to those libraries, for a removal that stopped part way.

    `user.cleanup` deletes ALL of a user's collections at once (disable, or leaving the share), which
    the per-row `_forget_deliveries` never sees. Without this the ledger keeps pointing at ratingKeys
    that no longer exist: harmless for correctness (a removal still has to find the collection under
    one of OUR labels first, so a stale key cannot reach anything) but it grows for ever and makes the
    audit lie about what is on the server. Found by testing a disable against a real PMS.
    """
    from shortlist.server.services.rows.delivery_snapshots import close_snapshots

    close_snapshots(session, user_slug=user_slug, libraries=in_sections)
    query = session.query(Delivery).filter_by(user_slug=user_slug)
    if in_sections is not None:
        query = query.filter(Delivery.library_key.in_(in_sections))
    query.delete(synchronize_session=False)


def _forget_deliveries(
    session, slug: str, user_slugs: set[str] | None = None, in_sections: set[str] | None = None
) -> None:
    """Drop ledger rows for collections that no longer exist, so it stays a record of what IS.

    Scoped to exactly what the sweep could have removed. ``in_sections`` matters most: a NARROWED row
    only removes the libraries it walked away from, so forgetting the whole row would drop the entry
    for a collection that is still live — and for a `{top_seed}` row that entry is the only thing that
    could ever address it again, since its title cannot be re-rendered and a blank schedule means no
    run will re-populate the ledger.

    A stale key is BOUNDED, not inert. It no longer only narrows a removal: `promote_user_rows` reads
    the ledger too, so a key naming the wrong collection writes that row's placement flags. It still
    cannot reach a foreign collection (every candidate is found under one of OUR labels first) nor past
    a share filter, and `_refuse_a_different_server` rules out a ledger from another machine — but
    "harmless" is too strong, which is why forgetting is scoped as tightly as it is.
    """
    from shortlist.server.services.rows.delivery_snapshots import close_snapshots

    close_snapshots(session, collection_slug=slug, user_slugs=user_slugs, libraries=in_sections)
    query = session.query(Delivery).filter_by(collection_slug=slug)
    if user_slugs is not None:
        query = query.filter(Delivery.user_slug.in_(user_slugs))
    if in_sections is not None:
        query = query.filter(Delivery.library_key.in_(in_sections))
    query.delete(synchronize_session=False)


def _users_data(session) -> list[dict]:
    """Every user as a plain dict, so the Plex walk below runs outside the session.

    EVERY user, not just the enabled ones: a disabled user whose cleanup job has not landed yet still
    has collections on the server, and skipping them strands a title no run will write again.
    """
    choice = names.row_choice(session)
    return [
        {
            "id": u.id,
            "slug": u.slug,
            "plex_account_id": u.plex_account_id,
            "prefs": u.prefs or {},
            # The same names delivery used, or a `{user}` row renders to another title here and every match misses.
            "profile": row_user_profile(u, choice, group_code=u.group_code),
        }
        for u in session.query(User).all()
    ]


def _rendered_titles(ctx, udata: dict, template: str, slug: str) -> set[str]:
    """Every title THIS row's template renders to for this user, one per library.

    The primary way a per-person collection is identified. All of a user's rows share one label, so the
    title is the only discriminator — and computing it from the template works whatever the run history
    says, which is the whole point.

    Empty for a `{top_seed}` (or blank) template: with no picks to render from there is no title to
    render. Those fall back to the recorded titles — the same split `_promote_phase` makes for the same reason.
    """
    # A seasonal name is the same case: it renders tonight's season, and the collection may still wear the
    # last one it was built for (discussion #124).
    if not template or needs_a_run(template):
        return set()
    profile = udata["profile"]
    titles = {
        render_row_name(template, profile, [], library_name=getattr(section, "title", "") or "")
        for section in ctx.plex.sections()
    }
    logger.debug("row '{}': {} renders to {}", slug, udata["slug"], sorted(titles))
    return titles


def _walk_row_collections(
    ctx,
    users: list[dict],
    *,
    slug: str,
    template: str,
    titles_by_user: dict[int, dict[str, str]],
    action: Callable[[dict, set[str]], None],
    only_user_ids: set[int] | None = None,
) -> None:
    """Call ``action(user, displays)`` for each user, with every title THIS row could be wearing.

    The one place the "which collection is this row's?" question is answered for a per-person row,
    shared by the removal and poster-reset passes: the titles the row's own template renders to for
    that user, unioned with whatever the latest run recorded (which covers a ``{top_seed}`` name, that
    cannot be rendered). Each caller decides what an empty set means for it.
    """
    for user in users:
        if only_user_ids is not None and user["id"] not in only_user_ids:
            continue
        # The DEFAULT row has no per-collection template, so each user's title is their own
        # `row_name_tpl` override or the global one — the same precedence delivery resolves.
        override = user["prefs"].get("row_name_tpl") if slug == DEFAULT_SLUG else None
        displays = _rendered_titles(ctx, user, override or template, slug)
        displays |= set(titles_by_user.get(user["id"], {}))  # titles only; no caller needs the library
        action(user, displays)


def reconcile_row_removal(
    state,
    *,
    slug: str,
    build: str,
    dry_run: bool,
    removed: list[str],
    only_user_ids: set[int] | None = None,
    template: str | None = None,
    in_sections: set[str] | None = None,
) -> bool:
    """Remove a row's collections from Plex. Accumulates the display titles into the ``removed``
    out-param (so a mid-loop PMS failure still leaves the partial list for the audit).

    Shared rows go by their own label (one membership). Per-person rows share ONE label per user across
    all of their rows, so each user's collection is found by the union of three sources:

    * the ratingKeys the delivery ledger recorded for this row (`_ledger_keys`) — the primary source,
      because it survives a title changing;
    * what the row's own name template RENDERS to for them, per library — computed from the row's
      config, so it works whatever the ledger and the run history happen to hold;
    * what the latest run recorded for this row — the fallback that covers a ``{top_seed}`` title,
      which is different every run and therefore cannot be rendered.

    With only the latest run's titles, deleting row B the morning after row A ran removed nothing and
    audited it as "removed 0", and for a deleted row there is no second chance.
    All three are scoped to the user's own label, so neither can reach another user's row or a
    foreign (Kometa) collection.

    The template is read from the DB by default, so every door — build flip, audience shrink, row
    disabled, the manual cleanup button — gets it for free. ``template`` overrides that for the DELETE
    path, where the row is about to stop existing: a job replayed after a crash would otherwise find no
    row, resolve no template, and fall back to the recorded titles alone.

    ``only_user_ids`` limits the per-person sweep to specific users (audience-shrink cleanup); ``None``
    means everyone (delete-row / manual cleanup). ``in_sections`` limits it to specific libraries, for
    a row that was NARROWED rather than removed — its ``media`` went from both to movie, or a library
    left ``library_keys`` — where the collections it still uses must survive. Removal only, so
    gate-exempt. Runs in an executor.

    Returns the EFFECTIVE dry-run value — the one the context imposed, which is not the one the caller
    passed whenever ``SHORTLIST_DRY_RUN`` is set. Callers audit what came back, never what they sent."""
    ctx = state.run_service.build_context(dry_run=dry_run, plex_only=True)
    # The chokepoint ORs SHORTLIST_DRY_RUN in, so the context's value is the one that governs below.
    # `or dry_run` is the floor: it may force a preview ON, never off — a caller who asked to be shown
    # what this WOULD delete must never have it deleted.
    dry_run = ctx.config.dry_run or dry_run
    if build == "shared":
        # A shared row is one collection for everyone; who SEES it is a share-filter concern handled
        # by the privacy pass the caller queues, not a per-user collection to remove here.
        if only_user_ids is None:
            ledger_slug = f"{SHARED_SLUG_PREFIX}_{slug}"

            def forget_shared(libraries: set[str] | None) -> None:
                with state.sessions() as session:
                    _forget_deliveries(session, slug, {ledger_slug}, libraries)
                    session.commit()

            # The ledger records collections that EXIST, as the per-person branch below keeps it. A kept key is
            # handed dead to the row's next delivery, credits plays to a collection that is gone
            # (`watching.events.RowMembership`), and, once Plex reuses it, makes another row's key ambiguous. So one
            # library at a time, each forgotten as soon as its removal returns.
            # `sections()` is cached on the client, so walking it here costs no extra reads.
            for section in ctx.plex.sections():
                section_key = str(section.key)
                if in_sections is not None and section_key not in in_sections:
                    continue
                remove_and_record(
                    ctx,
                    removed,
                    forget_shared,
                    dry_run=dry_run,
                    in_sections={section_key},
                    label=f"{SHARED_LABEL_PREFIX}{slug}",
                    displays=None,
                )
            # And the whole scope once every library is done, for an entry naming a library Plex no longer lists:
            # no collection can exist there, and no walk above reaches it.
            if not dry_run:
                forget_shared(in_sections)
        return dry_run
    with state.sessions() as session:
        keys_by_user = _ledger_keys(session, slug)
        titles_by_user = _delivered_titles_by_user(session, slug)
        users = _users_data(session)
        if template is None:
            template = row_template(session, slug, state.secrets)
        other_rows = _other_rows(session, state.secrets, slug)

    def remove_for(user: dict, displays: set[str]) -> None:
        rating_keys = keys_by_user.get(user["slug"], set())
        if not displays and not rating_keys:
            return

        def forget_person(libraries: set[str] | None) -> None:
            # Per person, as soon as theirs returns: the nightly sweep of a shared row's per-person copies tries
            # every key left behind.
            with state.sessions() as session:
                _forget_deliveries(session, slug, {user["slug"]}, libraries)
                session.commit()

        remove_and_record(
            ctx,
            removed,
            forget_person,
            dry_run=dry_run,
            in_sections=in_sections,
            label=f"{LABEL_PREFIX}_{user['slug']}",
            displays=displays,
            rating_keys=rating_keys,
            claimed_titles=_claimed_titles(ctx, user, other_rows),
            other_rows_keys=other_rows.keys_for(user["slug"]),
        )

    _walk_row_collections(
        ctx,
        users,
        slug=slug,
        template=template,
        titles_by_user=titles_by_user,
        action=remove_for,
        only_user_ids=only_user_ids,
    )
    return dry_run


def _reconcile_poster_reset(state, *, slug: str, build: str, reset: list[str], failed: list[str]) -> bool:
    """Revert a row's Plex collections to their default artwork after it switches to 'Plex default'.

    Shared rows go by their own label (one membership, any title); per-person rows are found by the
    titles this row's template renders to, plus whatever the latest run and the delivery ledger recorded, and
    by the ledger's ratingKeys as `reconcile_row_removal` finds them (the ledger is what names a ``{top_seed}``
    or seasonal row the latest run did not build). Scoped to that user's own label, so it only ever touches OUR
    collections.
    Cosmetic + privacy-neutral, so gate-exempt. Runs in an executor.

    Returns the effective dry-run value, so the caller audits what actually governed the writes."""
    # This path is otherwise always live, so the only thing that can make it a preview is safe mode —
    # read back off the context rather than calling `force_dry_run()` here (one idiom, rule 8).
    ctx = state.run_service.build_context(dry_run=False, plex_only=True)
    dry_run = ctx.config.dry_run
    if build == "shared":
        reset.extend(
            reset_row_posters(
                ctx.plex, label=f"{SHARED_LABEL_PREFIX}{slug}", displays=None, dry_run=dry_run, failed=failed
            )
        )
        return dry_run
    with state.sessions() as session:
        titles_by_user = _delivered_titles_by_user(session, slug)
        ledger_titles = _ledger_titles(session, slug)
        keys_by_user = _ledger_keys(session, slug)
        users = _users_data(session)
        template = row_template(session, slug, state.secrets)
        other_rows = _other_rows(session, state.secrets, slug)

    def reset_for(user: dict, displays: set[str]) -> None:
        displays |= {title for (user_slug, _library), title in ledger_titles.items() if user_slug == user["slug"]}
        rating_keys = keys_by_user.get(user["slug"], set())
        if not displays and not rating_keys:
            return
        reset.extend(
            reset_row_posters(
                ctx.plex,
                label=f"{LABEL_PREFIX}_{user['slug']}",
                displays=displays,
                dry_run=dry_run,
                failed=failed,
                claimed_titles=_claimed_titles(ctx, user, other_rows),
                other_rows_keys=other_rows.keys_for(user["slug"]),
                rating_keys=rating_keys,
            )
        )

    _walk_row_collections(ctx, users, slug=slug, template=template, titles_by_user=titles_by_user, action=reset_for)
    return dry_run


async def run_poster_reset(state, *, slug: str, build: str, scope: str) -> tuple[list[str], str | None]:
    """Run ``_reconcile_poster_reset`` in an executor and audit it (rule 10). Best-effort — a Plex
    outage is recorded, never fatal to the PATCH. Returns ``(reset_library_titles, error)``."""
    reset: list[str] = []
    failed: list[str] = []
    error: str | None = None
    # Seeded with what safe mode would impose, so an audit written after a failure BEFORE the context
    # was built still records the truth rather than a default.
    dry_run = force_dry_run()

    def _work() -> None:
        nonlocal dry_run
        dry_run = _reconcile_poster_reset(state, slug=slug, build=build, reset=reset, failed=failed)

    try:
        await asyncio.get_running_loop().run_in_executor(None, _work)
    except Exception as e:
        error = describe_error(e)  # a PMS error can carry a tokened URL (rule 9)
    if failed and error is None:
        error = f"could not reset the poster in {', '.join(failed)}"
    write_audit(state, scope, "info", slug=slug, poster_reset=reset, dry_run=dry_run, error=error)
    logger.info("{} '{}': reset {} poster(s){}", scope, slug, len(reset), f" then FAILED: {error}" if error else "")
    return reset, error


async def run_reconcile(
    state, *, slug: str, build: str, dry_run: bool, scope: str, only_user_ids: set[int] | None = None
) -> tuple[list[str], str | None]:
    """Run ``reconcile_row_removal`` in an executor and audit it (rule 10) — even a mid-loop failure
    records what was already removed. Returns ``(removed, error)``."""
    removed: list[str] = []
    error: str | None = None
    # The EFFECTIVE value, not the caller's: `build_context` ORs SHORTLIST_DRY_RUN in below this, so
    # auditing the parameter recorded a preview as a real deletion. Seeded the same way for the case
    # where the executor raises before a context exists.
    effective_dry_run = force_dry_run() or dry_run

    def _work() -> None:
        nonlocal effective_dry_run
        effective_dry_run = reconcile_row_removal(
            state, slug=slug, build=build, dry_run=dry_run, removed=removed, only_user_ids=only_user_ids
        )

    try:
        await asyncio.get_running_loop().run_in_executor(None, _work)
    except Exception as e:  # a destructive write is never silent: audit the partial removal, then surface it
        error = describe_error(e)  # a PMS error can carry a tokened URL (rule 9)
    write_audit(state, scope, "warning", slug=slug, removed=removed, dry_run=effective_dry_run, error=error)
    logger.warning("{} '{}': {} collection(s){}", scope, slug, len(removed), f" then FAILED: {error}" if error else "")
    return removed, error


async def preview_row_removal(
    state,
    *,
    slug: str,
    build: str,
    only_user_ids: set[int] | None = None,
    in_sections: set[str] | None = None,
    template: str | None = None,
) -> tuple[list[str], str | None]:
    """Which collections a removal WOULD strip, without removing them. Returns ``(titles, error)``.

    The read-only sibling of :func:`run_reconcile`, which cannot answer this: it takes neither
    ``in_sections`` — the whole subject of a NARROWING preview, where the row keeps the libraries it
    still targets — nor ``template``, which the delete preview needs because the row it names is
    about to stop existing.

    ``dry_run=True`` is passed, never computed. `reconcile_row_removal`'s chokepoint may only
    STRENGTHEN it (``ctx.config.dry_run or dry_run``), so nothing — safe mode, a setting, a future
    caller — can turn this into a deletion. Nothing is audited either: plex-safety rule 10 records
    writes, and this makes none.

    Runs the walk in an executor because it is blocking Plex I/O across every library. It takes no
    lock, and needs none: ``jobs.plex_writer_lock`` serialises Plex WRITES and is held AROUND
    `reconcile_row_removal` by its writers (the job worker, the cleanup endpoint) rather than inside it, so a
    preview can neither
    deadlock against a live run nor perform the writes that lock exists to order.

    Args:
        state: The app state, for the Plex context and DB sessions.
        slug: The row whose collections would go.
        build: The row's build — ``shared`` goes by its own label, ``per_person`` per user.
        only_user_ids: Limit to these users' copies; ``None`` means everyone.
        in_sections: Limit to these section keys; ``None`` means every library.
        template: Override the title template read from the DB, for a row about to be deleted.

    Returns:
        The display titles that would be removed, and a redacted error string if the walk failed
        part-way (the titles found before it did are still returned).
    """
    removed: list[str] = []

    def _work() -> None:
        reconcile_row_removal(
            state,
            slug=slug,
            build=build,
            dry_run=True,
            removed=removed,
            only_user_ids=only_user_ids,
            template=template,
            in_sections=in_sections,
        )

    try:
        await asyncio.get_running_loop().run_in_executor(None, _work)
    except Exception as e:
        return removed, describe_error(e)  # a PMS error can carry a tokened URL (rule 9)
    return removed, None


def reconcile_row_rename_iter(
    state,
    *,
    slug: str,
    new_template: str,
    old_template: str | None = None,
    old_display_names: dict[str, str] | None = None,
    build: str = "per_person",
    dry_run: bool = False,
):
    """Rename a row's collections on Plex, yielding one event per user renamed (for SSE streaming).

    A caller that is not a preview holds the Plex writer lock (`jobs.plex_writer_lock`): a refused name is
    freed with a helper collection, which a run delivering at the same moment could take for a row.

    Finds collections directly from Plex (by label), not from run history — so it works even after
    runs are cleared. For each user: finds their collections by label on Plex, identifies this row's
    collection by its old rendered title, computes the new title from the template, and renames if
    different.

    When ``old_template`` is provided (the template BEFORE the rename), it is used to identify which
    collection on Plex belongs to this row (per-person rows share one label for ALL rows, so title is
    the only discriminator). Without it a per-person row is skipped, unless the person has their own name
    for it: renaming whatever their label holds would retitle another row. A shared row has its own label
    and needs the old template only when its name carries ``{season}``, to tell which season it wears.

    ``old_display_names`` ({user slug -> the PREVIOUS name their row titles used}) covers the case where the
    template did not change but what it renders to did: a nickname edit, or a Tautulli rename picked up
    by a user sync. Without it, ``{user}`` would render the NEW name on both sides, match nothing, and
    leave the old-titled collection on the server for the next run to duplicate.

    Yields: {"user": slug, "display_name": str, "old": old_title, "new": new_title, "libraries": [...]}
    — with ``"next_run": True`` when nothing was renamed now and the next run gives it the name, in which
    case ``new`` may be the raw template (a ``{top_seed}`` name has no title until a run picks the seed) —
    and {"user", "library", "error"} for a per-collection PMS failure, with ``"refused": True`` when Plex
    refused the name itself, which asking again would not change.
    At the end yields {"done": True, "total": n, "dry_run": effective}, where the flag is the one the
    renames actually ran under (the chokepoint may have forced a preview).
    """
    with state.sessions() as session:
        users_data = _users_data(session)
        other_rows = _other_rows(session, state.secrets, slug)
        # The titles only matter for an old `{top_seed}` name; the keys also find a copy no title does.
        seeded_old = names_a_seed(old_template or "") or (
            slug == DEFAULT_SLUG and any(names_a_seed(u["prefs"].get("row_name_tpl") or "") for u in users_data)
        )
        ledger_titles = _ledger_titles(session, slug) if seeded_old else {}
        ledger_keys = _ledger_keys(session, slug)
    ctx = state.run_service.build_context(dry_run=dry_run, plex_only=True)
    dry_run = ctx.config.dry_run or dry_run  # the chokepoint may force a preview ON, never off

    if build == "shared":
        total = yield from _rename_shared_row(ctx, slug, new_template, old_template, other_rows, dry_run=dry_run)
    else:
        total = yield from _rename_per_person_rows(
            ctx,
            slug,
            new_template,
            old_template,
            old_display_names,
            users_data,
            other_rows,
            ledger_titles,
            ledger_keys,
            dry_run=dry_run,
        )
    yield {"done": True, "total": total, "dry_run": dry_run}


def _rename_one(
    ctx,
    collection,
    new_display: str,
    *,
    user_slug: str,
    display_name: str,
    profile: UserProfile,
    section,
    label: str,
    marker: str,
    dry_run: bool,
):
    """Give one collection its new name; yields what happened, returns 1 when it counts as renamed."""
    lib_name = getattr(section, "title", "") or ""
    old_title = strip_marker(collection.title)
    try:
        outcome = (
            rename_or_keep(
                ctx.plex,
                collection,
                new_display + marker,
                profile,
                section,
                label=label,
                # Names a helper only: ours by marker even if its label write fails.
                marker=marker,
                read_spare_item=lambda: next(iter(row_members(ctx.plex, collection)[0]), None),
            )
            if not dry_run
            else None
        )
        if outcome in (KEPT, HELD):
            yield {
                "user": user_slug,
                "display_name": display_name,
                "library": lib_name,
                "error": _refusal(outcome, new_display, lib_name),
                "refused": True,
            }
            return 0
        event = {
            "user": user_slug,
            "display_name": display_name,
            "old": old_title,
            "new": new_display,
            "libraries": [lib_name],
        }
        if outcome == REBUILD:
            # Plex lets only a new collection share a name their row in another library has, and a rename has
            # no titles to build one from. The next run gives the row this name.
            event["next_run"] = True
        yield event
        return 0 if "next_run" in event else 1
    except Exception as e:
        # Yielded, not just logged: one PMS failure must not stop the other renames, but it must still reach
        # the audit and the SSE stream. Swallowing it recorded "renamed 0 collections" for a run that actually
        # failed. The type is always included because some errors have no message, and both readers treat an
        # empty `error` as a success. Redacted: a PMS error can carry a tokened URL (rule 9).
        message = describe_error(e)
        logger.warning("{}: rename failed in {} ({})", user_slug, lib_name, message)
        yield {"user": user_slug, "library": lib_name, "error": message}
        return 0


def _rename_shared_row(
    ctx,
    slug: str,
    new_template: str,
    old_template: str | None,
    other_rows,
    *,
    dry_run: bool,
):
    """Rename a shared row's one collection in each library; yields the events, returns the count renamed."""
    total = 0
    label = f"{SHARED_LABEL_PREFIX}{slug}"
    seasonal = uses_season(new_template) or uses_season(old_template or "")
    for section in ctx.plex.sections():
        lib_name = getattr(section, "title", "") or ""
        # The label alone identifies a shared row's collection, so a plain name needs no old title. A
        # seasonal one does: it is the only way to know which season the collection wears.
        renamed = (
            _renamed_titles(
                old_template or "",
                new_template,
                everyone_profile(),
                everyone_profile(),
                lib_name,
                catalogue=other_rows.catalogue,
            )
            if seasonal
            else None
        )
        new_display = "" if seasonal else render_row_name(new_template, everyone_profile(), [], library_name=lib_name)
        if not seasonal and not new_display:  # unnameable — see render_row_name
            continue
        owned = [c for c in ctx.plex.find_owned_collections(section, label) if not is_name_freeing_helper(c.title)]
        # A shared row wears `row_marker(0)`, as delivery writes it (`deliver_rows`), and delivery finds it
        # again only by that marked title or by the marker. When a marked one is here, it is the row, and an
        # unmarked collection under the same label is a copy an older rename left: renamed first, it would
        # take the name and the next run would adopt it. A lone unmarked one IS the row, and gets its marker back.
        if any(c.title.endswith(row_marker(0)) for c in owned):
            owned = [c for c in owned if c.title.endswith(row_marker(0))]
        for collection in owned:
            old_title = strip_marker(collection.title)
            if renamed is not None:
                if old_title not in renamed:
                    continue
                new_display = renamed[old_title]
                if new_display is None:  # a `{top_seed}` name: a shared row has no seed to be named after
                    continue
            if collection.title == new_display + row_marker(0):
                continue
            total += yield from _rename_one(
                ctx,
                collection,
                new_display,
                user_slug=slug,
                display_name="Everyone",
                profile=everyone_profile(),
                section=section,
                label=label,
                marker=row_marker(0),
                dry_run=dry_run,
            )
    return total


def _rename_per_person_rows(
    ctx,
    slug: str,
    new_template: str,
    old_template: str | None,
    old_display_names: dict[str, str] | None,
    users_data: list[dict],
    other_rows,
    ledger_titles: dict,
    ledger_keys: dict,
    *,
    dry_run: bool,
):
    """Rename this row's collection for each person in each library; yields the events, returns the count renamed."""
    total = 0
    for udata in users_data:
        override = udata["prefs"].get("row_name_tpl") if slug == DEFAULT_SLUG else None
        effective_template = override or new_template
        effective_old = override or old_template
        profile = udata["profile"]
        # The profile the OLD title was rendered from. Identical to `profile` except after a rename of
        # the PERSON rather than the row, where the only thing that moved is what `{user}` renders to.
        was = old_display_names.get(udata["slug"]) if old_display_names else None
        old_profile = replace(profile, shown_name=was) if was else profile
        label = f"{LABEL_PREFIX}_{udata['slug']}"
        marker = row_marker(udata["plex_account_id"])
        claimed = _claimed_titles(ctx, udata, other_rows)
        theirs = other_rows.keys_for(udata["slug"])
        for section in ctx.plex.sections():
            lib_name = getattr(section, "title", "") or ""
            # MANDATORY scoping. Every one of a person's rows shares the single label
            # `shortlist_<slug>`, so without the old title there is nothing distinguishing this row's
            # collection from their others — and renaming "whatever we find" would retitle a DIFFERENT
            # row's collection to this row's name. That row is then addressable by nothing: its ledger
            # entry points at a collection wearing another row's title, so the next run builds a
            # duplicate beside it and the original stays labelled and promoted for ever.
            #
            # `old_display` was allowed to be None whenever `effective_old` was falsy — and "" is
            # falsy, which both `RenameRequest.old_template`'s default and the PATCH's
            # `old_template or ""` produce. Skip instead: renaming nothing is recoverable, renaming
            # the wrong row is not.
            if not effective_old:
                logger.warning(
                    "rename: skipping {} — no previous title to match on, so this row's collections "
                    "cannot be told apart from their other rows'",
                    udata["slug"],
                )
                continue
            renamed = _renamed_titles(
                effective_old,
                effective_template,
                old_profile,
                profile,
                lib_name,
                catalogue=other_rows.catalogue,
                recorded=ledger_titles.get((udata["slug"], str(section.key))),
            )
            if not renamed:  # unnameable — see render_row_name and `_renamed_titles`
                continue
            owned = ctx.plex.find_owned_collections(section, label)
            keys = ledger_keys.get(udata["slug"], set())
            elsewhere = theirs.get(str(section.key), ())
            matches = []
            for collection in owned:
                # Scope to THIS row: only rename collections whose stripped title matches what this
                # row USED to render as.
                old_display = strip_marker(collection.title)
                if old_display not in renamed or collection.ratingKey in elsewhere:
                    continue
                if names_a_seed(effective_old) and int(collection.ratingKey) not in keys:
                    # Its old title came from the ledger, which a static rename does not update — so the
                    # title can be worn by another collection by now. The ledger KEY says which is this row's.
                    continue
                if (str(section.key), old_display) in claimed:
                    # Another of this person's rows builds here under that very title (issue #121), so
                    # this is ITS collection, however well the old title matches.
                    continue
                matches.append((collection, renamed[old_display]))
            # A person's new name and a row's new template can be queued as two jobs. Each then looks for one
            # old half and one new half, so neither title is on Plex: the ledger's key is what still says which
            # collection is this row's. Empty for a name with a seed, season or theme in it, which delivery
            # retitles by key.
            current = render_row_name(effective_template, profile, [], library_name=lib_name)
            if not matches and current and not any(c.title == current + marker for c in owned):
                matches = [
                    (c, current)
                    for c in owned
                    if int(c.ratingKey) in keys
                    and c.title.endswith(marker)
                    and c.ratingKey not in elsewhere
                    and (str(section.key), strip_marker(c.title)) not in claimed
                ]
            for collection, new_display in matches:
                old_display = strip_marker(collection.title)
                if new_display is not None and collection.title == new_display + marker:
                    continue
                if new_display is None:
                    # Named after a watch only a run can pick. Delivery finds this copy by its ledger key and
                    # retitles it then, so say so rather than count it as nothing to do.
                    yield {
                        "user": udata["slug"],
                        "display_name": profile.display_name,
                        "old": old_display,
                        "new": effective_template,
                        "libraries": [lib_name],
                        "next_run": True,
                    }
                    continue
                total += yield from _rename_one(
                    ctx,
                    collection,
                    new_display,
                    user_slug=udata["slug"],
                    display_name=profile.display_name,
                    profile=profile,
                    section=section,
                    label=label,
                    marker=marker,
                    dry_run=dry_run,
                )
    return total


def _renamed_titles(
    old_template: str,
    new_template: str,
    old_profile: UserProfile,
    profile: UserProfile,
    library_name: str,
    *,
    catalogue: Catalogue,
    recorded: str | None = None,
) -> dict[str, str | None]:
    """{title the row may be wearing -> the title it takes}, for one library. None: the next run names it.

    One pair for a plain name. A seasonal name (discussion #124) renders only with a season, and a row keeps
    the title of the season it was last built for — out of season too — so it is one pair per catalogue
    season, old and new filled with the SAME season. A plain name becoming seasonal gets no pair: nothing
    says which season the collection should take, and guessing could put Valentine's Day on it in December.
    The next run names it.

    A `{top_seed}` name renders to nothing without picks. As the OLD name, the title it wears is `recorded`:
    what the ledger says this person's copy was last delivered as in this library. As the NEW name, it has no
    title until a run picks the seed, so every title the row may be wearing maps to None.
    """
    seeded = names_a_seed(new_template)
    if seeded and old_template == new_template and old_profile.row_user_name == profile.row_user_name:
        return {}  # renders exactly as before, so nothing is taking a new name
    seasons = catalogue_seasons(catalogue) if uses_season(old_template) else [None]
    pairs: dict[str, str | None] = {}
    for season in seasons:
        old = render_row_name(fill_season(old_template, season), old_profile, [], library_name=library_name)
        new = (
            None
            if seeded
            else render_row_name(fill_season(new_template, season), profile, [], library_name=library_name)
        )
        if old and new != "":
            pairs.setdefault(old, new)
    if recorded and names_a_seed(old_template):
        new = None if seeded else render_row_name(new_template, profile, [], library_name=library_name)
        if new != "":
            pairs.setdefault(recorded, new)
    return pairs


def _refusal(outcome: str, name: str, library: str) -> str:
    """Why a rename left the old name, in words that are true for this outcome."""
    if outcome == HELD:
        return (
            f"Plex refused '{name}' in {library}: something in that library already has that name, so the row "
            "keeps its old name there."
        )
    return (
        f"Plex refused '{name}' in {library} and Shortlist could not free the name, so the row keeps its old "
        "name there for now. The next run tries again."
    )


@dataclass(frozen=True)
class RenameResult:
    """What a whole-row rename did."""

    renames: list[dict]
    #: Every failure, or None.
    error: str | None = None
    #: The failures asking again may cure (Plex unreachable, a server error), without the refused names.
    passing_error: str | None = None


async def run_row_rename_from_plex(
    state,
    *,
    slug: str,
    build: str,
    new_template: str,
    old_template: str,
    scope: str,
    old_display_names: dict[str, str] | None = None,
) -> RenameResult:
    """Rename a row's collections by reading Plex, not run history. Audited (rule 10), best-effort.

    ``reconcile_row_rename_iter`` enumerates each user's collections from the server by label and
    identifies this row's by the title the OLD template renders to, so it does not care whether a run
    happened recently, was scoped to a different row, or has since been cleared from history. Used
    wherever the caller knows the previous template — which every rename door does, since it has to
    compare to know a rename happened at all. The caller holds the Plex writer lock.
    """
    entries: list[dict] = []
    failures: list[str] = []
    passing: list[str] = []
    error: str | None = None
    # Floor of safe mode: if the iterator never reached its done event, assume the preview was forced.
    effective_dry_run = force_dry_run()

    def _collect() -> None:
        nonlocal effective_dry_run
        for event in reconcile_row_rename_iter(
            state,
            slug=slug,
            new_template=new_template,
            old_template=old_template,
            old_display_names=old_display_names,
            build=build,
        ):
            if event.get("error"):
                failures.append(f"{event.get('user', '?')}: {event['error']}")
                if not event.get("refused"):
                    passing.append(failures[-1])
            elif event.get("done"):
                effective_dry_run = bool(event.get("dry_run", effective_dry_run))
            else:
                entries.append(event)

    try:
        await asyncio.get_running_loop().run_in_executor(None, _collect)
    except Exception as e:
        error = describe_error(e)  # a PMS error can carry a tokened URL (rule 9)
        passing.append(error)
    # A per-user PMS failure is still a failure. Reported alongside whatever DID get renamed, so the
    # audit distinguishes "nothing needed doing" from "some of it could not be done".
    if failures and error is None:
        error = "; ".join(failures)
    write_audit(
        state,
        scope,
        "info",
        slug=slug,
        renames=entries,
        new_template=new_template,
        dry_run=effective_dry_run,
        error=error,
    )
    logger.info(
        "{} '{}': renamed {} collection(s){}",
        scope,
        slug,
        sum(1 for entry in entries if not entry.get("next_run")),
        f" then FAILED: {error}" if error else "",
    )
    return RenameResult(entries, error, "; ".join(passing) or None)
