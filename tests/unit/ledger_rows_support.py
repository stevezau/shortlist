"""The person, row policy and library section fakes shared by the two ledger rows' tests."""

from __future__ import annotations

from unittest.mock import MagicMock

from shortlist.engine.models import UserProfile, UserType


def ledger_person(n: int, **kw) -> UserProfile:
    fields = {
        "username": f"person{n}",
        "plex_account_id": 100000 + n,
        "user_type": UserType.SHARED,
        "slug": f"person{n}",
    }
    return UserProfile(**(fields | kw))


def ledger_policy(section_index, *, watched_movies=(), watched_shows=None, visible=None, trailers=frozenset()):
    """A `RowPolicy` for ``ledger_person(1)``, as far as `engine/ledger_rows.py` reads one."""
    policy = MagicMock()
    policy.user = ledger_person(1)
    policy.ctx.section_index = section_index
    policy.ctx.plex.placeholder_keys.return_value = trailers
    policy.ctx.plex.fetch_items.side_effect = lambda keys: (
        [MagicMock(ratingKey=k, title=f"t{k}", year=2020) for k in keys],
        [],
    )
    policy.watched_movies = set(watched_movies)
    policy.watched_shows = watched_shows or {}
    policy.visible.side_effect = lambda keys: visible
    policy.report.trace = {}
    return policy


def library_section(key="1", kind="movie"):
    section = MagicMock()
    section.key = key
    section.type = kind
    section.title = "Movies" if kind == "movie" else "TV Shows"
    return section
