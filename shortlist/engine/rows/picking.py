"""Choosing a row's picks for one library: the cold-start and the warm path."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import chain
from typing import Any

from loguru import logger

from shortlist.engine.clients.plex_pms import UNDATED, is_undated, section_kind
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    Candidate,
    MediaType,
    OverTime,
    Pick,
    RowLimits,
    RowSpec,
    Seed,
    TitleKey,
    plex_sort,
)
from shortlist.engine.picking import limits as limits_mod
from shortlist.engine.picking import picker
from shortlist.engine.picking.candidates import LIBRARY_SIMILAR
from shortlist.engine.picking.over_time import apply_exclusions, excluded_titles
from shortlist.engine.picking.title_match import release_year
from shortlist.engine.rows.cadence import (
    has_seed_moved,
    held_for_idle,
    is_refresh_night,
    reusable_prior,
    row_recipe,
    title_names_a_watch,
)
from shortlist.engine.rows.ledger import record_selection
from shortlist.engine.rows.order import apply_order, rated_by_source
from shortlist.engine.rows.pools import RowPolicy, row_named_titles, run_now, unreadable_season
from shortlist.engine.rows.settings import effective_idle_hold_days
from shortlist.engine.rows.trace import cold_origin, log_row_provenance
from shortlist.engine.rows.watched import rewatchable_titles
from shortlist.engine.themes import seasons as seasons_mod
from shortlist.engine.timestamps import as_utc
from shortlist.engine.watching.history import (
    FAVOURITE_RATING,
)


def _watched_room(k: int, pct: float) -> int:
    """How many already-finished titles a row of ``k`` may hold: 20% of a 15-row is 3."""
    return int(k * pct)


def _apply_watched_cap(
    picks: list[Pick],
    candidates: list[Candidate],
    watched: set[tuple[int, MediaType]],
    k: int,
    pct: float,
    *,
    then: list[Candidate] | None = None,
    theme_name: str | None = None,
    theme_reasons: dict[TitleKey, str] | None = None,
    theme_named: frozenset[TitleKey] = frozenset(),
    seeded_first: bool = False,
) -> list[Pick]:
    """Keep at most ``floor(k * pct)`` already-finished picks; backfill freed slots with fresh ones.

    The row shows unwatched titles first, however high a finished one ranked, and lets at most ``pct`` of it
    be things the person has already finished. Only used when ``pct`` > 0 — at 0 the pool already excludes
    finished titles. Backfill prefers candidates not already in the row; it re-admits finished ones only
    if the row still can't reach ``k`` and the cap has room. ``then`` is used only once ``candidates``
    runs out, under the same rule.
    """
    max_watched = _watched_room(k, pct)
    kept: list[Pick] = []
    watched_kept = 0
    for pick in picks:
        if pick.key in watched:
            if watched_kept >= max_watched:
                continue  # over the cap — drop, backfill below
            watched_kept += 1
        kept.append(pick)
    for pool in (candidates, then or []):
        if len(kept) >= k:
            break
        room = max_watched - sum(p.key in watched for p in kept)
        fresh = [c for c in pool if c.key not in watched]
        spare_watched = [c for c in pool if c.key in watched][: max(0, room)]
        kept = _pad_picks(
            kept,
            [*fresh, *spare_watched],
            k,
            theme_name=theme_name,
            theme_reasons=theme_reasons,
            theme_named=theme_named,
            seeded_first=seeded_first,
        )
    kept.sort(key=lambda p: p.key in watched)  # stable: ranking order within each half
    return [replace(p, rank=i + 1) for i, p in enumerate(kept)]


def _prefer_watched(
    picks: list[Pick],
    candidates: list[Candidate],
    watched: set[tuple[int, MediaType]],
    k: int,
    *,
    reselect: bool = True,
) -> list[Pick]:
    """Order already-finished picks FIRST, then fill the rest with unwatched ones — a rewatch row.

    The inverse of ``_apply_watched_cap``, which treats finished titles as a regrettable ceiling. Here
    they are the point, so a person who has finished too few titles degrades to a row topped up with
    fresh ones rather than a short row: a half-full shelf reads as broken.

    ``reselect`` (the default) lets a finished candidate take a slot a FRESH pick already holds. The
    picks arrive from `build_picks`, which round-robins one title per seed — so a full row of k came
    back part-fresh even with finished titles to spare, and cutting ``[*seen, *fresh]`` to k then kept
    those fresh titles and never looked at the spares (measured: 3 finished candidates for 4 slots
    delivered 1). Off only on a carry-forward night, where evicting a title nobody asked to change
    would re-write the row to Plex on a night it is meant to stay put.
    """
    seen = [p for p in picks if p.key in watched]
    fresh = [p for p in picks if p.key not in watched]
    if reselect and len(seen) < k:
        chosen = {p.key for p in picks}
        seen = _pad_picks(
            seen,
            [c for c in candidates if c.key in watched and c.key not in chosen],
            k,
        )
    kept = [*seen, *fresh][:k]
    if len(kept) < k:
        # TWO passes, not one combined list. `_pad_picks` -> `build_picks` -> `diversify_by_seed`
        # round-robins one candidate per seed queue, so concatenating [watched, fresh] and padding once
        # does NOT prefer the watched ones: rewatches tend to share a seed while fresh titles spread
        # across many, and the interleave then fills most slots with fresh titles. Exhausting the
        # watched spares in their own call is the only way the preference survives.
        chosen = {p.key for p in kept}
        spare_watched = [c for c in candidates if c.key in watched and c.key not in chosen]
        kept = _pad_picks(kept, spare_watched, k)
        if len(kept) < k:
            chosen = {p.key for p in kept}
            spare_fresh = [c for c in candidates if c.key not in watched and c.key not in chosen]
            kept = _pad_picks(kept, spare_fresh, k)
    return [replace(p, rank=i + 1) for i, p in enumerate(kept)]


#: How many finished titles a rewatch row carries per library slot: the row itself, the spares a
#: refresh night swaps in (it may not reuse what it carried), and room for a carried pick to leave.
_REWATCH_SPARES_PER_SLOT = 3


@dataclass
class _Finished:
    """One finished title in this person's history, collapsed across every library holding it."""

    title: str
    year: int | None
    last_watched: datetime
    rating: float | None  # their highest rating of it — None when ratings are off, untrusted or absent
    disliked: bool = False


