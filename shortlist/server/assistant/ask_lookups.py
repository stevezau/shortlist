"""What Ask Shortlist looks up beyond the assistant's own tools: watching, picks, the server's health, the library.

Deliberately not registered for MCP clients: some of it is one person's watch history. Reads only.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from shortlist import __version__
from shortlist.engine.clients.http_retry import redact
from shortlist.engine.models import DEFAULT_ROW_TEMPLATE, MediaType
from shortlist.server.assistant.snapshots import audience_ids
from shortlist.server.db.models import (
    Collection,
    Event,
    Job,
    PickRow,
    Run,
    RunSharedRow,
    RunUser,
    SharedRowWatch,
    User,
    WatchedTitle,
    iso_utc,
)
from shortlist.server.db.scopes import FULL_RUN
from shortlist.server.notifications import SOURCE_NAMES, build_notifications
from shortlist.server.services import report_service
from shortlist.server.services.audit import service_error_filters
from shortlist.server.services.library import find
from shortlist.server.services.rows.wizard_facts import read_wizard_facts
from shortlist.server.settings_store import SettingsStore

#: Lines in one answer. What is left out is always said, so a short list never reads as the whole story.
LINES = 25
#: How far back a pick is looked for. A row still on Plex was sent there by a run more recent than this.
PICK_DAYS = 30
PROBLEM_DAYS = 7
MAX_ERROR_CHARS = 400
#: An email address, or a number long enough to be a plex.tv account id.
_PRIVATE = re.compile(r"[^\s@<>]+@[^\s@<>]+|\b\d{6,}\b")


def _kind(media_type: str) -> str:
    return "film" if media_type == MediaType.MOVIE.value else "show"


def _namer(session: Session) -> report_service.RowNamer:
    return report_service.RowNamer(session, SettingsStore(session).get("row.name_template") or DEFAULT_ROW_TEMPLATE)


def _person(session: Session, name: str) -> User:
    """The one person this name means, by nickname, friendly name or username.

    Raises:
        ToolError: Nobody, or more than one person, has it.
    """
    wanted = name.strip().casefold()
    people = session.scalars(select(User).where(User.removed_at.is_(None)).order_by(User.id)).all()

    def named(fits: Callable[[str], bool]) -> list[User]:
        return [
            person
            for person in people
            if any(
                value and fits(value.casefold()) for value in (person.nickname, person.friendly_name, person.username)
            )
        ]

    found = named(lambda value: value == wanted) or (named(lambda value: wanted in value) if wanted else [])
    if not found:
        raise ToolError(f"Nobody on this server is called {name!r}. shortlist_list_people has every name.")
    if len(found) > 1:
        names = ", ".join(person.display_name for person in found[:10])
        raise ToolError(f"More than one person fits {name!r}: {names}. Use one of these names.")
    return found[0]


def watch_report(state, days: str) -> dict:
    """The dashboard's tracking report, cut down to what answers a question about watching."""
    with state.sessions() as session:
        report = report_service.cached_effectiveness(session, days)

    def keep(entry: dict, *keys: str) -> dict:
        return {key: entry.get(key) for key in keys}

    return {
        "days": days,
        "first_pick": report.get("first_pick"),
        "overall": keep(
            report.get("overall", {}), "delivered", "watched", "finished", "bounced", "dropped", "avg_days_to_watch"
        ),
        "people": keep(report.get("coverage", {}), "users_enabled", "users_watched"),
        "rows": [
            keep(row, "name", "library", "delivered", "watched", "finished", "deleted")
            for row in report.get("per_row", [])
        ],
        "each_person": [
            {"person": line["display_name"], **keep(line, "delivered", "watched", "finished")}
            for line in report.get("per_user", [])
        ],
        "most_watched": [keep(title, "title", "year", "watchers", "rows") for title in report.get("top_titles", [])],
        "newest_watches_note": (
            f"Only the {report_service.RECENT_LIMIT} newest from everyone together. Someone missing here may well "
            "have watched something: look them up with shortlist_person_watches."
        ),
        "newest_watches": [
            {
                "person": line.get("display_name"),
                "title": line.get("title"),
                "row": line.get("row"),
                "when": line.get("watched_at"),
                "finished": bool(line.get("finished_at")),
            }
            for line in report.get("recent", [])
        ],
    }


