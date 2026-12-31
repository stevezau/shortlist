"""Which titles one person can see, when Plex says so and when it cannot."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shortlist.server.db.models import User
from shortlist.server.services.people.library_access import library_keys, visible_items


def _user(kind: str = "shared") -> User:
    return User(id=1, plex_account_id=101, username="alex", slug="alex", user_type=kind)


def _ctx(token: str | None = "hers", error: Exception | None = None):
    def visible_to(as_token, keys):
        if error:
            raise error
        assert as_token == "hers"
        return {key for key in keys if key != 7}

    def sections():
        raise RuntimeError("Plex is down")

    plex = SimpleNamespace(visible_to=visible_to, sections=sections)
    return SimpleNamespace(plex=plex, history_source=SimpleNamespace(server_token_for=lambda _profile: token))


@pytest.mark.parametrize(
    "ctx, user, seen",
    [
        (_ctx(), _user(), {8}),
        (_ctx(), _user("owner"), {7, 8}),
        (_ctx(token=None), _user(), None),
        (_ctx(error=RuntimeError("401")), _user(), None),
    ],
    ids=["hidden by the owner", "the owner sees everything", "no token", "Plex refused"],
)
def test_a_title_hidden_from_someone_is_not_theirs_and_a_failed_read_is_no_answer(ctx, user, seen):
    assert visible_items(ctx, user, [7, 8]) == seen


def test_libraries_that_cannot_be_read_are_no_answer_for_the_owner_either():
    assert library_keys(_ctx(), _user("owner")) is None
