"""A person's slug is also their key in the run report and the delivery ledger, where shared rows live too."""

from __future__ import annotations

import pytest
from sqlalchemy.orm import sessionmaker

from shortlist.engine.models import SHARED_SLUG_PREFIX, UserType
from shortlist.server.db.adapters import unique_slug
from shortlist.server.db.models import User


@pytest.mark.parametrize(
    ("username", "slug"),
    [
        ("Shared Movies", "user_shared_movies"),
        ("shared_", "shared"),
        ("Shared", "shared"),
        ("Sharedy", "sharedy"),
        ("Movies Shared", "movies_shared"),
    ],
)
def test_no_person_takes_a_slug_in_the_shared_rows_namespace(sessions: sessionmaker, username: str, slug: str):
    with sessions() as session:
        assert unique_slug(session, username) == slug
        assert not unique_slug(session, username).startswith(f"{SHARED_SLUG_PREFIX}_")


def test_a_second_person_with_a_reserved_name_is_numbered(sessions: sessionmaker):
    with sessions() as session:
        session.add(
            User(
                plex_account_id=1, username="Shared Movies", slug="user_shared_movies", user_type=UserType.SHARED.value
            )
        )
        session.commit()

        assert unique_slug(session, "shared movies") == "user_shared_movies_2"