def person_watches(state, name: str, days: str) -> dict:
    """What one person watched, newest first: the titles a row had picked for them, and everything on Plex."""
    window = report_service.WINDOWS[days]
    since = None if window is None else datetime.now(UTC) - timedelta(days=window)
    with state.sessions() as session:
        person = _person(session, name)
        credited = _credited(session, person.id)
        everything = _on_plex(session, person.id, since)
        picked = [line for line in credited.values() if since is None or line["when"] >= since]
        picked.sort(key=lambda line: line["when"], reverse=True)
        return {
            "person": person.display_name,
            "days": days,
            "plex_last_read": SettingsStore(session).get("report.watch_synced_at"),
            "picked_by_a_row_first": {
                "titles": len(picked),
                "newest": [{**line, "when": iso_utc(line["when"])} for line in picked[:LINES]],
            },
            "everything_on_plex": {
                "titles": len(everything),
                "newest": [
                    {
                        "title": watched.title,
                        "year": watched.year,
                        "kind": _kind(watched.media_type),
                        "when": iso_utc(when),
                        "from_row": credited.get((watched.tmdb_id, watched.media_type), {}).get("row"),
                        **(
                            {"episodes_watched": f"{watched.viewed_leaf_count or 0} of {watched.leaf_count}"}
                            if watched.leaf_count
                            else {}
                        ),
                    }
                    for watched, when in everything[:LINES]
                ],
            },
        }


def _on_plex(session: Session, user_id: int, since: datetime | None) -> list[tuple[WatchedTitle, datetime]]:
    """Each title Plex says this person watched and when, newest first."""
    # A copied watch carries its true date beside the day it was copied.
    at = func.coalesce(WatchedTitle.source_viewed_at, WatchedTitle.viewed_at)
    query = select(WatchedTitle, at).where(WatchedTitle.user_id == user_id).order_by(at.desc())
    if since is not None:
        query = query.where(at >= since)
    titles: dict[tuple, tuple[WatchedTitle, datetime]] = {}
    for watched, when in session.execute(query):
        # One title can be in two libraries.
        titles.setdefault((watched.media_type, watched.tmdb_id or watched.title), (watched, when))
    return list(titles.values())


def _credited(session: Session, user_id: int) -> dict[tuple[int, str], dict]:
    """The titles this person watched after a row picked them, which is what the dashboard counts.

    Kept apart from Plex's own list: a title that has since left the library is in this one only.
    """
    namer = _namer(session)
    credited: dict[tuple[int, str], dict] = {}

    def credit(watch: PickRow | SharedRowWatch, row: str) -> None:
        credited[(watch.tmdb_id, watch.media_type)] = {
            "title": watch.title,
            "kind": _kind(watch.media_type),
            "row": row,
            "when": watch.watched_at,
            "finished": watch.finished_at is not None,
        }

    shared = select(SharedRowWatch).where(SharedRowWatch.user_id == user_id, SharedRowWatch.watched_at.is_not(None))
    for watch in session.scalars(shared):
        credit(watch, namer.label(watch.collection_slug, ""))
    # Every pick of a title carries the same watch, so the newest one names the row.
    own = select(PickRow).where(PickRow.user_id == user_id, PickRow.watched_at.is_not(None)).order_by(PickRow.id)
    for pick in session.scalars(own):
        credit(pick, namer.label(pick.collection_slug, pick.library))
    return credited


def find_picks(state, name: str, title: str) -> dict:
    """Why titles are in rows: each pick's own reason, newest first.

    Args:
        state: The app's state.
        name: One person, or empty for everyone.
        title: Words from a title, or empty for everything ``name``'s rows hold now.

    Raises:
        ToolError: Neither was given, or the name fits nobody or several people.
    """
    title = title.strip()
    if not name.strip() and not title:
        raise ToolError("Give a title, a person or both. Ask the owner which title they mean.")
    with state.sessions() as session:
        person = _person(session, name) if name.strip() else None
        picks = _personal_picks(session, person, title) + _shared_picks(session, person, title)
    return {
        "days": PICK_DAYS,
        "found": len(picks),
        "picks": picks[:LINES],
        "note": "Titles score by how alike they are to what the person watched. 'reason' is what the row recorded.",
    }


def _from(sources: list[str]) -> list[str]:
    """Where a pick was found, leaving out the ids that have no name on any page."""
    return [SOURCE_NAMES[source] for source in sources if source in SOURCE_NAMES]


