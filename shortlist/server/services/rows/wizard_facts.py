"""What "Choose your rows" knows about this server. Reads our own databases, and Plex's play log only while no
watch history is stored yet. Writes nothing."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.curator import provider_configured
from shortlist.engine.models import MediaType, UserType
from shortlist.engine.themes.seasons import next_after, shown_on
from shortlist.server.catalogs.templates import get_template_definition
from shortlist.server.db.models import User, WatchedTitle, WatchlistTitle
from shortlist.server.db.scopes import BUILT_FOR, gets_rows
from shortlist.server.services.agents.lists import unusable
from shortlist.server.services.plans.plan import signed_in
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.services.runs import context_builder
from shortlist.server.services.similar_titles import POPULAR_DAYS, watched_recently
from shortlist.server.services.themes.season_catalogue import load_catalogue
from shortlist.server.services.watching.identity import (
    LOCAL_OWNER_ACCOUNT_ID,
    canonical_account_id,
    verified_owner_account_id,
)
from shortlist.server.settings_store import WATCHLIST_STATE_KEY, SettingsStore


def read_wizard_facts(state: State) -> dict:
    """The facts behind the suggested rows, over the people a run builds rows for.

    May call Plex, so run it off the event loop.

    Args:
        state: The app's state.

    Returns:
        The fields of `WizardFactsOut`. A fact that cannot be told is None.
    """
    with state.sessions() as session:
        people = [user for user in session.query(User).filter(*BUILT_FOR) if gets_rows(user)]
        ids = [user.id for user in people]
        accounts = {user.plex_account_id for user in people}
        home = sum(
            1 for u in people if u.user_type in (UserType.MANAGED.value, UserType.OWNER.value) or bool(u.restricted)
        )
        has_history = session.query(WatchedTitle.id).limit(1).first() is not None
        watched = (_watched_by(session, ids, 2), _watched_by(session, ids, 3)) if has_history else None
        watchlists = _watchlists(session, state.secrets, ids)
        next_season = _next_season(session)
        provider = SettingsStore(session, state.secrets).get("curator.provider")
    # Outside the session above: no database connection is held while Plex answers.
    if watched is None:
        watched = _watched_in_play_log(state, accounts)
    films, shows = _library_counts(state)
    return {
        "people": len(people),
        "home_people": home,
        "films": films,
        "shows": shows,
        "watched_by_two": watched[0],
        "watched_by_three": watched[1],
        "watchlists": watchlists,
        "next_season": next_season,
        "ai": _ai_on_schedule(state, provider),
    }


def _watched_by(session: Session, ids: list[int], watchers: int) -> int:
    titles = watched_recently(watchers, WatchedTitle.tmdb_id).where(WatchedTitle.user_id.in_(ids))
    return session.scalar(select(func.count()).select_from(titles.subquery())) or 0


def _watched_in_play_log(state: State, accounts: set[int]) -> tuple[int | None, int | None]:
    """The two watched-together counts from Plex's own play log, or Nones when it cannot be read.

    The log carries no TMDB ids, so a film held in two libraries counts as two.
    """
    try:
        plex = state.run_service.build_plex_reader()
        if plex is None:
            return None, None
        events = plex.play_history(since=datetime.now(UTC) - timedelta(days=POPULAR_DAYS))
        owner = None
        if any(event.plex_account_id == LOCAL_OWNER_ACCOUNT_ID for event in events):
            with state.sessions() as session:
                owner = verified_owner_account_id(session, plex)
    except Exception as e:
        logger.warning("row suggestions: Plex's play log could not be read ({}: {})", type(e).__name__, redact(str(e)))
        return None, None
    watchers: dict[int, set[int]] = defaultdict(set)
    for event in events:
        account = canonical_account_id(event.plex_account_id, owner)
        if account in accounts:
            watchers[event.show_rating_key or event.rating_key].add(account)
    return (
        sum(1 for seen in watchers.values() if len(seen) >= 2),
        sum(1 for seen in watchers.values() if len(seen) >= 3),
    )


def _watchlists(session: Session, secrets, ids: list[int]) -> int | None:
    # `watchlists.read` stamps `read_at` each time it records what it read.
    if not (SettingsStore(session, secrets).get(WATCHLIST_STATE_KEY) or {}).get("read_at"):
        return None
    listed = select(func.count(func.distinct(WatchlistTitle.user_id))).where(
        WatchlistTitle.user_id.in_(ids), WatchlistTitle.gone_at.is_(None)
    )
    return session.scalar(listed)


def _next_season(session: Session) -> dict | None:
    template = CollectionIn.model_validate(dict(get_template_definition("seasonal").effective_values))
    window_of = (template.seasons, template.season_lead_days, template.season_after_days)
    today = context_builder.local_now().date()
    catalogue = load_catalogue(session)
    window = shown_on(*window_of, today, catalogue=catalogue) or next_after(*window_of, today, catalogue=catalogue)
    if window is None:
        return None
    return {"name": window.season.name, "emoji": window.season.emoji, "starts": window.starts, "day": window.anchor}


def _library_counts(state: State) -> tuple[int | None, int | None]:
    table = state.run_service.library_table
    if table is None or not table.section_keys():
        return None, None
    return table.count_media(MediaType.MOVIE), table.count_media(MediaType.SHOW)


def _ai_on_schedule(state: State, provider: object) -> bool:
    # The run's own rule. It only speaks for an install signed in to an AI plan, so the provider is asked about too.
    return not unusable(state, "everyone", "schedule") and (provider_configured(provider) or signed_in(state))
