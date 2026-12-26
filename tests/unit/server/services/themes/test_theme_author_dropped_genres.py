"""A genre the AI names that the row cannot use is logged, not silently lost."""

from __future__ import annotations

from tests.log_support import captured_messages
from tests.unit.server.services.themes.theme_author_support import _answer, _author


def test_a_tv_only_genre_is_logged_as_dropped():
    with captured_messages("INFO") as messages:
        draft, _ = _author(_answer(genres=["Comedy", "Reality"]))

    assert draft.spec.genres == ("Comedy",)
    assert any("not TMDB film genres: Reality" in m for m in messages)
