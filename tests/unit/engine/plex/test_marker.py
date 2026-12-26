"""The title marker: what `row_marker` writes must be what the ownership checks read back."""

from __future__ import annotations

import pytest

from shortlist.engine.plex.marker import has_marker, log_title, marker_account, row_marker, strip_marker


@pytest.mark.parametrize("account", [0, 1, 218833, 2**63 + 5])
def test_an_account_id_survives_the_round_trip(account: int):
    title = "Picked for You" + row_marker(account)

    assert has_marker(title)
    assert marker_account(title) == account
    assert strip_marker(title) == "Picked for You"
    assert log_title(title) == f"Picked for You [acct {account}]"


@pytest.mark.parametrize("title", ["Picked for You", "Kometa" + "\u200b" * 63, ""])
def test_a_title_without_a_whole_marker_is_left_alone(title: str):
    assert not has_marker(title)
    assert marker_account(title) is None
    assert strip_marker(title) == title
    assert log_title(title) == title