def _finished_titles(policy: RowPolicy) -> dict[tuple[int, MediaType], _Finished]:
    """Every title this person has finished, with the latest watch and what they thought of it.

    "Finished" is `rewatchable_titles`, not the engaged bar the watched cap draws. A title held in two libraries
    arrives twice, so the newest watch wins, and a low rating on EITHER copy counts as a dislike.

    Ratings count only when the owner has Plex ratings switched on (`ratings.enabled`) and the account
    is trusted — a Kometa-written IMDb score is not an opinion. The dislike is judged here, off the
    RESOLVED id, rather than read from `policy.disliked`: that set keys on `item.tmdb_id` alone, so a
    watch known only by its ratingKey could be rated one star and still lead a "happy to see again" row.
    """
    ratings = policy.ratings
    use_ratings = ratings.enabled and ratings.trusted
    out: dict[tuple[int, MediaType], _Finished] = {}
    finished = rewatchable_titles(policy.watched_movies, policy.watched_shows)
    for item in policy.user.history:
        tid = item.tmdb_id if item.tmdb_id is not None else policy.resolve(item)
        if tid is None or (tid, item.media_type) not in finished:
            continue
        rating = item.user_rating if use_ratings and item.is_human_rating else None
        disliked = rating is not None and ratings.threshold is not None and rating <= ratings.threshold
        watched_at = as_utc(item.watched_at) or UNDATED
        seen = out.get((tid, item.media_type))
        if seen is None:
            out[(tid, item.media_type)] = _Finished(item.title, item.year, watched_at, rating, disliked)
            continue
        seen.last_watched = max(seen.last_watched, watched_at)
        seen.disliked = seen.disliked or disliked
        if rating is not None and (seen.rating is None or rating > seen.rating):
            seen.rating = rating
    return out


def _recently_finished(
    finished: dict[tuple[int, MediaType], _Finished], cooldown_days: int, now: datetime
) -> set[tuple[int, MediaType]]:
    """The finished titles a rewatch row's cooldown keeps out tonight."""
    if cooldown_days <= 0:
        return set()
    return {key for key, f in finished.items() if (now - f.last_watched).days < cooldown_days}


def _in_excluded_genre(policy: RowPolicy, tmdb_id: int, kind: MediaType, genre_ids: list[int] | None = None) -> bool:
    """Whether a title that never passed through the candidate pool falls in a genre this person excluded.

    Pool candidates carry their genres from the search that found them; a title from history or a
    top-rated list has none, so it is looked up (one cached TMDB detail call) unless ``genre_ids`` gives
    them. Only paid when they excluded something.

    A lookup that fails keeps the title OUT, and so does every later one this run without asking:
    an exclusion is often a parent's, so "we couldn't check" is not a reason to show a child the horror
    film — and a TMDB that is down would otherwise be retried once per finished title, per person.
    """
    excluded = {g.lower() for g in policy.user.excluded_genres}
    if not excluded:
        return False
    if policy.genres_unreadable:
        return True
    try:
        names = policy.ctx.tmdb.genre_names(kind)
        if genre_ids is None:
            genre_ids = policy.ctx.tmdb.genre_ids_for(tmdb_id, kind)
        genres = {names.get(gid, "").lower() for gid in genre_ids}
    except Exception as e:
        policy.genres_unreadable = True
        logger.warning(
            "{}: couldn't read genres from TMDB ({}) — leaving titles it can't check out of their rows "
            "tonight rather than risk an excluded genre",
            policy.user.username,
            type(e).__name__,
        )
        return True
    return bool(genres & excluded)


def _rewatch_reason(f: _Finished, taste: bool) -> str:
    if f.rating is not None and f.rating >= FAVOURITE_RATING:
        return f"You rated it {f.rating / 2:g} stars"
    if taste:
        return "Close to what you've been watching lately"
    if is_undated(f.last_watched):
        return "You've watched this before"
    return f"Last watched {f.last_watched:%B %Y}"


def _rewatch_candidates(
    policy: RowPolicy,
    finished: dict[tuple[int, MediaType], _Finished],
    cooling: frozenset[tuple[int, MediaType]],
    kind: MediaType,
    sec_idx: dict[int, int],
    *,
    taste: set[tuple[int, MediaType]],
    limit: int,
    season: seasons_mod.SeasonTitles | None = None,
    limits: RowLimits | None = None,
) -> tuple[list[Candidate], dict[tuple[int, MediaType], str]]:
    """What a rewatch row is made of: this library's finished titles, best first, plus each one's reason.

    On a seasonal row, only the finished titles in its ``season``: Christmas films they have seen.

    Order: their favourites (by their own rating), then titles tonight's search turned up (``taste`` —
    the raw gather, which still holds finished titles before the pool drops them), then whatever they
    have gone longest without seeing. Watch COUNT is deliberately not a signal, for the reason
    `derive_seeds` gives: an old film rewatched 18 times years ago would crowd out everything else.

    Out: titles finished inside the row's cooldown (``cooling``), titles they rated low, their excluded
    genres, and anything this library does not hold. Sorted BEFORE the genre check and stopped at
    ``limit``, because that check costs a TMDB call per title and a row only ever uses a few.

    The row's ``limits`` (#138) apply here too, because these titles never pass through the candidate pool
    that applies them to everything else. They are judged in batches as ``out`` fills, so a title outside
    them makes room for the next one down rather than leaving the row short.

    Each candidate is its own seed, for two reasons. It is a title they watched, so "Because you watched
    {top_seed}" stays true on a rewatch row — a seedless pick renders no name for that template, which
    drops the row for the person without a word (`render_row_name`). And padding round-robins one title
    per SEED (`diversify_by_seed`): seedless, every finished title shared one queue and alternated with
    the unseen titles' many, so a carried row that lost a pick refilled the gap with an unseen title.
    One queue each, and they lead in their own order.

    The cost, on a row named after `{top_seed}` only: the name follows whichever finished title leads,
    and "taste" moves with tonight's gather, so such a row can rename and fully rebuild when its lead
    changes. That row refreshes nightly anyway (`effective_refresh_days`), and a title claiming a watch
    the row no longer leads with is exactly what `has_seed_moved` exists to prevent.
    """
    eligible: list[tuple[tuple, tuple[int, MediaType], _Finished]] = []
    for key, f in finished.items():
        tid, media = key
        if media is not kind or tid not in sec_idx or key in cooling or f.disliked or key in policy.disliked:
            continue
        if season is not None and not season.contains(tid, media):
            continue
        favourite = f.rating is not None and f.rating >= FAVOURITE_RATING
        order = (0 if favourite else 1, -(f.rating or 0.0) if favourite else 0.0, key not in taste, f.last_watched)
        eligible.append((order, key, f))
    eligible.sort(key=lambda e: e[0])

    out: list[Candidate] = []
    reasons: dict[tuple[int, MediaType], str] = {}
    active = limits if limits is not None and limits.active else None
    unjudged: list[Candidate] = []
    for _order, (tid, media), f in eligible:
        if len(out) >= limit:
            break
        candidate = Candidate(
            tmdb_id=tid,
            title=f.title,
            media_type=media,
            year=f.year,
            rating_key=sec_idx[tid],
            seeds=[Seed(tmdb_id=tid, title=f.title, media_type=media)],
            sources={"history"},
        )
        # The free year check first: the genre check below can cost a TMDB call.
        if active is not None and not limits_mod.passes_year_and_rating(candidate, active):
            continue
        if _in_excluded_genre(policy, tid, kind):
            continue
        reasons[(tid, media)] = _rewatch_reason(f, (tid, media) in taste)
        if active is None:
            out.append(candidate)
            continue
        unjudged.append(candidate)
        if len(out) + len(unjudged) >= limit:
            out.extend(limits_mod.apply_limits(unjudged, active, policy.ctx.tmdb).kept)
            unjudged = []
    if active is not None and unjudged:
        out.extend(limits_mod.apply_limits(unjudged, active, policy.ctx.tmdb).kept)
    if active is not None:
        reasons = {c.key: reasons[c.key] for c in out}
    return out, reasons


