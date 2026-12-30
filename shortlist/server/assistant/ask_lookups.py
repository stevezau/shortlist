"""What Ask Shortlist looks up beyond the assistant's own tools: watching, picks, the server's health, the library.

Deliberately not registered for MCP clients: some of it is one person's watch history. Reads only.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from shortlist import __version__
from shortlist.engine.clients.http_retry import redact
from shortlist.engine.models import DEFAULT_ROW_TEMPLATE, MediaType
from shortlist.server.db.models import (
    Event,
    Job,
    PickRow,
    RowDeliverySnapshot,
    Run,
    RunSharedRow,
    RunUser,
    User,
    iso_utc,
)
from shortlist.server.db.scopes import FULL_RUN
from shortlist.server.db.session import title_contains
from shortlist.server.notifications import SOURCE_NAMES, build_notifications
from shortlist.server.services import report_service
from shortlist.server.services.audit import service_error_filters
from shortlist.server.services.library import find
from shortlist.server.services.redaction import hide_account_ids, hide_address_domains, known_identifiers, redact_all
from shortlist.server.services.rows.delivery_snapshots import current_pick_ids, current_snapshots
from shortlist.server.services.rows.wizard_facts import read_wizard_facts
from shortlist.server.settings_store import SettingsStore

#: Lines in one answer. The whole count goes with them, so a short list never reads as the whole story.
LINES = 25
#: How far back a pick that is no longer in its row is looked for.
PICK_DAYS = 30
PROBLEM_DAYS = 7
ERRORS_SHOWN = 10
MAX_ERROR_CHARS = 400


def _kind(media_type: str) -> str:
    return "film" if media_type == MediaType.MOVIE.value else "show"


def _namer(session: Session) -> report_service.RowNamer:
    return report_service.RowNamer(session, SettingsStore(session).get("row.name_template") or DEFAULT_ROW_TEMPLATE)


def _person(session: Session, name: str) -> User:
    """The one person with this nickname, friendly name or username, or with it as a whole word in theirs.

    Raises:
        ToolError: Nobody, or more than one person, has it. Names it is only a part of are suggested, never used:
            "Ann" must not answer with what Joanna watched.
    """
    wanted = name.strip().casefold()
    people = []
    for person in session.scalars(select(User).where(User.removed_at.is_(None)).order_by(User.id)):
        names = [value for value in (person.nickname, person.friendly_name, person.username) if value]
        # The AI is shown an e-mail address without its domain, and asks by what it was shown.
        people.append((person, {value.casefold() for name in names for value in (name, hide_address_domains(name))}))

    def named(fits: Callable[[str], bool]) -> list[User]:
        return [person for person, values in people if any(map(fits, values))]

    word = re.compile(rf"(?<!\w){re.escape(wanted)}(?!\w)")
    found = named(lambda value: value == wanted) or (named(lambda value: bool(word.search(value))) if wanted else [])
    if len(found) == 1:
        return found[0]
    close = found or (named(lambda value: wanted in value) if wanted else [])
    if close:
        names = ", ".join(person.display_name for person in close[:10])
        raise ToolError(f"{name!r} is not one person's name here. Close names: {names}. Ask the owner who they mean.")
    raise ToolError(f"Nobody on this server is called {name!r}. List the people to find the right name.")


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
            report.get("overall", {}),
            "delivered",
            "watched",
            "finished",
            "bounced",
            "dropped",
            "viewing_share",
            "median_days_to_watch",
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
        user_id, display_name = person.id, person.display_name
        # The dashboard's own reading. A title that has since left the library is in this one only.
        outcomes = report_service.resolve_outcomes(session, since, user_id=user_id)
        namer = _namer(session)
        picked = [
            {
                "title": entry["title"],
                "kind": _kind(entry["media_type"]),
                "row": namer.label(entry["row"], entry["library"]),
                "when": iso_utc(entry["watched_at"] or entry["finished_at"]),
                "outcome": entry["outcome"],
            }
            for entry in outcomes.values()
        ]
    rows = {(tmdb_id, media): line["row"] for (_, tmdb_id, media), line in zip(outcomes, picked, strict=True)}
    picked.sort(key=lambda line: line["when"], reverse=True)
    watched = state.run_service.user_watched(user_id, since=since, limit=LINES)
    return {
        "person": display_name,
        "days": days,
        # Someone whose history can't be read has no watches here, which is not the same as watching nothing.
        "plex_history_read": watched["last_full_sync_at"] or "never in full, so watches can be missing",
        "picked_by_a_row_first": {"titles": len(picked), "newest": picked[:LINES]},
        "everything_on_plex": {
            "titles": watched["total"],
            "newest": [
                {
                    "title": item["title"],
                    "year": item["year"],
                    "kind": _kind(item["media_type"]),
                    "when": item["watched_at"],
                    "from_row": rows.get((item["tmdb_id"], item["media_type"])),
                    **(
                        {"episodes_watched": f"{item['viewed_leaf_count'] or 0} of {item['leaf_count']}"}
                        if item["leaf_count"]
                        else {}
                    ),
                }
                for item in watched["items"]
            ],
        },
    }


def find_picks(state, name: str, title: str) -> dict:
    """Why titles are in rows: each pick's own reason, what is on Plex now first, then newest first.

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
        snapshots = current_snapshots(session)
        current = {pick for picks in current_pick_ids(session, snapshots=snapshots).values() for pick in picks}
        namer = _namer(session)
        own = _own_picks(session, person, title, current, namer)
        shared = _shared_picks(session, person, title, snapshots, namer)
        # A title on its own can fit thousands; what one person's rows hold now is short, and counted by row.
        lines = [*_own_lines(session, own[:LINES] if title else own, current, namer), *shared]
        lines.sort(key=lambda line: not line["in_the_row_now"])
        by_row = {} if title else {"titles_in_each_row": dict(Counter(line["row"] for line in lines))}
        return {"days": PICK_DAYS, "found": len(own) + len(shared), **by_row, "picks": lines[:LINES]}


