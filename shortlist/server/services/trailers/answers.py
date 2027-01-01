"""When the AI's answers for a Titles to ask for row stop being good: the row asks for something else, or there are
new titles to pick from."""

from __future__ import annotations

from sqlalchemy.orm import Session

from shortlist.server.db.models import Collection, TrailerChoice
from shortlist.server.services.requests.pool import forget_finds
from shortlist.server.services.trailers import state as trailer_state


def asks_for(row: Collection) -> tuple[str, str]:
    """What a row asks an AI for: its words, and where its titles come from. An answer is good only while both stay."""
    return row.agent_prompt.strip(), row.titles_from


def ask_again(session: Session, row: Collection, *, before: tuple[str, str]) -> None:
    """Drop the AI's answers that no longer suit the row, so the next pass asks again. The caller owns the transaction.

    Args:
        session: An open session.
        row: The Titles to ask for row, with its new settings.
        before: `asks_for` the row as it was.
    """
    if asks_for(row) == before:
        return
    session.query(TrailerChoice).filter_by(collection_id=row.id).delete(synchronize_session=False)
    if asks_for(row)[0] != before[0]:  # titles found by the old words don't fit the new ones
        forget_search(session, row)


def forget_choice(session: Session, row_id: int, user_id: int) -> None:
    """Drop what the AI picked for one person in one row, so it picks again. The caller owns the transaction."""
    session.query(TrailerChoice).filter_by(collection_id=row_id, user_id=user_id).delete(synchronize_session=False)


def forget_search(session: Session, row: Collection) -> None:
    """Drop the titles an AI found for the row, and when it looked for whom. The caller owns the transaction."""
    forget_finds(session, row)
    known = trailer_state.searched(session)
    if str(row.id) in known:
        trailer_state.update_in_transaction(session, searched={k: v for k, v in known.items() if k != str(row.id)})