def _rank_against_pool(picks: list[Pick], sub: list[Candidate]) -> list[Pick]:
    """Re-rank a refresh night's survivors and newcomers together, by the pool's CURRENT order.

    ``sub`` is already best-first (``ranking.pre_rank`` output), so a title's index in it is tonight's
    ranking. Without this the refresh branch concatenated ``kept + new``, which pinned last run's top
    two-thirds to the head of the row for ever: a newcomer could never place above a survivor however
    much better it scored, so on a 20-title row positions 1-13 never moved again. `ranking` already
    promises "the single best-scoring title is always kept first" — this is what makes that true once
    a row has history.

    A pick no longer in the pool sorts to the END, keeping its relative order there (Python's sort is
    stable) — it is still a valid delivery, just no longer a ranked candidate tonight. The caller
    then truncates to `k`, so such a pick is the first to lose its slot when the row is over-full,
    which is the right precedence: a ranked candidate outranks one the pool no longer holds.

    ORDERING ONLY. It must not decide MEMBERSHIP: sorting the merged list by pool index and then
    truncating to `k` evicts exactly the picks `diversify_by_seed` fought for, because pool order is
    pure score and a heavily-watched title's look-alikes dominate it. The caller therefore chooses
    its `k` first and hands only those here — see the refresh branch in `_warm_section_picks`.
    """
    order = {c.key: i for i, c in enumerate(sub)}
    return sorted(picks, key=lambda p: order.get(p.key, len(order)))


def _reseed_survivors(kept: list[Pick], sub: list[Candidate], seeds: list[Seed]) -> list[Pick]:
    """A named row's refresh survivors, each attributed only to a watch in tonight's seed set.

    A carried pick keeps the seed it was found through, and a `{top_seed}` title names the best-ranked
    pick that has one (`rows.titles.named_seed_pick`). Above one seed per library, a survivor whose seed has
    since left the set (un-watched, or pushed out by newer watches) can be re-ranked to the head of the
    row by `_rank_against_pool` while `has_seed_moved` passes — so the row was renamed after a watch it is no
    longer built from, until the next night's check read that name back and rebuilt the whole row.

    The pick stays; only its attribution changes, to what tonight's pool says (its candidate's
    `top_seed`, or no seed when no live watch vouches for it) — what a newcomer of the same title would
    carry. `reason` is left alone: it says how the pick was found, which is still true.
    """
    live = {(s.tmdb_id, s.media_type) for s in seeds}
    tonight = {c.key: c.naming_seed for c in sub}
    out: list[Pick] = []
    for p in kept:
        if p.seed_tmdb_id is None or (p.seed_tmdb_id, p.media_type) in live:
            out.append(p)
            continue
        seed = tonight.get(p.key)
        out.append(replace(p, seed_tmdb_id=seed.tmdb_id if seed else None, seed_title=seed.title if seed else None))
    return out


def _theme_reason_args(ctx: EngineContext, spec: RowSpec) -> dict:
    """The keywords `picker.build_picks` takes to word an AI row's picks; empty for any other row."""
    if spec.theme is None:
        return {}
    found = ctx.theme_titles.get(spec.theme.slug)
    return {
        "theme_name": spec.theme.name,
        "theme_reasons": found.reasons if found is not None else {},
        "theme_named": row_named_titles(spec),
    }


def _agent_order(spec: RowSpec) -> dict[TitleKey, int]:
    """Each title's place in an agent row's list, best first as the AI wrote it; empty for any other row."""
    if spec.agent is None or spec.theme is None:
        return {}
    return {TitleKey(pick.tmdb_id, pick.media): place for place, pick in enumerate(spec.theme.picks)}


def _in_agent_order(spec: RowSpec, titles: list) -> list:
    """``titles`` (picks or candidates) with an agent row's listed ones in the AI's order, the rest as they were.

    Unchanged for any other row.
    """
    order = _agent_order(spec)
    return sorted(titles, key=lambda title: order.get(title.key, len(order))) if order else titles


def _plex_year(item: object) -> int | None:
    year = getattr(item, "year", None)
    return year if isinstance(year, int) else None


def _within_limits(policy: RowPolicy, spec: RowSpec, picks: list[Pick]) -> list[Pick]:
    """The cold-start ``picks`` that sit inside the row's limits (#138). Picks built outside the candidate
    pool never met them there. Unchanged, and no TMDB call, when the row has none."""
    limits = spec.limits()
    if not limits.active or not picks:
        return picks
    candidates = [
        Candidate(
            tmdb_id=p.tmdb_id,
            title=p.title,
            media_type=p.media_type,
            year=p.year,
            rating_key=p.rating_key,
        )
        for p in picks
    ]
    kept = {c.key for c in limits_mod.apply_limits(candidates, limits, policy.ctx.tmdb).kept}
    return [p for p in picks if p.key in kept]


def _season_cold_picks(
    season: seasons_mod.SeasonTitles,
    kind: MediaType,
    sec_idx: dict[int, int],
    *,
    theme_name: str | None = None,
    theme_reasons: dict[TitleKey, str] | None = None,
    theme_named: frozenset[TitleKey] = frozenset(),
    order: dict[TitleKey, int] | None = None,
) -> list[Pick]:
    """A seasonal row's fill for someone with too little history: the season's titles in this library, best
    rated first (an AI row's named titles ahead of the rest, and an agent row's list in the ``order`` the AI
    gave). The server's top-rated films are almost never Christmas films."""
    order = order or {}
    held = [item for item in season.in_library.get(kind, []) if int(item["id"]) in sec_idx]
    held.sort(
        key=lambda item: (
            (int(item["id"]), kind) not in theme_named,
            order.get(TitleKey(int(item["id"]), kind), len(order)),
            -float(item.get("vote_average") or 0.0),
            item.get("title") or item.get("name") or "",
        )
    )
    return [
        Pick(
            tmdb_id=int(item["id"]),
            rating_key=sec_idx[int(item["id"])],
            title=item.get("title") or item.get("name") or "",
            rank=i + 1,
            # No watch to name: an AI row's cold pick is worded like its seedless one.
            reason=(
                picker.theme_reason(
                    None,
                    theme_name,
                    (theme_reasons or {}).get(TitleKey(int(item["id"]), kind)),
                    named=(int(item["id"]), kind) in theme_named,
                )
                if theme_name
                else "Well rated for the season"
            ),
            media_type=kind,
            rating=float(item.get("vote_average") or 0.0),
            year=release_year(item),
            sources=(
                ["theme", *(["theme_named"] if (int(item["id"]), kind) in theme_named else [])]
                if theme_name
                else ["season"]
            ),
        )
        for i, item in enumerate(held)
    ]


