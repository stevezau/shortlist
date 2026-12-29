"""Filters more than one query uses to say which people or runs it means."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.server.db.models import Run, User

#: Still on the server, as far as our records say: plex.tv stopped listing a `departed_at` person, and the
#: owner filed a `removed_at` one away.
ON_SERVER = (User.departed_at.is_(None), User.removed_at.is_(None))

#: The people a run builds rows for. Departed and removed people are excluded even when switched on (bulk
#: enable could switch them on): no token can be read for them, so a run would build them a cold-start row.
BUILT_FOR = (User.enabled.is_(True), *ON_SERVER)


def gets_rows(user: User) -> bool:
    """Whether a run builds rows for someone `BUILT_FOR` matches: not paused, and no parental profile.

    An account with a profile gets none because Plex usually hides collections from it. Both flags, as
    `privacy.py` skips it: plex.tv sets ``restricted`` alone for every Plex Home account.
    """
    return not (user.prefs or {}).get("paused") and not (user.restricted and user.restriction_profile)


def people_with_rows(session: Session) -> list[User]:
    """Everyone a run builds rows for."""
    return [user for user in session.scalars(select(User).where(*BUILT_FOR)) if gets_rows(user)]


#: A run of whole rows. A "watch" run refreshes the few rows a finished title touches and says nothing about the
#: rest, so it is left out wherever runs are counted, compared or shown as the last one.
FULL_RUN = Run.trigger != "watch"
