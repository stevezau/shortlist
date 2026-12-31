"""What a run loads before building anybody's rows: season and theme title lists and the request ledgers."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    MediaType,
    RowSpec,
    UserProfile,
)
from shortlist.engine.rows import settings as row_settings
from shortlist.engine.rows.requested import collect_requests
from shortlist.engine.rows.watchlist import (
    WatchlistLedger,
    collect_watchlists,
    distrust_an_all_empty_read,
    overlay_plex_watchlists,
)
from shortlist.engine.themes import seasons as seasons_mod
from shortlist.engine.themes.themes import ThemeSpec, load_theme


def load_season_titles(
    ctx: EngineContext, users: list[UserProfile], library_index: dict[MediaType, dict[int, int]]
) -> None:
    """Read, once for the whole run, every season a seasonal row builds for tonight (discussion #124).

    Only seasons a row in this run's scope actually builds — never an out-of-season row's — and only when
    there is someone to build for: a no-user run (every privacy sync) reads no list at all. A season
    that cannot be read is recorded, not raised: the rows that need it keep what they have, as a row
    whose sources are all down does, and every other row still builds.
    """
    if not users:
        return
    wanted = {
        spec.season.slug: spec.season
        for spec in ctx.config.rows
        if spec.season is not None and ctx.config.should_build(spec)
    }
    if not wanted:
        return
    catalogue = ctx.config.season_catalogue()
    for slug, season in wanted.items():
        catalogued = catalogue.get(slug)
        if catalogued is None:
            ctx.season_failures[slug] = "it is not a season this version knows"
            continue
        titles = _load_list(
            lambda catalogued=catalogued: seasons_mod.load_titles(ctx.tmdb, ctx.plex, catalogued, library_index),
            slug=slug,
            noun=f"the {season.name} list",
            failures=ctx.season_failures,
        )
        if titles is None:
            continue
        ctx.season_titles[slug] = titles
        _log_title_counts(f"{season.name} list", titles)
        if titles.missing_collections:
            logger.info(
                "{} list: built without {} — not in your library tonight",
                season.name,
                ", ".join(f"“{title}”" for title in titles.missing_collections),
            )


def _load_list[T](load: Callable[[], T], *, slug: str, noun: str, failures: dict[str, str]) -> T | None:
    """One season's or theme's titles, or None with the reason recorded in ``failures`` when they cannot be read."""
    try:
        return load()
    except Exception as e:
        # Redacted: it reaches the person's saved run error, and a TMDB or Plex error can carry a credential.
        failures[slug] = describe_error(e)
        logger.warning("{} could not be read ({}) — its rows keep what they have tonight", noun, type(e).__name__)
        return None


def _log_title_counts(name: str, titles: seasons_mod.SeasonTitles) -> None:
    logger.info(
        "{}: {} films and {} shows, {} of them in your libraries",
        name,
        len(titles.ids[MediaType.MOVIE]),
        len(titles.ids[MediaType.SHOW]),
        sum(len(items) for items in titles.in_library.values()),
    )


_MAX_PERSON_THEMES = 100  # distinct person themes read from TMDB in one run


def _someone_uses_row_theme(spec: RowSpec, users: list[UserProfile]) -> bool:
    """Whether anyone in this run is built from the row's own theme: an explore row gives each person their own
    and falls back to its theme only for someone without one, so a row whose whole run has one is not read."""
    if not spec.person_themes:
        return True
    own = {slug for slug, _ in spec.person_themes}
    return any(u.slug not in own and row_settings.wants_row(u, spec) for u in users)


def _scope_person_themes(ctx: EngineContext, users: list[UserProfile], wanted: dict[str, ThemeSpec]) -> None:
    """Trim every row's per-person themes to the people in THIS run, and to the per-run cap.

    A scoped run reads only its own people's themes. Over the cap, a person's theme is dropped from the row for
    this run, so they build from the row's own theme (read here too): a row that cannot read a theme must not
    freeze that person, and ordering by roster would freeze the same people every night.
    """
    in_run = {u.slug for u in users}
    read: set[str] = set()
    for index, spec in enumerate(ctx.config.rows):
        if not spec.person_themes or not ctx.config.should_build(spec):
            continue
        kept: list[tuple[str, ThemeSpec]] = []
        for user_slug, person_theme in spec.person_themes:
            if user_slug not in in_run:
                continue
            if person_theme.slug not in wanted and person_theme.slug not in read:
                if len(read) >= _MAX_PERSON_THEMES:
                    logger.warning(
                        "person theme {} not read: over the per-run cap of {}; they build from the row's theme",
                        person_theme.name,
                        _MAX_PERSON_THEMES,
                    )
                    if spec.theme:
                        wanted[spec.theme.slug] = spec.theme
                    continue
                read.add(person_theme.slug)
            kept.append((user_slug, person_theme))
        ctx.config.rows[index] = replace(spec, person_themes=tuple(kept))


def _person_themes_to_read(ctx: EngineContext) -> dict[str, ThemeSpec]:
    return {
        person_theme.slug: person_theme
        for spec in ctx.config.rows
        if ctx.config.should_build(spec)
        for _, person_theme in spec.person_themes
    }


def load_theme_titles(
    ctx: EngineContext, users: list[UserProfile], library_index: dict[MediaType, dict[int, int]]
) -> None:
    """Read, once for the whole run, every theme an AI row builds tonight (#138), as seasons are read.

    A theme that cannot be read is recorded, not raised: its rows keep what they have, as a row whose
    sources are all down does, and every other row still builds. A no-user run reads nothing.
    """
    if not users:
        return
    wanted: dict[str, ThemeSpec] = {}
    for spec in ctx.config.rows:
        if ctx.config.should_build(spec) and spec.theme and _someone_uses_row_theme(spec, users):
            wanted[spec.theme.slug] = spec.theme
    _scope_person_themes(ctx, users, wanted)
    wanted.update(_person_themes_to_read(ctx))
    for slug, theme in wanted.items():
        loaded = _load_list(
            lambda theme=theme: load_theme(ctx.tmdb, ctx.plex, theme, library_index),
            slug=slug,
            noun=f"the {theme.name} theme",
            failures=ctx.theme_failures,
        )
        if loaded is None:
            continue
        ctx.theme_titles[slug] = loaded
        _log_title_counts(f"{theme.name} theme", loaded.titles)


def load_request_ledger(ctx: EngineContext, users: list[UserProfile]) -> None:
    """Read who-asked-for-what once per run, shared by every person's requests row (issue #127).

    Built only when a requests row is DUE and a source is configured, so a server without one pays
    nothing and another row's scoped run reads nothing; and never fatal — an unreadable source leaves
    ``complete=False``, which stops the row REMOVALS but not the rest of the night. ``users=[]`` is the
    privacy-sync shape (sweep + merge only): nothing is built for anyone, so nothing is read.

    Resolved against the whole roster (``ctx.roster``), not the scoped ``users``: a tag two people
    render to is ambiguous whoever is in tonight's run, and a subset would credit the one in scope.
    Likewise against every ENABLED requests row's pattern, not only the due rows': one row due alone
    would otherwise hand a tag two rows' patterns name two people for to the one its own names.
    ``config.rows`` is every enabled row on a scoped run too; only the due rows are built from it.
    """
    request_rows = [spec for spec in ctx.config.rows if spec.requests_row]
    sources = ctx.config.request_sources
    if not users or not any(map(ctx.config.should_build, request_rows)) or sources is None or not sources.any():
        return
    patterns = frozenset(spec.requests_tag_pattern for spec in request_rows if spec.requests_tag_pattern)
    ctx.request_ledger = collect_requests(sources, ctx.roster or users, patterns=patterns)
    for problem in ctx.request_ledger.problems:
        logger.warning("requests row: {}", problem)


def load_watchlist_ledger(ctx: EngineContext, users: list[UserProfile]) -> None:
    """Read each person's Plex watchlist once per run, for the people a watchlist row is due for.

    Built only when a watchlist row is DUE and there is something to read it with, and only for people in that row's
    audience who have not muted it, so another row's scoped run reads nothing. Never fatal: a read that
    fails leaves that person out of ``ledger.read``, which stops their row being REMOVED but not the rest of
    the night. So does a read where everyone came back empty (``distrust_an_all_empty_read``). Accounts are
    resolved against the whole roster (``ctx.roster``), as the request ledger does.
    """
    watchlist_rows = [spec for spec in ctx.config.rows if spec.watchlist_row and ctx.config.should_build(spec)]
    target = ctx.config.request_sources.overseerr if ctx.config.request_sources else None
    if not watchlist_rows or (target is None and ctx.watchlist_client is None):
        return
    viewers = [user for user in users if any(row_settings.wants_row(user, spec) for spec in watchlist_rows)]
    if not viewers:
        return
    ledger = WatchlistLedger() if target is None else collect_watchlists(target, ctx.roster or users, viewers)
    slugs = {spec.slug for spec in watchlist_rows}
    delivered = {person for (person, row, _library), picks in ctx.previous_picks.items() if row in slugs and picks}
    # Before plex.tv's reads go over it: titles read there would otherwise vouch for Seerr's empty answers.
    distrust_an_all_empty_read(ledger, {user.plex_account_id for user in viewers if user.slug in delivered})
    if ctx.watchlists_listed:
        ledger.read &= {account for account, titles in ledger.titles.items() if titles}
    if ctx.watchlist_client is not None:
        overlay_plex_watchlists(ledger, ctx.watchlist_client, viewers)
    ctx.watchlist_ledger = ledger