def _excluded_tonight(policy: RowPolicy, spec: RowSpec, controls: OverTime) -> set[TitleKey]:
    """What ``controls`` (the row's no-repeat and keep-out settings, or some of them) rule out on this run."""
    ctx = policy.ctx
    return excluded_titles(
        controls,
        user_slug=policy.user.slug,
        row_slug=spec.slug,
        today=run_now(ctx).date(),
        history=ctx.pick_history,
        built_this_run=ctx.built_this_run,
    )


def _swap_out_kept_out(policy: RowPolicy, spec: RowSpec, prior: list[Pick], candidates: list[Candidate]) -> list[Pick]:
    """Last night's picks, minus those a row this one keeps out of has picked since.

    Most nights a row keeps most of what it had, so without this the titles it shares with the other row build
    up again. Only as many go as there are new titles to take their place, the weakest first, so the row stays
    full. An AI row's controls are for new titles only: the titles it keeps, stay.
    """
    if spec.theme is not None or not spec.over_time.avoid_rows:
        return prior
    # The other rows' titles only: a no-repeat window holds everything this row showed lately, so its own titles.
    excluded = _excluded_tonight(policy, spec, OverTime(avoid_rows=spec.over_time.avoid_rows))
    # A finished title may be dropped again by the row's watched share, so it can't be counted on to fill a place.
    unusable = excluded | {p.key for p in prior} | policy.capped_titles(spec)
    spare = sum(c.key not in unusable for c in candidates)
    going = [p.key for p in reversed(prior) if p.key in excluded][:spare]
    return [p for p in prior if p.key not in going]


def _without_excluded(
    policy: RowPolicy,
    spec: RowSpec,
    candidates: list[Candidate],
    k: int,
    *,
    carried: Sequence[Pick] = (),
) -> list[Candidate]:
    """``candidates`` minus what this row's no-repeat and keep-out controls rule out (#138).

    Applied to NEW candidates only; `_swap_out_kept_out` sees to the picks a row carries. On an AI row, when the
    controls would leave nothing to pick from they are ignored for the night and the row says so on the report.
    The same goes for as many as it takes to reach the row's minimum, so that counts what fits, not what is new.
    ``carried`` is what the row keeps of last night's.

    A row without a theme is never left short by them: excluded titles come back as far as its size needs, and
    the report names it only when nothing else was left.
    """
    if not spec.over_time.active:
        return candidates
    excluded = _excluded_tonight(policy, spec, spec.over_time)
    themed = spec.theme is not None
    result = apply_exclusions(
        candidates,
        excluded,
        at_least=spec.fewest_titles(k) if themed else k,
        fill_only=not themed,
        carried=[p.key for p in carried],
        finished=policy.capped_titles(spec),
        finished_room=_watched_room(k, policy.effective_watched_pct(spec)),
    )
    if (result.skipped if themed else result.ignored) and spec.slug not in policy.report.exclusions_skipped:
        policy.report.exclusions_skipped.append(spec.slug)
    return result.kept


def build_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    targets: list,
    k: int,
    *,
    cold: bool,
    pool_for_row: list[Candidate],
    taste: set[tuple[int, MediaType]] | None = None,
) -> dict[str, list[Pick]]:
    """This row's picks for each library it targets — carried forward, refreshed, or built fresh.

    A row runs PER LIBRARY, not per media type: each library gets its own full collection of k,
    curated from that library's own contents. So a server with two movie libraries (Movies + 4K)
    gets a full row in EACH, and a mostly-TV watcher still gets a full movie row and a full show row
    (sharing one k between them leaves such a watcher a single film).

    ``pool_for_row`` is this row's pre-ranked candidates; on the cold path it is empty and unread.
    ``taste`` is every title tonight's gather turned up, before the pool dropped anything, which a
    rewatch row reads as "close to what they watch now".
    """
    ctx = policy.ctx
    section_picks: dict[str, list[Pick]] = {}
    refresh_days = policy.effective_refresh_days(spec)
    hold_days = effective_idle_hold_days(spec, policy.cfg)
    now = run_now(ctx)
    finished = _finished_titles(policy) if spec.rewatch else {}
    cooling = frozenset(_recently_finished(finished, spec.rewatch_cooldown_days, now))
    for section in targets:
        if cold:
            picks = _cold_section_picks(policy, spec, section, k, finished=finished, cooling=cooling)
        else:
            picks = _warm_section_picks(
                policy,
                spec,
                section,
                k,
                pool_for_row=pool_for_row,
                taste=taste,
                finished=finished,
                cooling=cooling,
                refresh_days=refresh_days,
                hold_days=hold_days,
            )
        if picks is not None:
            section_picks[str(section.key)] = picks
    return section_picks


def _popular_picks(policy: RowPolicy, section, kind: MediaType, limit: int) -> list[Pick]:
    """One library's highest-rated titles as cold-start picks."""
    # `Any`: plexapi items, which `top_rated` can only declare as `object`.
    top: list[tuple[int, Any]] = policy.ctx.plex.top_rated(section, limit)
    return [
        Pick(
            tmdb_id=tmdb_id,
            rating_key=item.ratingKey,
            title=item.title,
            rank=i + 1,
            reason="Popular on this server",
            media_type=kind,
            sources=["cold_start"],  # no history to work from — say so rather than imply a match
            year=_plex_year(item),  # no rating: `Pick.rating` is TMDB's score and Plex's is another scale
        )
        for i, (tmdb_id, item) in enumerate(top)
    ]


