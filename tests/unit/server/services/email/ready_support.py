"""Films a library holds and rows delivered to a person, for the tests of titles that are ready to watch."""

from __future__ import annotations

from datetime import UTC, datetime

from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MediaType, UserRunReport
from shortlist.server.db.models import Run, User
from shortlist.server.services.runs.persistence import _persist_shared_row_report, _persist_user_report


def film(n: int, **changed) -> TitleRow:
    fields = {"slug": f"held-{n}", "genres": "Crime\nDrama", "year": 1999, "summary": "s", **changed}
    return TitleRow("1", 1000 + n, n, MediaType.MOVIE, f"Held {n}", **fields)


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
) -> None:
    """Record a row as delivered, the way a run does. Titles in ``shows`` are shows, held under key 2000 + id."""
    with box.sessions() as session:
        user = session.query(User).filter_by(plex_account_id=account).one()
        run = Run(trigger="manual", status="ok", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        report = UserRunReport(username=user.username, slug=f"shared_{row}" if shared else user.slug, status="ok")
        report.breakdown = [
            {
                "row_slug": row,
                "library_key": "1",
                "library_title": "Films",
                "rating_key": 9000 + account + len(row),
                "audience": None,
                "picks": [
                    {
                        "tmdb_id": n,
                        "rating_key": (2000 if n in shows else 1000) + n,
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
