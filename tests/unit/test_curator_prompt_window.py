"""The pick and RAG web prompts, without a taste profile, carry the twenty newest titles watched."""

from datetime import UTC, datetime, timedelta

import pytest

from shortlist.engine.clients.search import TitleCandidate
from shortlist.engine.curator.base import build_web_pick_prompt, build_web_rag_prompt
from shortlist.engine.models import MediaType, WatchedItem
from tests.conftest import make_profile


def _history(count: int) -> list[WatchedItem]:
    """ "Watched 01" is the newest."""
    newest = datetime(2026, 1, 31, tzinfo=UTC)
    return [
        WatchedItem(title=f"Watched {n:02d}", media_type=MediaType.MOVIE, watched_at=newest - timedelta(days=n))
        for n in range(1, count + 1)
    ]


@pytest.mark.parametrize(
    "build,found",
    [(build_web_pick_prompt, [TitleCandidate(title="Silo", year=2023, media="show")]), (build_web_rag_prompt, [])],
)
def test_the_prompt_stops_at_the_twentieth_newest(build, found):
    _, user = build(make_profile(history=_history(21)), found, 10, year=2026)
    assert "Watched 20" in user
    assert "Watched 21" not in user