def _cold_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    section,
    k: int,
    *,
    finished: dict,
    cooling: frozenset,
) -> list[Pick] | None:
    """One library's picks for a cold-start row, or None when the row has no candidate source here."""
    ctx, user = policy.ctx, policy.user
    kind = section_kind(section)
    # Pulled from THIS library, at this row's full size. A size split across media types leaves every row
    # half size, and titles from another library leave a pinned row unable to deliver them.
    if spec.season is not None or spec.theme is not None:
        season = policy.season_titles(spec)
        if season is None:
            # Warned like the warm path's dead pool: this row keeps what it has, its siblings build.
            logger.warning(
                "{}: row '{}' has no working candidate source ({})",
                user.username,
                spec.slug,
                unreadable_season(ctx, spec),
            )
            return None
        cands = _season_cold_picks(
            season,
            kind,
            ctx.section_index.get(str(section.key), {}),
            order=_agent_order(spec),
            **_theme_reason_args(ctx, spec),
        )
        genre_ids = {int(item["id"]): item.get("genre_ids") for item in season.in_library.get(kind, [])}
    else:
        # Three times the row when something will thin the list, so what goes is replaced rather than
        # leaving the row short: titles their restrictions hide (#115), the row's limits, what they have
        # already watched or started, and their excluded genres. A fixed multiple, because `top_rated`
        # is memoised per library and limit, so a per-person number would cost a Plex read each.
        thinned = (
            policy.can_check_visibility or spec.limits().active or policy.pool_exclusions(spec) or user.excluded_genres
        )
        wanted = k * 3 if thinned else k
        cands = _popular_picks(policy, section, kind, wanted)
        genre_ids = {}
    # A library with nothing rated borrows the popular titles of its type, those it holds itself. Never
    # for a seasonal row, whose fallback would be the server's top-rated films, not its season.
    if not cands and spec.season is None and spec.theme is None:
        representative = ctx.plex.sections_by_type().get(kind)
        if representative is not None and representative.key != section.key:
            held = ctx.section_index.get(str(section.key), {})
            cands = [p for p in _popular_picks(policy, representative, kind, wanted) if p.tmdb_id in held]
    # The rules a warm row's pool enforces, applied here because a cold list never passes through it.
    refused = policy.pool_exclusions(spec)
    if refused:
        cands = [p for p in cands if (p.tmdb_id, p.media_type) not in refused]
    cands = _within_limits(policy, spec, cands)
    if user.excluded_genres:
        cands = [p for p in cands if not _in_excluded_genre(policy, p.tmdb_id, kind, genre_ids.get(p.tmdb_id))]
    # Checked on THIS library's copy: borrowed titles carry another library's keys, and a
    # person not shared that one would read every title as hidden.
    cold_copy = ctx.section_index.get(str(section.key), {})
    cold_seen = policy.visible([cold_copy.get(p.tmdb_id, p.rating_key) for p in cands])
    if cold_seen is not None:
        cands = [p for p in cands if cold_copy.get(p.tmdb_id, p.rating_key) in cold_seen]
    cands = cands[:k]
    rewatches = library_cooling = 0
    if spec.rewatch:
        # Too little history to SEARCH from is not too little to rewatch from. The server's
        # top-rated titles under a "you've already seen" name are mostly things they haven't,
        # so what they did finish leads and the popular titles only fill what's left.
        cold_idx = ctx.section_index.get(str(section.key), {})
        history, reasons = _rewatch_candidates(
            policy,
            finished,
            cooling,
            kind,
            cold_idx,
            taste=set(),
            limit=k,
            season=policy.season_titles(spec),
            limits=spec.limits(),
        )
        library_cooling = sum(1 for tid, media in cooling if media is kind and tid in cold_idx)
        led = [
            Pick(
                tmdb_id=c.tmdb_id,
                rating_key=c.rating_key or 0,
                title=c.title,
                rank=0,
                reason=reasons[c.key],
                media_type=c.media_type,
                sources=["history"],
                year=c.year,
                seed_tmdb_id=c.tmdb_id,
                seed_title=c.title,
            )
            for c in history[:k]
        ]
        led_seen = policy.visible([p.rating_key for p in led])
        if led_seen is not None:
            led = [p for p in led if p.rating_key in led_seen]
        # `cands` holds nothing they have watched: a rewatch row always excludes it (`pool_exclusions`).
        cands = [*led, *cands][:k]
        rewatches = len(history)
    if not cands and user.excluded_genres and policy.genres_unreadable:
        # Nothing could be checked, so leave the row as it is rather than record an empty build.
        logger.warning(
            "{}: row '{}' in '{}' not built tonight — its genres could not be checked",
            user.username,
            spec.slug,
            getattr(section, "title", section.key),
        )
        return None
    # Stamped like a warm row's, so a later settings change (their excluded genres among them) rebuilds
    # these picks if they are still carried once this person has history.
    recipe = row_recipe(policy, policy.row_of(spec))
    ranked_cold = [replace(p, rank=i + 1, recipe=recipe) for i, p in enumerate(cands)]
    # Ordered like any other row: a cold-start user who set their row to Shuffled expects it
    # to shuffle, and "their history is thin" is no reason to hand back a different feature.
    # No `ratings` override — a cold row is drawn from the library's top-rated, and spending
    # MDBList quota on a placeholder row is not worth it.
    ordered = apply_order(ranked_cold, spec.pick_order, row_slug=spec.slug, user_slug=user.slug, run_day=ctx.run_day)
    # Recorded here too: the cold branch returns early, and a row missing from the trace
    # reads as "not built" rather than "built from the server's top-rated".
    record_selection(
        policy,
        spec,
        section,
        decision="cold_start",
        size=k,
        delivered=len(ranked_cold),
        candidates=len(cands),
        pick_order=spec.pick_order,
        drawn_from=[cold_origin(spec)],
        **(
            {
                "rewatch": True,
                "rewatches": rewatches,
                "cooling": library_cooling,
                "rewatch_cooldown_days": spec.rewatch_cooldown_days,
            }
            if spec.rewatch
            else {}
        ),
    )
    return ordered


def _ratings_for_row(
    ranked: list[Pick], spec: RowSpec, ctx: EngineContext
) -> dict[tuple[int, MediaType], float] | None:
    """The ratings Shortlist sorts a "highest rated" row by, or None when nothing is looked up.

    Only a row Shortlist sorts on rating pays for the lookups. A row Plex sorts is ordered by Plex's own
    rating, so nothing is looked up for it.
    """
    if spec.pick_order == "rating" and plex_sort(spec) is None:
        return rated_by_source(ranked, ctx)
    return None


