"""A stand-in AI for the `trailers.choose` job, and what its tests read and change."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from shortlist.server.db.models import Job, MissingPick, RequestCandidate, TrailerPick
from shortlist.server.services.rows.editing import apply_row_patch
from shortlist.server.services.rows.models import CollectionIn
from tests.integration.trailers.prepare_support import trailer_rows

#: Best score first. `FakeAI` likes them the other way round.
BY_SCORE = [11, 12, 13, 14, 15, 16]
THIS_YEAR = datetime.now(UTC).year


class FakeAI:
    """Picks the titles it is shown last to first."""

    can_complete = True

    def __init__(self) -> None:
        self.asked: list[dict] = []
        self.told: list[str] = []
        self.while_answering = lambda: None
        self.fails = False
        self.within_s = 0.0

    def complete(self, system, user, *, max_tokens=None):
        self.asked.append(json.loads(user))
        self.told.append(system)
        self.while_answering()
        if self.fails:
            raise RuntimeError("no answer")
        ids = [title["id"] for title in self.asked[-1]["titles"]][::-1][: self.asked[-1]["pick"]]
        return json.dumps([{"id": found, "reason": "A quiet one."} for found in ids])


def want(session, user_id: int, tmdb_id: int, *, score: float) -> None:
    session.add(
        MissingPick(
            user_id=user_id,
            tmdb_id=tmdb_id,
            media="movie",
            title=f"Title {tmdb_id}",
            year=THIS_YEAR,
            votes=900,
            score=score,
        )
    )


def queued(app) -> list[tuple[str, dict]]:
    with app.state.sessions() as session:
        return [(job.kind, job.payload) for job in session.query(Job)]


def held_by(app, user_id: int) -> list[int]:
    with app.state.sessions() as session:
        picks = session.query(TrailerPick.tmdb_id).filter_by(user_id=user_id).order_by(TrailerPick.id)
        return [tmdb_id for (tmdb_id,) in picks]


def declined(app, *tmdb_ids: int) -> None:
    with app.state.sessions() as session:
        for tmdb_id in tmdb_ids:
            session.add(RequestCandidate(tmdb_id=tmdb_id, media_type="movie", title="A film", status="rejected"))
        session.commit()


def look_for(app, words: str) -> None:
    """Save the row with ``words`` for the AI, as its editor does."""
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        body = CollectionIn(name=row.name, trailer_row=True, agent_prompt=words)
        apply_row_patch(session, None, row, body, {"agent_prompt"}, is_default=False, default_rename_to="")
        session.commit()
