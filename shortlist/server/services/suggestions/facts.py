"""What is true about each row, counted by SQL. Every number a suggestion shows comes from here."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from shortlist.engine.rows.placeholders import (
    LIBRARY_NAME,
    SEASON,
    SEASON_EMOJI,
    THEME,
    THEME_EMOJI,
    TOP_SEED,
    USER,
    names_a_seed,
)
from shortlist.server.db.models import (
    DEFAULT_SLUG,
    Collection,
    CollectionAudience,
    Delivery,
    PickRow,
    Run,
    RunSharedRow,
    SharedRowWatch,
    Theme,
    User,
)
from shortlist.server.db.scopes import BUILT_FOR, gets_rows
from shortlist.server.services import report_service
from shortlist.server.settings_store import SettingsStore

#: The window "played from it" is counted over.
PLAYED_DAYS = 30
#: Deliveries further apart than this end a stretch: the row was off or not building in between.
_GAP_DAYS = 7
_MEDIA_WORDS = {"movie": "Movies", "show": "TV Shows", "both": "Movies and TV Shows"}


@dataclass(frozen=True)
class RowFacts:
    collection_id: int
    #: The name template, placeholders and all.
    template: str
    #: The template as words, for the owner's screen.
    name: str
    age_days: int
    people: int
    played: int
    #: Days since a new title last entered the row; None when that says nothing (a shared row, or one not building).
    unchanged_days: int | None
    #: How often the titles are picked again, in days; None for a row without that setting.
    refresh_days: int | None


def row_facts(session: Session, secrets, now: datetime) -> list[RowFacts]:
    """The facts of every row a suggestion may be about.

    Rows that are off, follow seasons or only some weekdays, end by themselves (movie night) or hold trailers are
    left out: nobody playing from them says nothing about whether they should stay.
    """
    store = SettingsStore(session, secrets)
    default_template = str(store.get("row.name_template") or "")
    global_refresh = int(store.get("recommendations.refresh_days"))
    enabled = session.scalars(select(User).where(*BUILT_FOR)).all()
    # Someone paused has no row of their own, and still sees and plays from one everybody shares.
    everyone = {user.id: user.slug for user in enabled}
    with_their_own = {user.id: user.slug for user in enabled if gets_rows(user)}
    rows = session.scalars(
        select(Collection).where(Collection.enabled.is_(True)).order_by(Collection.sort_order, Collection.id)
    ).all()
    rows = [r for r in rows if not (r.seasons or r.show_days or r.movie_night or r.trailer_row)]
    facts = []
    for row in rows:
        age_days = _stretch_days(session, row.slug, now)
        if age_days is None:
            continue
        template = default_template if row.slug == DEFAULT_SLUG else (row.name_template or row.name)
        holders = _holders(session, row, everyone if row.build == "shared" else with_their_own)
        facts.append(
            RowFacts(
                collection_id=row.id,
                template=template,
                name=display_name(session, row, template),
                age_days=age_days,
                people=len(holders),
                played=_played(session, row.slug, holders, now - timedelta(days=PLAYED_DAYS)),
                unchanged_days=(
                    _unchanged_days(session, row.slug, holders, now, age_days) if row.build == "per_person" else None
                ),
                refresh_days=_cadence(row, template, global_refresh),
            )
        )
    return facts


def _stretch_days(session: Session, slug: str, now: datetime) -> int | None:
    """How long the row has been delivered without a break; None when it is not being delivered now.

    Per-person rows are dated by their picks, shared rows by their own runs' records.
    """
    picked = select(func.date(PickRow.created_at)).where(PickRow.collection_slug == slug)
    shared = (
        select(func.date(RunSharedRow.delivered_at))
        .join(Run, Run.id == RunSharedRow.run_id)
        .where(*report_service.shared_delivery_filters_for([slug]))
    )
    days = sorted(
        (date.fromisoformat(day) for query in (picked, shared) for day in session.scalars(query.distinct())),
        reverse=True,
    )
    if not days or (now.date() - days[0]).days > _GAP_DAYS:
        return None
    start = days[0]
    for day in days[1:]:
        if (start - day).days > _GAP_DAYS:
            break
        start = day
    return (now.date() - start).days


def _cadence(row: Collection, template: str, global_refresh: int) -> int | None:
    """The row's `refresh_days` in effect, or None where the editor offers no such setting.

    A row about one watch is rebuilt nightly whatever it says, as `engine.rows.settings.effective_refresh_days` does.
    """
    if row.build != "per_person" or row.requests_row or row.watchlist_row or row.theme_id or row.theme_mode != "fixed":
        return None
    if names_a_seed(template) or (row.seed_window or 1) > 1:
        return 1
    return row.refresh_days if row.refresh_days is not None else global_refresh


def _holders(session: Session, row: Collection, enabled: dict[int, str]) -> set[int]:
    """The people switched on who have the row: its audience, and for a row each their own, a collection."""
    audience = set(enabled)
    if row.audience != "everyone":
        chosen = select(CollectionAudience.user_id).where(CollectionAudience.collection_id == row.id)
        audience &= set(session.scalars(chosen))
    if row.build == "shared":
        return audience
    delivered = set(session.scalars(select(Delivery.user_slug).where(Delivery.collection_slug == row.slug)))
    return {user_id for user_id in audience if enabled[user_id] in delivered}


def _played(session: Session, slug: str, holders: set[int], since: datetime) -> int:
    picked = select(PickRow.user_id).where(PickRow.collection_slug == slug, PickRow.watched_at >= since)
    shared = select(SharedRowWatch.user_id).where(
        SharedRowWatch.collection_slug == slug, SharedRowWatch.watched_at >= since
    )
    query = select(func.count(User.id)).where(User.id.in_(holders), or_(User.id.in_(picked), User.id.in_(shared)))
    return session.scalar(query) or 0


def _unchanged_days(session: Session, slug: str, holders: set[int], now: datetime, age_days: int) -> int | None:
    """Days since a new title entered anyone's copy of the row, their first delivery not counted.

    Never more than ``age_days``: nothing is said about time the row was not being delivered.
    """
    firsts = (
        select(PickRow.user_id.label("user_id"), func.min(PickRow.created_at).label("first"))
        .where(PickRow.collection_slug == slug, PickRow.user_id.in_(holders))
        .group_by(PickRow.user_id, PickRow.tmdb_id, PickRow.media_type)
        .subquery()
    )
    joined = select(firsts.c.user_id, func.min(firsts.c.first).label("joined")).group_by(firsts.c.user_id).subquery()
    # A day's grace: one delivery to two libraries is written some seconds apart, and is still the first one.
    changed = session.scalar(
        select(func.max(firsts.c.first))
        .join(joined, joined.c.user_id == firsts.c.user_id)
        .where(func.julianday(firsts.c.first) - func.julianday(joined.c.joined) > 1)
    )
    since = changed or session.scalar(select(func.min(joined.c.joined)))
    return None if since is None else min((now - since).days, age_days)


def display_name(session: Session, row: Collection, template: str) -> str:
    """A row's template as words, as the Rows page reads it."""
    theme = session.get(Theme, row.theme_id) if row.theme_id else None
    words = {
        LIBRARY_NAME: _MEDIA_WORDS.get(row.media, _MEDIA_WORDS["both"]),
        USER: "each person",
        TOP_SEED: "their latest watch",
        SEASON_EMOJI: "",
        SEASON: "the season",
        THEME_EMOJI: (theme.emoji or "") if theme else "",
        THEME: theme.name if theme else "the theme",
    }
    for token, word in words.items():
        template = template.replace(token, word)
    return " ".join(template.split()) or row.name
