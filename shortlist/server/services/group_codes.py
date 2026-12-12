"""Persist the group code an account's private rows carry (design: `.claude/docs/plans/group-labels-design.md`).

A code is an integer 0..127 read as 7 bits. It is unique across `users`, so an unfinished claim can never hand two
people the same one, and it stays with the account for as long as the row exists, removed and disabled people
included: their rows persist on the server, and a code that read as free would give a stranger a row's hiding.
"""

from __future__ import annotations

from loguru import logger
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from shortlist.server.db.models import User
from shortlist.server.services.audit import add_audit

CODE_COUNT = 128
SCOPE = "user.group_code"


def _lowest_free(session: Session, taken: frozenset[int]) -> int | None:
    held = {code for (code,) in session.query(User.group_code).filter(User.group_code.isnot(None))}
    return next((code for code in range(CODE_COUNT) if code not in held and code not in taken), None)


def _reclaimable(session: Session, taken: frozenset[int]) -> User | None:
    """A holder that is gone or switched off, whose code no row on the server carries.

    Only reached when all 128 codes are held, so a claim never reuses a code while a free one exists.
    """
    gone_or_off = (
        session.query(User)
        .filter(User.group_code.isnot(None))
        .filter((User.removed_at.isnot(None)) | (User.departed_at.isnot(None)) | (User.enabled.is_(False)))
        .order_by(User.group_code)
    )
    return next((u for u in gone_or_off if u.group_code not in taken), None)


def claim_group_code(sessions: sessionmaker[Session], account_id: int, taken: frozenset[int]) -> int | None:
    """Give an account a group code, or return the one it already has.

    Args:
        sessions: The server's session factory.
        account_id: The plex account id.
        taken: Codes rows on the server carry (read from the PMS), which are never offered.

    Returns:
        The code, or None when the account is unknown, all 128 codes are held and none can be reclaimed, or a
        concurrent claim took the code first.
    """
    with sessions() as session:
        user = session.query(User).filter_by(plex_account_id=account_id).first()
        if user is None:
            return None
        if user.group_code is not None:
            return user.group_code
        reclaimed_from: User | None = None
        code = _lowest_free(session, taken)
        if code is None:
            reclaimed_from = _reclaimable(session, taken)
            if reclaimed_from is None:
                logger.warning("No free group code for {}: all {} are held", user.username, CODE_COUNT)
                return None
            code = reclaimed_from.group_code
            reclaimed_from.group_code = None
            reclaimed_from.group_verified_code = None
            session.flush()
        user.group_code = code
        user.group_verified_code = None
        add_audit(
            session,
            SCOPE,
            "info",
            plex_account_id=account_id,
            username=user.username,
            group_code=code,
            reclaimed_from=reclaimed_from.username if reclaimed_from else None,
        )
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            logger.warning("Group code {} was claimed by another pass; {} gets none this run", code, user.username)
            return None
        return code
