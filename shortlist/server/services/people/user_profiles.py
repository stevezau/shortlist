"""The engine's view of a stored person."""

from __future__ import annotations

from shortlist.engine.models import UserProfile, UserType
from shortlist.server.db.models import User


def user_profile(user: User, **overrides) -> UserProfile:
    """Who this person is to Plex, plus any of `UserProfile`'s other fields the caller needs.

    Identity alone is enough to read their history or obtain their server token. Building or naming rows
    needs more (`ContextBuilder._profile`).
    """
    return UserProfile(
        username=user.username,
        plex_account_id=user.plex_account_id,
        user_type=UserType(user.user_type),
        slug=user.slug,
        **overrides,
    )
