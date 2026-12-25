"""The slow-smart-collection check: one rule shape, read from a real PMS's collection listing.

Rule strings come from `tests/fixtures/pms_smart_collection_rules.json` (recorded from a real PMS).
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from loguru import logger

from shortlist.engine.clients.plex_pms import (
    MIN_EPISODES_FOR_SLOW_RULE,
    PlexClient,
    SlowSmartCollection,
    is_unnarrowed_episode_unwatched,
)

FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "pms_smart_collection_rules.json").read_text())
SLOW = FIXTURE["episode_unwatched_only_before_fix"]
BASE = "server://X/com.plexapp.plugins.library/library/sections/2/all?"


class TestRuleParser:
    def test_the_recorded_slow_rule_is_flagged(self):
        assert is_unnarrowed_episode_unwatched(SLOW["content"]) is True

    def test_no_rule_on_the_recorded_server_today_is_flagged(self):
        # Includes "Unfinished Series" and "Limited Series": episode.unwatched=1 plus another condition.
        contents = [c["content"] for s in FIXTURE["sections"] for c in s["collections"] if c.get("content")]
        assert contents
        assert not any(is_unnarrowed_episode_unwatched(c) for c in contents)

    @pytest.mark.parametrize("tail", ["", "&sort=random&limit=10"])
    def test_sort_and_limit_are_not_conditions(self, tail: str):
        assert is_unnarrowed_episode_unwatched(BASE + "type=2&episode.unwatched=1" + tail) is True

    def test_another_condition_alongside_is_not_flagged(self):
        assert is_unnarrowed_episode_unwatched(BASE + "type=2&episode.unwatched=1&and=1&show.year%3E%3E=2020") is False

    def test_a_movie_library_rule_is_not_flagged(self):
        assert is_unnarrowed_episode_unwatched(BASE + "type=1&episode.unwatched=1") is False

    @pytest.mark.parametrize("content", ["", "server://X/no-query"])
    def test_empty_or_odd_content_is_not_flagged(self, content: str):
        assert is_unnarrowed_episode_unwatched(content) is False


class FakeSection:
    def __init__(self, key: str, title: str, episodes: int | Exception):
        self.key = key
        self.title = title
        self.type = "show"
        self._episodes = episodes

    def totalViewSize(self, libtype: str, includeCollections: bool) -> int:
        assert libtype == "episode"
        assert includeCollections is False
        if isinstance(self._episodes, Exception):
            raise self._episodes
        return self._episodes


def _collection(rating_key: str, title: str, content: str, smart: bool = True):
    return SimpleNamespace(ratingKey=rating_key, title=title, smart=smart, content=content)


def _client(by_section: dict[FakeSection, list]) -> PlexClient:
    client = PlexClient.__new__(PlexClient)  # bypass __init__ (no real PlexServer)
    client.sections = lambda types=("movie", "show"): list(by_section)
    client._section_collections = lambda section: by_section[section]
    return client


def _unfinished():
    row = next(c for s in FIXTURE["sections"] for c in s["collections"] if c["title"] == "Unfinished Series")
    return _collection(row["ratingKey"], row["title"], row["content"])


class TestSlowSmartCollections:
    def test_a_big_show_library_with_the_slow_rule_is_flagged(self):
        tv = FakeSection("2", "TV Shows", 121278)
        client = _client(
            {
                tv: [
                    _collection(SLOW["ratingKey"], SLOW["title"], SLOW["content"]),
                    _unfinished(),
                    _collection("9", "Plain", SLOW["content"], smart=False),
                ]
            }
        )

        assert client.slow_smart_collections() == [
            SlowSmartCollection(
                section_key="2", section_title="TV Shows", rating_key=SLOW["ratingKey"], title=SLOW["title"]
            )
        ]

    def test_a_library_at_the_threshold_is_not_checked(self):
        tv = FakeSection("2", "TV Shows", MIN_EPISODES_FOR_SLOW_RULE)
        client = _client({tv: [_collection(SLOW["ratingKey"], SLOW["title"], SLOW["content"])]})

        assert client.slow_smart_collections() == []

    def test_a_smart_collection_with_no_content_is_skipped(self):
        tv = FakeSection("2", "TV Shows", 50_000)
        client = _client({tv: [_collection("1", "Odd", "")]})

        assert client.slow_smart_collections() == []

    def test_the_skipped_library_warning_masks_the_token_in_the_error(self):
        error = RuntimeError("GET http://pms/library/sections/1/all?X-Plex-Token=abc123SECRET failed")
        client = _client({FakeSection("1", "Broken", error): []})
        lines: list[str] = []
        handler = logger.add(lines.append, level="WARNING", format="{message}")
        try:
            client.slow_smart_collections()
        finally:
            logger.remove(handler)

        assert lines and "X-Plex-Token=REDACTED" in lines[0]
        assert "abc123SECRET" not in "".join(lines)

    def test_an_unreadable_section_is_skipped(self):
        broken = FakeSection("1", "Broken", RuntimeError("boom"))
        tv = FakeSection("2", "TV Shows", 121278)
        client = _client({broken: [], tv: [_collection(SLOW["ratingKey"], SLOW["title"], SLOW["content"])]})

        found = client.slow_smart_collections()

        assert [c.section_key for c in found] == ["2"]