def _personal_picks(session: Session, person: User | None, title: str) -> list[dict]:
    since = datetime.now(UTC) - timedelta(days=PICK_DAYS)
    # The newest run of each row is what is on Plex now; a kept title is written again by every run.
    newest = (
        select(PickRow.user_id, PickRow.collection_slug, PickRow.section_key, func.max(PickRow.run_id))
        .where(PickRow.created_at >= since)
        .group_by(PickRow.user_id, PickRow.collection_slug, PickRow.section_key)
    )
    if person is not None:
        newest = newest.where(PickRow.user_id == person.id)
    current = {tuple(line) for line in session.execute(newest)}
    query = select(PickRow, User).join(User, User.id == PickRow.user_id).where(PickRow.created_at >= since)
    if person is not None:
        query = query.where(PickRow.user_id == person.id)
    if title:
        query = query.where(PickRow.title.icontains(title, autoescape=True))
    else:
        runs = {run_id for *_, run_id in current}
        query = query.where(PickRow.run_id.in_(runs))
    # A deleted row keeps its picks, and one that is switched off is not on Plex.
    switched_on = dict(session.execute(select(Collection.slug, Collection.enabled)).all())
    namer = _namer(session)
    lines: dict[tuple, dict] = {}
    for pick, user in session.execute(query.order_by(PickRow.id.desc())):
        place = (pick.user_id, pick.collection_slug, pick.section_key)
        now = (*place, pick.run_id) in current and switched_on.get(pick.collection_slug, False)
        if pick.collection_slug not in switched_on or not (title or now):
            continue
        lines.setdefault(
            (*place, pick.tmdb_id, pick.media_type),
            {
                "title": pick.title,
                "year": pick.year,
                "person": user.display_name,
                "row": namer.label(pick.collection_slug, pick.library),
                "in_the_row_now": now,
                "reason": pick.reason or None,
                "like": pick.seed_title,
                "found_by": _from(pick.source_list),
                "chosen": iso_utc(pick.built_at or pick.created_at),
            },
        )
    # Current picks first, and otherwise as read: newest first.
    return sorted(lines.values(), key=lambda line: not line["in_the_row_now"])


def _shared_picks(session: Session, person: User | None, title: str) -> list[dict]:
    """The same for the rows built once for several people, from the newest delivery of each."""
    rows = [
        row
        for row in session.scalars(select(Collection).where(Collection.build == "shared"))
        if person is None or person.id in audience_ids(session, row)
    ]
    switched_on = {row.slug: row.enabled for row in rows if row.enabled or title}
    newest = (
        select(RunSharedRow.collection_slug, func.max(RunSharedRow.run_id))
        .join(Run, Run.id == RunSharedRow.run_id)
        .where(
            *report_service.shared_delivery_filters_for(list(switched_on)),
            func.json_array_length(RunSharedRow.picks) > 0,
        )
        .group_by(RunSharedRow.collection_slug)
    )
    found = session.scalars(
        select(RunSharedRow).where(tuple_(RunSharedRow.collection_slug, RunSharedRow.run_id).in_(newest))
    )
    return [
        {
            "title": pick.get("title"),
            "year": pick.get("year"),
            "person": "everyone who gets this row",
            "row": shared.row_title or shared.collection_slug,
            "in_the_row_now": switched_on[shared.collection_slug],
            "reason": pick.get("reason") or None,
            "like": pick.get("seed_title"),
            "found_by": _from(pick.get("sources") or []),
            "chosen": iso_utc(shared.delivered_at),
        }
        for shared in found
        for pick in shared.picks
        if title.casefold() in (pick.get("title") or "").casefold()
    ]


def server_status(state) -> dict:
    """What is failing or needs the owner, and how big the server is. May ask Plex, so run it off the event loop."""
    since = datetime.now(UTC) - timedelta(days=PROBLEM_DAYS)
    with state.sessions() as session:
        alerts = build_notifications(session, SettingsStore(session), __version__)
        errors = select(Event).where(*service_error_filters(session), Event.ts >= since).order_by(Event.id.desc())
        status = {
            "alerts": [
                {"severity": alert["severity"], "title": alert["title"], "body": _shown(alert["body"])}
                for alert in alerts
            ],
            "errors": [
                {"when": iso_utc(event.ts), "about": event.scope, "error": _why(event.message)}
                for event in session.scalars(errors.limit(10))
            ],
            "failed_jobs": _failed_jobs(session, since),
            "last_runs": _last_runs(session),
            "covers_days": PROBLEM_DAYS,
        }
    facts = read_wizard_facts(state)
    season = facts.pop("next_season")
    if season is not None:
        facts["next_season"] = {
            "name": season["name"],
            "date": str(season["day"]),
            "seasonal_row_starts": str(season["starts"]),
        }
    return {**status, "server": facts}


