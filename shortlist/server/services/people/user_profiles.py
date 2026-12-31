"""The engine's view of a stored person."""

from __future__ import annotations

from shortlist.engine.models import UserProfile, UserType
from shortlist.server.db.models import User
from shortlist.server.services.people import names

#: The two names a row can be built with. Only `row_user_profile` sets them, so no caller can set just one.
_NAME_FIELDS = frozenset({"nickname", "shown_name"})


def user_profile(user: User, **overrides) -> UserProfile:
    """Who this person is to Plex, plus any of `UserProfile`'s other fields the caller needs.

    Identity alone is enough to read their history or obtain their server token. Building or naming rows
    needs more (`row_user_profile`).

    Raises:
        TypeError: When a name field is passed; use `row_user_profile`.
    """
    if _NAME_FIELDS & overrides.keys():
        raise TypeError("names are set by row_user_profile")
    return _profile(user, **overrides)


def row_user_profile(user: User, row_choice: str, **fields) -> UserProfile:
    """A profile that builds or names rows: the owner's name for them, and the one their rows show.

    Args:
        user: The stored person.
        row_choice: The saved ``row.user_name`` (`names.row_choice`).
        fields: Any of `UserProfile`'s other fields the caller needs.
    """
    return _profile(
        user, nickname=user.nickname or user.friendly_name, shown_name=names.name_for(user, row_choice), **fields
    )


def _profile(user: User, **fields) -> UserProfile:
    return UserProfile(
        username=user.username,
        plex_account_id=user.plex_account_id,
        user_type=UserType(user.user_type),
        slug=user.slug,
        **fields,
    )
