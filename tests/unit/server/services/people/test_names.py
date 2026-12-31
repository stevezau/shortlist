"""The one place the order of a person's names is written."""

from __future__ import annotations

import pytest

from shortlist.server.db.models import User
from shortlist.server.services.people import names

FILLED = {
    "all": ("Quinn", "Quinn (Otto's mate)", "quinny", "quinn_88"),
    "no typed": (None, "Quinn (Otto's mate)", "quinny", "quinn_88"),
    "tautulli": (None, "", "quinny", "quinn_88"),
    "bare": (None, "", "", "quinn_88"),
}


def person(filled: str) -> User:
    shown, nickname, friendly, username = FILLED[filled]
    return User(shown_name=shown, nickname=nickname, friendly_name=friendly, username=username)


@pytest.mark.parametrize(
    ("choice", "filled", "expected"),
    [
        ("username", "all", ("Quinn", "shown_name")),
        ("username", "no typed", ("quinn_88", "username")),
        ("username", "bare", ("quinn_88", "username")),
        ("shortlist", "all", ("Quinn", "shown_name")),
        ("shortlist", "no typed", ("Quinn (Otto's mate)", "nickname")),
        ("shortlist", "tautulli", ("quinny", "tautulli")),
        ("shortlist", "bare", ("quinn_88", "username")),
    ],
)
def test_what_they_see(choice, filled, expected):
    assert names.first_name(person(filled), names.order_for(choice)) == expected


@pytest.mark.parametrize("filled", list(FILLED))
def test_the_owners_order_is_the_one_display_name_uses(filled):
    assert names.first_name(person(filled), names.OWNER_ORDER)[0] == person(filled).display_name


def test_called_says_the_name_its_source_and_the_order_in_each_place():
    found = names.called(person("no typed"), "shortlist", "username")

    assert found["screens"] == {
        "name": "Quinn (Otto's mate)",
        "source": "nickname",
        "order": ["nickname", "tautulli", "username"],
    }
    assert found["rows"]["order"] == ["shown_name", "nickname", "tautulli", "username"]
    assert found["emails"] == {"name": "quinn_88", "source": "username", "order": ["shown_name", "username"]}