def _found_by(sources: list[str]) -> list[str]:
    """Where a pick was found, leaving out the ids that have no name on any page."""
    return [SOURCE_NAMES[source] for source in sources if source in SOURCE_NAMES]


def _own_picks(
    session: Session, person: User | None, title: str, current: set[int], namer: report_service.RowNamer
) -> list[int]:
    """The picks of rows built for each person, one per title in a row: those on Plex now (``current``), then newest."""
    # Every run writes a kept title again.
    pick = (PickRow.user_id, PickRow.collection_slug, PickRow.section_key, PickRow.tmdb_id, PickRow.media_type)
    query = select(func.max(PickRow.id), *pick).group_by(*pick)
    if person is not None:
        query = query.where(PickRow.user_id == person.id)
    if title:
        query = query.where(title_contains(PickRow.title, title))
    found = {tuple(key): pick_id for pick_id, *key in session.execute(query.where(PickRow.id.in_(current)))}
    if title:
        since = datetime.now(UTC) - timedelta(days=PICK_DAYS)
        for pick_id, *key in session.execute(query.where(PickRow.created_at >= since)):
            found.setdefault(tuple(key), pick_id)
    # A deleted row leaves its picks behind.
    kept = [pick_id for (_, slug, *_), pick_id in found.items() if namer.template(slug) is not None]
    return sorted(kept, key=lambda pick_id: (pick_id in current, pick_id), reverse=True)


def _own_lines(session: Session, pick_ids: list[int], current: set[int], namer: report_service.RowNamer) -> list[dict]:
    named = {pick.id: (pick, name) for pick, name in report_service.picks_with_delivered_names(session, pick_ids)}
    owners = {pick.user_id for pick, _ in named.values()}
    people = {user.id: user.display_name for user in session.scalars(select(User).where(User.id.in_(owners)))}
    lines = []
    for pick_id in pick_ids:
        pick, name = named[pick_id]
        lines.append(
            {
                "title": pick.title,
                "year": pick.year,
                "person": people[pick.user_id],
                "row": name or namer.label(pick.collection_slug, pick.library),
                "in_the_row_now": pick_id in current,
                "reason": pick.reason or None,
                "like": pick.seed_title,
                "found_by": _found_by(pick.source_list),
                "chosen": iso_utc(pick.built_at or pick.created_at),
            }
        )
    return lines


def _shared_picks(
    session: Session,
    person: User | None,
    title: str,
    snapshots: list[RowDeliverySnapshot],
    namer: report_service.RowNamer,
) -> list[dict]:
    """What the rows built once for several people hold now, for ``person`` only the ones they get."""
    shown = [
        row
        for row in snapshots
        if row.shared
        and (
            person is None
            or (
                (row.audience is None or person.plex_account_id in row.audience)
                and person.plex_account_id not in (row.muted or [])
            )
        )
    ]
    built = _shared_builds(session, list({row.collection_slug for row in shown}))
    lines = []
    for row in shown:
        name, reasons = built.get(row.collection_slug, ("", {}))
        for item in row.picks:
            if title.lower() not in item["title"].lower():  # As `title_contains` compares them.
                continue
            pick = reasons.get((item["tmdb_id"], item["media_type"]), {})
            lines.append(
                {
                    "title": item["title"],
                    "year": pick.get("year"),
                    "person": "everyone who gets this row",
                    "row": name or namer.label(row.collection_slug, ""),
                    "in_the_row_now": True,
                    "reason": pick.get("reason") or None,
                    "like": pick.get("seed_title"),
                    "found_by": _found_by(pick.get("sources") or []),
                    "chosen": iso_utc(row.delivered_at),
                }
            )
    return lines


