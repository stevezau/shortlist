"""What a refresh after a watch counts as watched."""

from datetime import UTC, datetime, timedelta

from shortlist.engine.models import MediaType, WatchedItem
from shortlist.engine.refresh import with_finished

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
