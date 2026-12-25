"""shortlist/server/text.py: how names read in a sentence."""

from __future__ import annotations

import pytest

from shortlist.server.text import join_names


@pytest.mark.parametrize(
    ("names", "expected"),
    [
        (["avery"], "avery"),
        (["avery", "blair"], "avery and blair"),
        (["avery", "blair", "casey"], "avery, blair and casey"),
    ],
)
def test_names_read_as_a_sentence_list(names, expected):
    assert join_names(names) == expected
