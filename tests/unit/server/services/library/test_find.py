"""The owner's search of the library table."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shortlist.server.services.library import find


@pytest.mark.parametrize(
    ("words", "shape"),
    [("heist", {"how": "words"}), ("", {"how": "filters", "total": 0})],
)
def test_with_no_table_the_answer_keeps_its_shape(words, shape):
    state = SimpleNamespace(run_service=SimpleNamespace(library_table=None, similar_titles=lambda: None))

    found = find.search(state, words, None, find.Filters(), "best")

    assert found == {"named": [], "close": [], "found": [], **shape}
