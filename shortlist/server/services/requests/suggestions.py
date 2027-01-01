"""The missing titles people see in their row in Plex or in an email, kept on the Requests page as suggestions.

A suggestion is a request with the status "suggested". It turns "pending" when a run picks the title or somebody adds
it to their Watchlist, and goes when nobody is shown it any more.
"""

from __future__ import annotations

from collections.abc import Collection as AbstractCollection
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from loguru import logger
from sqlalchemy import ColumnElement, text
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.models import MediaType, MissingTitle, RequestConfig, RequestWhy
from shortlist.engine.picking.limits import DETAILS_WORKERS, LookupGuard
from shortlist.engine.requests.missing import drop_what_apps_have
from shortlist.engine.threads import map_in_context
from shortlist.server.db.models import (
    Collection,
    MissingPick,
    PickOffer,
    RequestCandidate,
    TrailerFile,
    TrailerPick,
    User,
)
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.services.requests.filing import as_missing, missing_title, on_file, put_on_file, why_json
from shortlist.server.services.requests.offering import OFFER_AGAIN_AFTER
from shortlist.server.services.requests.pool import finding_rows, row_for
from shortlist.server.services.requests.title_state import Key, asked_for, handled_titles, owned_titles
from shortlist.server.services.requests.watchlists import effective_mode
from shortlist.server.services.trailers import overseerr
from shortlist.server.services.trailers.ledger import IN_PLEX
from shortlist.server.services.trailers.removal import confirm_owned
from shortlist.server.settings_store import SettingsStore


@dataclass
class Shown:
    """Who is shown one title now."""

    year: int | None = None
    in_rows: dict[int, tuple[str, str]] = field(default_factory=dict)  # user id -> the row's slug and name
    emailed: set[int] = field(default_factory=set)  # user ids

    @property
    def people(self) -> list[int]:
        return sorted(self.in_rows.keys() | self.emailed)


def shown_titles(session: Session, tmdb_ids: AbstractCollection[int] | None = None) -> dict[Key, Shown]:
    """Every title that somebody has a clip of in their row in Plex, or was emailed inside `OFFER_AGAIN_AFTER`.

    Args:
        session: An open session.
        tmdb_ids: Only titles with one of these ids. None is every title.
    """
    picks = (
        session.query(TrailerPick, Collection.slug, Collection.name)
        .join(Collection, Collection.id == TrailerPick.collection_id)
        .join(User, User.id == TrailerPick.user_id)
        .join(TrailerFile, (TrailerFile.tmdb_id == TrailerPick.tmdb_id) & (TrailerFile.media == TrailerPick.media))
        .filter(Collection.enabled, Collection.trailer_row, *IN_PLEX, *BUILT_FOR)
    )
    emails = (
        session.query(PickOffer)
        .join(User, User.id == PickOffer.user_id)
        .filter(PickOffer.channel == "email", PickOffer.offered_at > datetime.now(UTC) - OFFER_AGAIN_AFTER, *BUILT_FOR)
    )
    if tmdb_ids is not None:
        picks = picks.filter(TrailerPick.tmdb_id.in_(tmdb_ids))
        emails = emails.filter(PickOffer.tmdb_id.in_(tmdb_ids))
    shown: dict[Key, Shown] = {}
    for pick, slug, name in picks:
        shown.setdefault((pick.media, pick.tmdb_id), Shown(pick.year)).in_rows[pick.user_id] = (slug, name)
    for offer in emails:
        shown.setdefault((offer.media, offer.tmdb_id), Shown(offer.year)).emailed.add(offer.user_id)
    return shown


def needs_the_owner(session: Session) -> ColumnElement[bool]:
    """True for a request the owner is told about: while people can ask on their Watchlists, the ones they asked for,
    else every title that waits."""
    people_ask = effective_mode(SettingsStore(session).get) != "off"
    return asked_for() if people_ask else RequestCandidate.status == "pending"