def _shown(words: object) -> str:
    """An error's text as the AI provider may read it: no keys, email addresses or account ids."""
    return _PRIVATE.sub("[hidden]", redact(str(words or "")))[:MAX_ERROR_CHARS]


def _why(message: dict | None) -> str:
    """An audit entry's own words for what went wrong. Its other fields say who it was about, so they stay here."""
    return _shown(next((message[key] for key in ("error", "detail", "reason") if (message or {}).get(key)), ""))


def _failed_jobs(session: Session, since: datetime) -> list[dict]:
    """Background jobs that gave up, one line per kind, and whether that kind has worked since."""
    failed = session.execute(
        select(Job.kind, func.count(), func.max(Job.id), func.max(Job.finished_at))
        .where(Job.status == "failed", Job.created_at >= since)
        .group_by(Job.kind)
    ).all()
    lines = []
    for kind, times, last_id, at in failed:
        last = session.get(Job, last_id)
        worked = select(Job.id).where(Job.kind == kind, Job.status == "done", Job.id > last_id).limit(1)
        lines.append(
            {
                "job": kind,
                "times": times,
                "last_failed": iso_utc(at),
                "worked_since": session.scalar(worked) is not None,
                "error": _shown(last and last.error),
            }
        )
    return lines


def _last_runs(session: Session) -> list[dict]:
    runs = session.scalars(select(Run).where(FULL_RUN).order_by(Run.id.desc()).limit(3)).all()
    failed: dict[int, int] = {}
    for model in (RunUser, RunSharedRow):
        counts = (
            select(model.run_id, func.count())
            .where(model.run_id.in_([run.id for run in runs]), model.status == "error")
            .group_by(model.run_id)
        )
        for run_id, count in session.execute(counts):
            failed[run_id] = failed.get(run_id, 0) + count
    return [
        {
            "id": run.id,
            "status": run.status,
            "dry_run": run.dry_run,
            "started": iso_utc(run.began_at or run.started_at),
            "finished": iso_utc(run.finished_at),
            "people_or_rows_failed": failed.get(run.id, 0),
        }
        for run in runs
    ]


def search_library(state, words: str, media: str, filters: find.Filters, sort: find.Sort) -> dict:
    """The Library page's search.

    Raises:
        ToolError: Nothing to search for, or a genre, age rating or country no title here has.
    """
    kind = None if media == "both" else MediaType(media)
    options = find.filter_options(state, kind)
    filters = replace(
        filters,
        genre=_one_of("genre", filters.genre, options.genres),
        age_rating=_one_of("age rating", filters.age_rating, options.age_ratings),
        country=_one_of("country", filters.country, options.countries),
    )
    if not words.strip() and not filters.active and sort == "best":
        raise ToolError("Give some words, a filter or a sort order.")
    found = find.search(state, words.strip(), kind, filters, sort)
    titles = [*found["named"], *found["close"], *found["found"]]
    return {
        # A search by words ranks titles and stops; only filters alone have a count of everything that fits.
        "titles_that_fit": found.get("total", "unknown: these are the best matches only"),
        "shown": min(len(titles), LINES),
        "titles": [
            {
                "title": title["title"],
                "year": title["year"],
                "kind": _kind(title["media"]),
                "imdb": title["imdb"],
                "genres": title["genres"],
                "age_rating": title["content_rating"],
            }
            for title in titles[:LINES]
        ],
        "titles_with_an_imdb_rating": options.rated,
    }


def _one_of(what: str, wanted: str | None, held: list[str]) -> str | None:
    if not wanted or not wanted.strip():
        return None
    match = next((value for value in held if value.casefold() == wanted.strip().casefold()), None)
    if match is None:
        raise ToolError(f"No title here has the {what} {wanted!r}. Use one of: {', '.join(held)}.")
    return match