def _warm_section_picks(
    policy: RowPolicy,
    spec: RowSpec,
    section,
    k: int,
    *,
    pool_for_row: list[Candidate],
    taste: set[tuple[int, MediaType]] | None,
    finished: dict,
    cooling: frozenset,
    refresh_days: int,
    hold_days: int,
) -> list[Pick] | None:
    """One library's picks for a row with history — carried forward, refreshed, or built fresh.

    Returns None when there is nothing to build here (no candidates, or a rewatch row held back by an
    unreadable genre lookup with no prior row to keep).
    """
    ctx, user = policy.ctx, policy.user
    kind = section_kind(section)
    sec_idx = ctx.section_index.get(str(section.key), {})
    pct = policy.effective_watched_pct(spec)
    theme_reasons = _theme_reason_args(ctx, spec)
    sub = [c for c in pool_for_row if c.media_type is kind and c.tmdb_id in sec_idx]
    if theme_reasons:
        # The theme's named titles lead the pool, so every ordering below agrees with the picker's choice.
        named = theme_reasons["theme_named"]
        sub = list(chain(*picker.partition(sub, lambda c: c.key in named)))
        sub = _in_agent_order(spec, sub)
    named_after_watch = title_names_a_watch(spec, user, policy.cfg)
    seeded_first = named_after_watch and not theme_reasons
    if seeded_first:
        # As for a theme: the order every later step ranks by has to agree with how the picker fills the row.
        sub = list(chain(*picker.partition(sub, lambda c: bool(c.seeds))))
    pick_args = {**theme_reasons, "seeded_first": seeded_first}
    # The watch this library's row is built from, for a row NAMED after one: its title falls back to
    # it when no pick carries a seed of its own, which is every pick discover and web search make.
    lead = next((s for s in policy.seeds_for(spec) if s.media_type is kind), None) if named_after_watch else None
    lead_tmdb_id = lead.tmdb_id if lead else None
    rewatch_reasons: dict[tuple[int, MediaType], str] = {}
    if spec.rewatch:
        # History first, then the pool's unseen titles as the top-up. The pool holds no finished
        # title for a rewatch row (`excludes_watched`), so the two never overlap in practice.
        history, rewatch_reasons = _rewatch_candidates(
            policy,
            finished,
            cooling,
            kind,
            sec_idx,
            taste=taste or set(),
            limit=_REWATCH_SPARES_PER_SLOT * k,
            season=policy.season_titles(spec),
            limits=spec.limits(),
        )
        history_keys = {c.key for c in history}
        sub = [*history, *(c for c in sub if c.key not in history_keys)]
    # Once, before anything picks from the pool, so a build, a refresh and a top-up all refuse the same titles.
    named_titles = row_named_titles(spec)
    too_loose = [c for c in sub if _too_loose(c, named_titles)]
    sub = [c for c in sub if not _too_loose(c, named_titles)]
    # str(section.key): previous_picks is keyed by the PickRow.section_key STRING column, so the
    # live section key (which may not be a str) must be coerced or carry-forward silently misses.
    # A rewatch row refuses a show they began and never finished, carried or not.
    finished_keys = rewatchable_titles(policy.watched_movies, policy.watched_shows)
    refused_started: frozenset[tuple[int, MediaType]] = frozenset()
    if spec.rewatch:
        refused_started = frozenset(policy.zero_pct_exclusions() - finished_keys)
    elif spec.unstarted_only and spec.media != "movie":
        # Movies are exempt because a movie with any view is already finished, so "started" is not a
        # distinct state there.
        refused_started = frozenset(policy.started())
    prior_valid = reusable_prior(
        ctx.previous_picks.get((user.slug, spec.slug, str(section.key)), []),
        kind,
        sec_idx,
        # The SAME set the 0% pool excludes, so a carried-forward pick can't survive a rule that
        # would have kept it out of the pool. Consulted only when `pct <= 0`; passing the wider
        # set unconditionally keeps the two definitions from drifting apart.
        policy.zero_pct_exclusions(),
        pct,
        keep_watched=spec.rewatch,
        # Independent of `pct`: see `reusable_prior`.
        started=refused_started,
        recently_finished=cooling,
        season=policy.season_titles(spec),
    )
    if spec.follows_finish:
        # Built afresh from the newest finish each time: keeping part of the last list would keep titles
        # chosen for another watch under this one's name.
        prior_valid = []
    # Per library, as delivered: a candidate's pool ratingKey can belong to a different library than
    # this one, and a pick carried forward from before restrictions were checked has never been.
    seen = policy.visible([sec_idx[c.tmdb_id] for c in sub] + [sec_idx[p.tmdb_id] for p in prior_valid])
    if seen is not None:
        sub = [c for c in sub if sec_idx[c.tmdb_id] in seen]
        prior_valid = [p for p in prior_valid if sec_idx[p.tmdb_id] in seen]
    # The ROW's settings, not the split spec's: whether a library is split off tonight follows which types of
    # watch seed the row, so a library moving in or out of the split must not read as the owner changing one.
    recipe = row_recipe(policy, policy.row_of(spec))
    was = ctx.previous_recipes.get((user.slug, spec.slug, str(section.key)), "")
    recipe_changed = bool(was) and was != recipe
    # `due` is what the CADENCE says; `refresh` is what we actually do. They differ only when the
    # idle hold intervenes, and both are reported — the trace has to be able to say "it was due
    # tonight and we held it", which a single flag cannot distinguish from "it was not due".
    due = is_refresh_night(spec.slug, user.slug, ctx.run_day, refresh_days)
    # A refresh after a watch is that row's night, unless the row is set never to refresh.
    due = due or (ctx.config.contents_only and refresh_days > 0)
    # Two things outrank the hold, both for the reason they outrank the cadence. A deliberate
    # settings edit: making the owner wait out the ceiling to see it reads as the setting being
    # broken. And a MOVED SEED: an un-watch is the one thing that can change what a `{top_seed}`
    # row should be named while nobody is watching anything — `last_watch_at` then moves
    # BACKWARDS onto an older watch, which reads as idle — and `has_seed_moved` is otherwise only
    # consulted on the refresh branch, so the row would keep claiming "Because you watched X"
    # about a title the owner un-watched, for up to the ceiling.
    seed_moved = has_seed_moved(spec, prior_valid, sub, policy.user, policy.cfg, lead_tmdb_id)
    held = (
        due
        and not recipe_changed
        and not seed_moved
        and held_for_idle(prior_valid, policy.last_watch_at, ctx.run_at, hold_days)
    )
    refresh = due and not held
    genre_hold = spec.rewatch and policy.genres_unreadable
    if genre_hold:
        # A genre lookup failed, so every finished title was kept out (`_in_excluded_genre`) and a
        # rebuild tonight would be unseen titles only — which a full row then carries forward
        # untouched until its next refresh night. Keep last night's row instead, under last
        # night's recipe so a settings change made tonight is still seen as one tomorrow.
        if not prior_valid:
            logger.warning(
                "{}: rewatch row '{}' in '{}' not built tonight — its genres could not be checked",
                user.username,
                spec.slug,
                getattr(section, "title", section.key),
            )
            return None
        refresh = recipe_changed = False
        recipe = was or recipe
    # Hoisted out of the refresh branch because the `new_first` order needs it on every path: a
    # pick is "new" if this row was not already carrying it, whichever branch produced it.
    prior_ids = {p.key for p in prior_valid}

    # Decided here, before the clearing below rewrites `prior_valid` — after it, a settings
    # change is indistinguishable from a first build.
    if not prior_valid:
        decision = "rebuilt"
    elif recipe_changed:
        decision = "settings_changed"
    elif held:
        decision = "held_idle"
    elif not refresh:
        decision = "carried_forward"
    elif seed_moved:
        decision = "seed_moved"
    else:
        decision = "refreshed"
    if held:
        logger.info(
            "{}: '{}' in '{}' due tonight but held — nothing watched since it was built ({}-day ceiling)",
            user.username,
            spec.slug,
            getattr(section, "title", section.key),
            hold_days,
        )

    if prior_valid and recipe_changed:
        # The owner changed a setting that decides this row's CONTENTS, so rebuild it now
        # whatever the cadence says. Freshness suppresses churn when nothing changed; a
        # deliberate edit is not churn, and making it wait up to a fortnight reads as the setting
        # being broken. Unknown (a row built before recipes were recorded)
        # is deliberately NOT a mismatch — see `EngineContext.previous_recipes`.
        #
        # Dropping the prior entirely rather than setting `refresh`: the refresh branch keeps
        # two-thirds of the OLD row, so a row switched to "prefer recent releases" would carry
        # most of its old titles forward and look like the change half-worked.
        prior_valid = []
        prior_ids = set()

    if refresh_days > 0:  # a row set never to refresh keeps its titles
        prior_valid = _swap_out_kept_out(policy, spec, prior_valid, sub)

    def eligible_newcomers(staying: int) -> list[Candidate]:
        """What may come into the row as a new pick: not in last night's, and not ruled out by its controls.
        The first ``staying`` of last night's keep their place. The rest come back only through `held_over`, so one
        no longer in the pool is gone."""
        unseen = [c for c in sub if (c.tmdb_id, c.media_type) not in prior_ids]
        in_pool = {c.key for c in held_over}
        carried = prior_valid[:staying] + [p for p in prior_valid[staying:] if p.key in in_pool]
        return _without_excluded(policy, spec, unseen, k, carried=carried)

    # Every fill below draws from `fill_from`, and from `held_over` (last night's picks that are no longer
    # in the row) only once that runs out: a title shown recently, kept out or just rotated out must not
    # come straight back as a new pick.
    held_over = [c for c in sub if (c.tmdb_id, c.media_type) in prior_ids]
    if prior_valid and not refresh:
        # Not this row's refresh night: redeliver last run's picks unchanged, so delivery's
        # unchanged-skip avoids the Plex write. Pad only if a title has since left the library,
        # so the row stays full.
        #
        # What a slower cadence does NOT save is LLM tokens: the candidate gather, the only thing that
        # calls a curator, runs in `pools_for` ABOVE this function, before the refresh check, so it
        # happens on every run at every cadence. `build_picks` is pure ranking. A slower cadence buys
        # Plex writes, nothing else.
        sec_picks = prior_valid[:k]
        # Not on a genre-hold night, here or in `_prefer_watched`'s top-up: `sub` holds no finished
        # title then, so a gap would take an unseen one and keep it until the next refresh. Short for
        # a night; tomorrow's fill closes it.
        reselect = False
        fill_from: list[Candidate] = []
        if genre_hold:
            held_over = []
        elif len(sec_picks) < k or pct > 0:
            fill_from = eligible_newcomers(k)
            sec_picks = _pad_picks(sec_picks, fill_from, k, then=held_over, **pick_args)
        spares = fill_from
    elif prior_valid and not seed_moved:
        # Refresh night: keep the strongest ~two-thirds by RANK (match quality — `prior_valid` is
        # ordered by the persisted rank column, not by how the row was displayed), and swap the
        # rest for genuinely-new titles.
        # Pick only from candidates NOT already in the row so a just-rotated-out title can't
        # bounce straight back — the internal anti-immediate-repeat guard that replaced staleness_runs.
        keep_n = min(len(prior_valid), round(spec.over_time.keep_fraction() * k))
        if spec.over_time.refresh_share is not None and spec.over_time.keep_fraction() < 1 and k > 1:
            keep_n = min(keep_n, k - 1)  # a share above zero always swaps at least one pick

        fresh_pool = eligible_newcomers(keep_n)
        # On a small pool the new titles cannot fill the room the swap makes, so keep as many of last
        # night's as the row needs rather than deliver it short.
        keep_n = max(keep_n, min(len(prior_valid), k - len(fresh_pool)))
        kept = prior_valid[:keep_n]
        if named_after_watch:
            kept = _reseed_survivors(kept, sub, policy.seeds_for(spec))
        new_picks = picker.build_picks(fresh_pool, k, **pick_args)
        newcomers = [p for p in new_picks if p.key not in prior_ids]
        # Take only what there is ROOM for, before ordering. Handing the whole merged list to
        # `_rank_against_pool` and truncating there let pool order — pure score — decide who
        # stayed, which is the ordering `diversify_by_seed` exists to defeat: `new_picks` comes
        # back diversified and the truncation threw that away, collapsing the row onto the one
        # heavily-watched taste whose look-alikes lead the pool. Measured over 10 slots, a
        # bootstrap spread of 7/6/2 across three seeds returned as 15/0/0 on the first refresh,
        # and stayed there — the collapsed row is what carries forward to the next one.
        sec_picks = _rank_against_pool(kept + newcomers[: max(0, k - len(kept))], sub)
        spares, reselect = fresh_pool, True
        fill_from = fresh_pool
        # `has_seed_moved` above asked whether the POOL still leads with the seed this row is named
        # after; the name renders from the best-matching DELIVERED pick. Re-ranking can put a
        # differently-seeded pick first while the pool's top seed never moved, and the title then
        # follows its new lead — a watch still in the seed set, because `_reseed_survivors` left no
        # survivor claiming one that has gone. Only reachable above one seed.
    else:
        # Bootstrap: this row+library has never been built (or its picks predate row/library
        # stamping) — build a fresh full row, exactly like a first run. Also reached on a refresh
        # night when `has_seed_moved` says the seed this row is NAMED after has changed: carrying
        # anything forward would leave the title claiming a watch the contents no longer answer to.
        if not sub:
            # Say so: this is the ONLY exit that leaves a library with no collection and no
            # trace entry, so without a line here "why is my Movies row empty?" cannot be
            # answered from the run page at all. The commonest cause is a seed budget too
            # small to cover both media types (a media=both row at max_seeds=1 seeds one
            # type, so the other's pool is empty) — the row editor steers away from that,
            # but a hand-set budget or an API edit can still land there.
            logger.info(
                "{}: row '{}' has no candidates for section '{}' ({} too loosely related) — nothing to build there",
                user.username,
                spec.slug,
                getattr(section, "title", section.key),
                len(too_loose),
            )
            return None
        fresh_pool = _without_excluded(policy, spec, sub, k)
        sec_picks = picker.build_picks(fresh_pool, k, **pick_args)
        spares, reselect = fresh_pool, True
        # Nothing of last night's is being carried, so there is nothing to fall back to.
        fill_from, held_over = fresh_pool, []

    if spec.rewatch:
        # A rewatch row wants the opposite of the cap: finished titles FIRST. Checked before
        # `pct` because a rewatch row left at the default 0% would otherwise skip both branches
        # and deliver whatever order the ranking happened to produce. Spares on a refresh night
        # are the titles NOT in last run's row, so a rotated-out rewatch can't bounce straight back.
        sec_picks = _prefer_watched(sec_picks, spares, finished_keys, k, reselect=reselect)
        sec_picks = [replace(p, reason=rewatch_reasons.get(p.key, p.reason)) for p in sec_picks]
    elif pct > 0:
        # Let at most `pct` of this library's row be already-finished titles; backfill the
        # rest from its fresh candidates. (At pct == 0 the pool already dropped finished ones.)
        sec_picks = _apply_watched_cap(sec_picks, fill_from, policy.watched_titles, k, pct, then=held_over, **pick_args)
    # `rank` is stamped from the SELECTION order and the display order is applied after it, so the
    # two never collapse into one another. Everything that asks "which pick is this row's best
    # match" reads rank — `render_row_name`, which the `{top_seed}` title comes from, and
    # `has_seed_moved`, which reads it back through `previous_picks` (ordered by the rank column).
    # Ordering last WITHOUT this made both of those answer "whichever pick sorted first tonight":
    # a `{top_seed}` row ordered by rating renamed itself after a different seed, and a shuffled
    # one re-derived `has_seed_moved` off an arbitrary pick and rebuilt itself every refresh night.
    # When this row's CONTENTS were decided — `now` whenever we re-picked, otherwise the stamp the
    # row already carried. NOT `PickRow.created_at`: a reused row is re-persisted under every run,
    # so a stamp that moved with delivery would report every row as freshly built, the idle
    # ceiling would never expire, and nothing would ever read as watched-since (`held_for_idle`).
    # A refresh re-stamps the SURVIVORS too: they were re-ranked against tonight's pool and kept
    # on purpose, so the whole row is as new as this decision.
    #
    # `default=None`, never `run_at`: reusing an UNSTAMPED row (pre-0086 picks, or a row still
    # carrying cold-start picks — that branch stamps nothing) decides nothing, so claiming
    # tonight would make the stamp newer than a watch that really did happen after the true
    # build, and the next due night would hold a row with new watches to answer to. Unknown stays
    # unknown until something is actually re-picked, which is the convention `recipe` uses and
    # what `held_for_idle` reads as "fall back to the plain cadence".
    built_at = (
        ctx.run_at
        if refresh or not prior_valid
        else max((p.built_at for p in prior_valid if p.built_at is not None), default=None)
    )
    # An agent row shows the AI's order, whatever the picker or a carried-forward rank made of it.
    sec_picks = _in_agent_order(spec, sec_picks[:k])
    ranked = [
        replace(
            p,
            rank=i + 1,
            recipe=recipe,
            built_at=built_at,
            lead_seed_tmdb_id=lead_tmdb_id,
            lead_seed_title=lead.title if lead else "",
        )
        for i, p in enumerate(sec_picks)
    ]
    # Only a row actually sorting on rating pays for the lookups, and only for its own k picks. A row Plex
    # sorts is ordered by Plex's own rating, so nothing here is looked up for it.
    ratings = _ratings_for_row(ranked, spec, ctx)
    ctx.built_this_run.setdefault((user.slug, spec.slug), set()).update(p.key for p in ranked)
    # Derived from the FINAL list rather than from the refresh branch's `new_picks`, because the
    # watched cap and the rewatch reordering above can both backfill titles from `sub` that the
    # branch never saw — those are new to the row too, and `new_first` has to lead with them.
    new_keys = {p.key for p in ranked if p.key not in prior_ids}
    # What happened to this row tonight, and the settings that decided it. Without this the run
    # page can say what a row HOLDS but never why it holds it — and the commonest question ("I
    # changed a setting, why did nothing move?") is answered by a line that was not recorded
    # anywhere: most nights a row is redelivered untouched and the report looked identical to a
    # rebuild. Cheap to write (a dict per row per library) and read straight from the values the
    # branch above already computed, so it cannot drift from what actually happened.
    record_selection(
        policy,
        spec,
        section,
        decision=decision,
        size=k,
        delivered=len(ranked),
        candidates=len(sub),
        pick_order=spec.pick_order,
        cut_cap=ctx.config.candidates_pre_rank,
        carried=len(prior_valid),
        new=len(new_keys),
        refresh_night=due,  # the CADENCE's answer; `decision` says whether we acted on it
        rebuild_every_days=refresh_days or None,  # 0 = frozen, never rebuilt
        idle_hold_days=hold_days or None,  # 0/None = the hold is off for this row
        recency=policy.effective_recency(spec),
        watched_pct=pct,
        rewatch=bool(spec.rewatch),
        unstarted_only=bool(spec.unstarted_only),
        # How many finished titles this library could offer a rewatch row tonight, and how
        # many the cooldown held back — the two numbers behind "why is it topped up?".
        **(
            {
                "rewatches": len(rewatch_reasons),
                "rewatch_cooldown_days": spec.rewatch_cooldown_days,
                "cooling": sum(1 for tid, media in cooling if media is kind and tid in sec_idx),
            }
            if spec.rewatch
            else {}
        ),
    )
    # "best" is a no-op, which is what keeps the rewatch/watched-cap orderings above intact
    # unless the owner explicitly asked for a different one.
    ordered = apply_order(
        ranked,
        spec.pick_order,
        row_slug=spec.slug,
        user_slug=user.slug,
        run_day=ctx.run_day,
        ratings=ratings,
        new_keys=new_keys,
    )
    if ratings is not None:
        # So the run page can show the number the row was sorted on, not TMDB's.
        ordered = [
            replace(
                p,
                order_rating=ratings.get(p.key, 0.0),
                order_rating_source=ctx.config.rating_source,
            )
            for p in ordered
        ]
    log_row_provenance(user, spec, section, ordered, sub, too_loose, k)
    return ordered