def sync(state: State) -> None:
    """Bring the suggestions on the Requests page in line with what people are shown now.

    A title sent, rejected or waiting keeps its place, and so does one whose send is under way. Nothing is suggested
    while people can't ask for a title. While Shortlist is paused, or when the libraries can't be read, everything stays
    as it is.
    """
    cfg, tmdb = state.run_service.build_requests_context()
    with state.sessions() as session:
        if SettingsStore(session).get("paused_all"):
            return  # `put_right` is paused too, so Overseerr may be counting our clips as the titles
        offered = effective_mode(SettingsStore(session).get) != "off"
        shown = shown_titles(session) if cfg and offered else {}
        held = on_file(session)
        titles = {key: as_missing(row) for key, row in held.items() if row.status == "suggested" and key in shown}
    if cfg and shown:
        owned = _owned(state, shown)
        if owned is None:
            logger.info("suggestions: the libraries could not be read, so the list on the Requests page stays as it is")
            return
        overseerr.put_right(state, only=shown)  # or a clip Overseerr took for the film would count as the film
        titles |= _look_up(tmdb, cfg, {key: shown[key].year for key in shown.keys() - held.keys() - owned})
        missing = [title for key, title in titles.items() if key not in owned]
        wanted = {title.key for title in drop_what_apps_have(cfg, tmdb, missing) if not title.excluded}
        titles = {key: title for key, title in titles.items() if title.key in wanted}
    added, gone = _store(state, cfg, shown, titles)
    if added or gone:
        logger.info("suggestions: {} titles shown to people, {} new, {} gone", len(titles), added, gone)


def _owned(state: State, shown: dict[Key, Shown]) -> set[Key] | None:
    """Which of these titles a library holds, or None when that can't be told. A clip of ours is not the title."""
    owned = owned_titles(state, shown, refresh=False)
    if not owned:
        return owned
    return confirm_owned(state, state.run_service.build_context(dry_run=False, plex_only=True), owned)


def _look_up(tmdb: TmdbClient, cfg: RequestConfig, years: dict[Key, int | None]) -> dict[Key, MissingTitle]:
    """What TMDB says about each title, by its key. One it couldn't answer for is left out until the next time."""
    guard = LookupGuard()

    def read(key: Key) -> MissingTitle | None:
        media, tmdb_id = MediaType(key[0]), key[1]
        got = guard.call(f"{media} {tmdb_id}", lambda: tmdb.card_text(tmdb_id, media, cfg.display_language))
        card = got[0] if got else None
        title = missing_title(tmdb, key, years[key], {}) if card else None
        if card is None or title is None:
            return None
        return replace(title, title=card.title or title.title, overview=card.overview, poster_path=card.poster_path)

    with ThreadPoolExecutor(max_workers=DETAILS_WORKERS, thread_name_prefix="suggestions") as pool:
        found = map_in_context(pool, read, list(years))
        titles = {key: title for key, title in zip(years, found, strict=True) if title is not None}
    if unread := guard.failures + guard.skipped:
        logger.warning("suggestions: {} titles left out, TMDB could not be read ({})", unread, guard.reason)
    return titles


def _store(
    state: State, cfg: RequestConfig | None, shown: dict[Key, Shown], titles: dict[Key, MissingTitle]
) -> tuple[int, int]:
    """File ``titles`` as suggestions and drop every other one. Returns how many are new and how many went."""
    added = gone = 0
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        if effective_mode(SettingsStore(session).get) == "off":
            titles = {}
        # Read again: the lookups take time, and a title may have been sent or asked for meanwhile.
        rows, handled = on_file(session), handled_titles(session)
        people = {user.id: user for user in session.query(User).filter(*BUILT_FOR)}
        titles = {key: title for key, title in titles.items() if not people.keys().isdisjoint(shown[key].people)}
        for key, row in rows.items():
            if row.status == "suggested" and key not in titles and key not in handled:
                session.delete(row)
                gone += 1
        ids = [tmdb_id for _media, tmdb_id in titles]
        found = finding_rows(session, ids)
        picks = session.query(MissingPick).filter(MissingPick.tmdb_id.in_(ids))
        # The watched title it is like, and whether only an AI found it.
        found_by = {
            (p.media, p.tmdb_id, p.user_id): (p.seed_title, bool(p.ai_row_slug and not p.row_slug)) for p in picks
        }
        for key, title in titles.items():
            row = rows.get(key)
            if key in handled or (row is not None and row.status != "suggested"):
                continue
            if row is None:
                row = put_on_file(session, title, status="suggested", rows=rows)
                added += 1
            who = [people[user_id] for user_id in shown[key].people if user_id in people]
            row.wanters = sorted(user.username for user in who)
            row.demand = len(who)
            row.tags = sorted(user.slug for user in who) if cfg and cfg.auto_user_tag else []
            row.why = [_reason(user, shown[key], *found_by.get((*key, user.id), ("", False))) for user in who]
            row.row_slug = row_for(found.get(key, {}), shown[key].people)
        session.commit()
    return added, gone


def _reason(user: User, shown: Shown, seed: str, by_ai: bool) -> dict:
    """Why one person is shown the title, as a request keeps its reasons."""
    slug, name = shown.in_rows.get(user.id, ("", "their email"))
    source = "ai" if by_ai else "suggested"
    why = RequestWhy(user.username, name, seed=seed, source=source, row_slug=slug, account_id=user.plex_account_id)
    return why_json(why)
