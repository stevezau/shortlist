"""A genre the AI names that the row cannot use is logged, not silently lost."""

from __future__ import annotations

from loguru import logger

from tests.unit.test_theme_author import _answer, _author


def test_a_tv_only_genre_is_logged_as_dropped():
    messages: list[str] = []
    sink = logger.add(messages.append, format="{message}", level="INFO")
    try:
        draft, _ = _author(_answer(genres=["Comedy", "Reality"]))
    finally:
        logger.remove(sink)

    assert draft.spec.genres == ("Comedy",)
    assert any("not TMDB film genres: Reality" in m for m in messages)