# Below this, a title is in the pool because TMDB mentioned it somewhere near the bottom of a list,
# not because it resembles anything the person watched. A row of four genuinely-similar titles is
# worth more than ten where six are filler — and filler is what a beta user saw when a medical drama
# produced The Sandman, Servant and Torchwood, each captioned "Because you watched The Pitt".
MIN_FILLER_AFFINITY = 0.35


#: The sources that measure how close a title is to the watch it came from. A title another source also vouches
#: for (discover, Trakt, web search, a season, a theme) stays, whatever that measure says.
_MEASURED_SOURCES = frozenset({"tmdb_similar", LIBRARY_SIMILAR})


def _too_loose(candidate: Candidate, named: frozenset[TitleKey]) -> bool:
    """Whether a title is too loosely related to the person's watches to go in a row. ``named`` are the titles
    an AI row's theme names, which are never refused."""
    return (
        candidate.affinity < MIN_FILLER_AFFINITY
        and candidate.sources <= _MEASURED_SOURCES
        and candidate.key not in named
    )


def _pad_picks(
    picks: list[Pick],
    ranked: list[Candidate],
    k: int,
    *,
    then: list[Candidate] | None = None,
    theme_name: str | None = None,
    theme_reasons: dict[TitleKey, str] | None = None,
    theme_named: frozenset[TitleKey] = frozenset(),
    seeded_first: bool = False,
) -> list[Pick]:
    """Top up a short row from the ranked pool (never invents titles), and from ``then`` once it runs out."""
    out = list(picks)
    for pool in (ranked, then or []):
        have = {(p.tmdb_id, p.media_type) for p in out}  # movie 1399 and TV 1399 are different titles
        fillers = picker.build_picks(
            [c for c in pool if (c.tmdb_id, c.media_type) not in have],
            k - len(out),
            theme_name=theme_name,
            theme_reasons=theme_reasons,
            theme_named=theme_named,
            seeded_first=seeded_first,
        )
        for f in fillers:
            out.append(replace(f, rank=len(out) + 1))
    return out
