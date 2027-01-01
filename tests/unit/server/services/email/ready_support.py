"""Films and shows a library holds and rows delivered to a person, for the tests of titles that are ready to watch."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MediaType, UserRunReport
from shortlist.server.db.models import Run, User, WatchedTitle
from shortlist.server.services.runs.persistence import _persist_shared_row_report, _persist_user_report


def film(n: int, **changed) -> TitleRow:
    fields = {"slug": f"held-{n}", "genres": "Crime\nDrama", "year": 1999, "summary": "s", **changed}
    return TitleRow("1", 1000 + n, n, MediaType.MOVIE, f"Held {n}", **fields)


def show(n: int) -> TitleRow:
    return TitleRow("2", 2000 + n, n, MediaType.SHOW, f"Series {n}", slug=f"series-{n}", genres="Drama", year=2020)


def deliver(
    box,
    account: int,
    titles,
    *,
    row: str = "picked",
    sources=(),
    shared: bool = False,
    reason: str = "Because of {}.",
    shows=(),
    library: str = "1",
    copy: int = 0,
) -> None:
    """Record a row as delivered, the way a run does. Titles in ``shows`` are shows, held under key 2000 + id.
    ``copy`` is added to the keys, for a second copy of a title."""
    with box.sessions() as session:
        user = session.query(User).filter_by(plex_account_id=account).one()
        run = Run(trigger="manual", status="ok", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        report = UserRunReport(username=user.username, slug=f"shared_{row}" if shared else user.slug, status="ok")
        report.breakdown = [
            {
                "row_slug": row,
                "library_key": library,
                "library_title": "Films" if library == "1" else f"Library {library}",
                "rating_key": 9000 + account + len(row),
                "audience": None,
                "picks": [
                    {
                        "tmdb_id": n,
                        "rating_key": (2000 if n in shows else 1000) + n + copy,
                        "media_type": "show" if n in shows else "movie",
                        "rank": rank,
                        "title": f"Held {n}",
                        "reason": reason.format(n),
                        "sources": list(sources),
                    }
                    for rank, n in enumerate(titles, 1)
                ],
            }
        ]
        if shared:
            _persist_shared_row_report(session, run.id, report, False)
        else:
            _persist_user_report(session, run.id, user, report, False)
        session.commit()


def person_id(box, account: int) -> int:
    with box.sessions() as session:
        return session.query(User).filter_by(plex_account_id=account).one().id


def watch(
    box,
    account: int,
    library: str,
    how_many: int,
    *,
    days_ago: int = 0,
    copied_from_days_ago: int | None = None,
) -> None:
    """Record films no pick uses as watched in a library. ``copied_from_days_ago`` is the real date of a copy."""
    now = datetime.now(UTC)
    copied = None if copied_from_days_ago is None else now - timedelta(days=copied_from_days_ago)
    with box.sessions() as session:
        user_id = session.query(User).filter_by(plex_account_id=account).one().id
        start = 500 + session.query(WatchedTitle).count()
        for n in range(start, start + how_many):
            session.add(
                WatchedTitle(
                    user_id=user_id,
                    section_key=library,
                    rating_key=n,
                    tmdb_id=n,
                    media_type="movie",
                    viewed_at=now - timedelta(days=days_ago),
                    source_viewed_at=copied,
                )
            )
        session.commit()
