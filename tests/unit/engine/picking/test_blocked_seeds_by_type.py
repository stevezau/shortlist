"""TMDB numbers movies and shows separately, so blocking one must leave the other with the same number alone."""

from __future__ import annotations

from datetime import UTC, datetime

from shortlist.engine.models import MediaType, WatchedItem
from shortlist.engine.picking.taste import build_taste, history_mix, recent_taste
from shortlist.engine.watching.history import derive_seeds
from shortlist.server.prefs import blocked_keys, blocked_list_keys

MOVIE = WatchedItem("The Film", MediaType.MOVIE, datetime(2026, 3, 1, tzinfo=UTC), tmdb_id=5)
SHOW = WatchedItem("The Series", MediaType.SHOW, datetime(2026, 3, 2, tzinfo=UTC), tmdb_id=5)


def _seeded(blocked) -> set[str]:
    return {s.title for s in derive_seeds([MOVIE, SHOW], lambda item: item.tmdb_id, blocked=blocked)}


def test_a_blocked_movie_leaves_the_show_with_its_number():
    blocked = {(5, MediaType.MOVIE)}

    assert _seeded(blocked) == {"The Series"}
    taste = build_taste([MOVIE, SHOW], blocked=blocked, ratings=None)
    assert [i.title for i in taste.recent] == ["The Series"]
    text = recent_taste([MOVIE, SHOW], blocked=blocked, ratings=None).text
    assert "The Series" in text and "The Film" not in text


def test_a_block_with_no_type_covers_both():
    assert _seeded({5}) == set()


def test_a_watch_with_no_tmdb_id_is_judged_by_the_type_of_what_it_resolves_to():
    unresolved = WatchedItem("The Series", MediaType.SHOW, datetime(2026, 3, 2, tzinfo=UTC))

    kept = history_mix(
        [unresolved], blocked={(5, MediaType.MOVIE)}, ratings=None, resolve=lambda _: 5, favourites=1, older=0
    )
    dropped = history_mix(
        [unresolved], blocked={(5, MediaType.SHOW)}, ratings=None, resolve=lambda _: 5, favourites=1, older=0
    )

    assert "The Series" in kept.taste.text
    assert "The Series" not in dropped.taste.text


def test_stored_prefs_keep_the_type_and_read_a_blank_one_as_either():
    prefs = {"blocked_seeds": [1, {"tmdb_id": 2, "media_type": "show"}, {"tmdb_id": 3, "media_type": ""}]}

    assert blocked_keys(prefs) == {1, (2, MediaType.SHOW), 3}


def test_the_shared_block_list_reads_a_bare_id_and_a_typed_entry():
    assert blocked_list_keys([1, {"tmdb_id": 2, "media_type": "show"}]) == {1, (2, MediaType.SHOW)}
    assert blocked_list_keys(None) == set()
