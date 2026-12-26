"""What a refresh after a watch counts as watched."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from shortlist.engine.models import EngineConfig, MediaType, RowSpec, UserProfile, UserType, WatchedItem
from shortlist.engine.refresh import _narrowed, with_finished

NOW = datetime(2026, 1, 2, tzinfo=UTC)


def item(tmdb_id: int, *, when=NOW, media=MediaType.MOVIE, **kw) -> WatchedItem:
    return WatchedItem(title=f"t{tmdb_id}", media_type=media, watched_at=when, tmdb_id=tmdb_id, **kw)


def test_a_finish_the_history_lacks_becomes_the_newest_watch():
    merged = with_finished([item(1, when=NOW - timedelta(days=1))], [item(2)])

    assert [i.tmdb_id for i in merged] == [2, 1]


def test_a_show_keeps_the_higher_episode_count():
    old = item(3, when=NOW - timedelta(days=1), media=MediaType.SHOW, viewed_leaf_count=7, leaf_count=10)
    finished = item(3, media=MediaType.SHOW, viewed_leaf_count=2, leaf_count=10)

    [merged] = with_finished([old], [finished])

    assert (merged.viewed_leaf_count, merged.watched_at) == (7, NOW)


def test_a_film_and_a_show_with_one_tmdb_id_stay_apart():
    merged = with_finished([item(4, media=MediaType.SHOW)], [item(4)])

    assert len(merged) == 2


@pytest.mark.parametrize(
    ("fields", "narrowed"),
    [
        ({}, True),
        ({"agent": "person"}, False),
        ({"candidate_sources": ["just_finished"]}, False),
        ({"name_template": "Because you watched {top_seed}"}, False),
        ({"description": "More like {top_seed}"}, False),
        ({"name_template": ""}, False),
    ],
    ids=["plain", "agent", "just-finished", "named", "described", "named-by-the-default"],
)
def test_a_row_one_finish_can_change_in_both_halves_keeps_both(fields, narrowed):
    spec = RowSpec(slug="r", size=5, **{"name_template": "Picked", **fields})
    cfg = EngineConfig(
        row_name_template="Because you watched {top_seed}", refresh_media={("sarah", "r"): frozenset({MediaType.SHOW})}
    )
    user = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)

    built = _narrowed(SimpleNamespace(config=cfg), user, spec)

    assert built.write_media == (frozenset({MediaType.SHOW}) if narrowed else None)
    assert built.media == spec.media