def _shared_builds(session: Session, slugs: list[str]) -> dict[str, tuple[str, dict]]:
    """Each shared row's newest build: the name it had, and its picks with their reasons, by title."""
    newest = (
        select(RunSharedRow.collection_slug, func.max(RunSharedRow.run_id))
        .join(Run, Run.id == RunSharedRow.run_id)
        .where(*report_service.shared_delivery_filters_for(slugs))
        .group_by(RunSharedRow.collection_slug)
    )
    query = select(RunSharedRow).where(tuple_(RunSharedRow.collection_slug, RunSharedRow.run_id).in_(newest))
    return {
        shared.collection_slug: (
            shared.row_title,
            {(pick.get("tmdb_id"), pick.get("media_type")): pick for pick in shared.picks},
        )
        for shared in session.scalars(query)
    }


def server_status(state) -> dict:
    """What is failing or needs the owner, and how big the server is. May ask Plex, so run it off the event loop."""
    since = datetime.now(UTC) - timedelta(days=PROBLEM_DAYS)
    with state.sessions() as session:
        shown = _masking(known_identifiers(session, state.secrets))
        alerts = build_notifications(session, SettingsStore(session), __version__, secrets=state.secrets)
        recent = [*service_error_filters(session), Event.ts >= since]
        errors = select(Event).where(*recent).order_by(Event.id.desc()).limit(ERRORS_SHOWN)
        status = {
            "alerts": [
                {"severity": alert["severity"], "title": shown(alert["title"]), "body": shown(alert["body"])}
                for alert in alerts
            ],
            "errors": {
                "total": session.scalar(select(func.count(Event.id)).where(*recent)),
                "newest": [
                    {"when": iso_utc(event.ts), "about": event.scope, "error": shown(_why(event.message))}
                    for event in session.scalars(errors)
                ],
            },
            "failed_jobs": _failed_jobs(session, since, shown),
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


def _masking(known: dict[str, str]) -> Callable[[object], str]:
    """Masks a failure for the AI provider the way the support report does, and account ids too."""

    def shown(words: object) -> str:
        # Cut first: an error can hold a whole page, and the masking reads every character.
        return hide_account_ids(redact_all(redact(str(words or "")[:4000]), known))[:MAX_ERROR_CHARS]

    return shown


def _why(message: dict | None) -> str:
    """An audit entry's own words for what went wrong. Its other fields say who it was about, so they stay here."""
    return str(next((message[key] for key in ("error", "detail", "reason") if (message or {}).get(key)), ""))


def _failed_jobs(session: Session, since: datetime, shown: Callable[[object], str]) -> list[dict]:
    """Background jobs that gave up, one line per kind, and whether that kind has worked since."""
    failed = session.execute(
        select(Job.kind, func.count(), func.max(Job.id), func.max(Job.finished_at))
        .where(Job.status == "failed", Job.created_at >= since)
        .group_by(Job.kind)
    ).all()
    lines = []
    for kind, times, last_id, at in failed:
        worked = select(Job.id).where(Job.kind == kind, Job.status == "done", Job.id > last_id).limit(1)
        lines.append(
            {
                "job": kind,
                "times": times,
                "last_failed": iso_utc(at),
                "worked_since": session.scalar(worked) is not None,
                "error": shown(session.get_one(Job, last_id).error),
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
    words = " ".join(words.split())[: find.WORDS_MAX].strip()
    if not words and not filters.active and sort == "best":
        raise ToolError("Give some words, a filter or a sort order.")
    found = find.search(state, words, kind, filters, sort)
    titles = [*found["named"], *found["close"], *found["found"]][:LINES]
    # A search by words ranks titles and stops; only filters alone have a count of everything that fits.
    counts = (
        {"note": "These are only the closest matches and nobody counted the rest, so give the owner no number."}
        if found["how"] != "filters"
        else {"titles_that_fit": found["total"], "shown": len(titles)}
    )
    understood = found.get("understood")
    # Said, because "no zombies" leaves titles out and the owner should hear that it did.
    read = {} if understood is None else {"read_as": [f"{p['kind']}: {p['name']}" for p in understood["parts"]]}
    # Apart from `titles`, and not counted against its lines: these were not matched by the words.
    like = found.get("alike_to")
    likeness = {} if like is None else {"titles_like": {**like, "titles": [_line(title) for title in found["alike"]]}}
    return {
        **counts,
        **read,
        "titles": [_line(title) for title in titles],
        **likeness,
        "titles_with_an_imdb_rating": options.rated,
    }


def _line(title: dict) -> dict:
    """One title of a library search, as the AI reads it."""
    return {
        "title": title["title"],
        "year": title["year"],
        "kind": _kind(title["media"]),
        "imdb": title["imdb"],
        "genres": title["genres"],
        "age_rating": title["content_rating"],
        "minutes": title["minutes"],
    }


def _one_of(what: str, wanted: str | None, held: list[str]) -> str | None:
    if not wanted or not wanted.strip():
        return None
    match = next((value for value in held if value.casefold() == wanted.strip().casefold()), None)
    if match is None:
        raise ToolError(f"No title here has the {what} {wanted!r}. Use one of: {', '.join(held)}.")
    return match
