"""What gathering records about genres: the ones a pick's reason may name, and the ones a person avoids."""

import math

import pytest

from shortlist.engine.breaker import TRIP_AFTER
from shortlist.engine.models import Candidate, MediaType, Seed
from shortlist.engine.picking import candidates as candidates_mod
from shortlist.engine.picking.candidates import gather_candidates, mark_shared_genres, stamp_genre_penalties
from shortlist.engine.picking.picker import reason_for

_MOVIE_GENRES = {1: "Comedy", 2: "Romance", 3: "Science Fiction", 4: "Adventure", 5: "Horror", 6: "Drama"}


def _seed(tmdb_id: int, title: str, weight: float = 1.0) -> Seed:
    return Seed(tmdb_id=tmdb_id, title=title, media_type=MediaType.MOVIE, weight=weight)


def _tmdb(mock_tmdb, seed_genres: dict[int, list[int]], suggested: dict[int, list[int]] | None = None):
    """``suggested`` is one title (id 100 upwards) per seed id, with these genres."""
    mock_tmdb.genre_names.return_value = _MOVIE_GENRES
    mock_tmdb.genre_ids_for.side_effect = lambda tmdb_id, media_type: seed_genres[tmdb_id]
    mock_tmdb.suggestions.side_effect = lambda tmdb_id, media_type: [
        ({"id": 100 + tmdb_id, "title": "Suggested", "genre_ids": (suggested or {}).get(tmdb_id, [])}, 1.0)
    ]
    return mock_tmdb


class TestReasonGenres:
    def test_genres_the_watch_does_not_have_are_not_claimed(self, mock_tmdb):
        _tmdb(mock_tmdb, {1: [3, 4]}, {1: [1, 2]})

        (pick,) = gather_candidates(mock_tmdb, [_seed(1, "Dune")])

        assert reason_for(pick) == "Because you watched Dune"

    def test_only_the_shared_genres_are_named(self, mock_tmdb):
        _tmdb(mock_tmdb, {1: [3, 4]}, {1: [1, 4, 3]})

        (pick,) = gather_candidates(mock_tmdb, [_seed(1, "Dune")])

        assert reason_for(pick) == "Because you watched Dune: more adventure and science fiction"

    def test_at_most_two_shared_genres_are_named(self, mock_tmdb):
        _tmdb(mock_tmdb, {1: [3, 4, 6]}, {1: [6, 4, 3]})

        (pick,) = gather_candidates(mock_tmdb, [_seed(1, "Dune")])

        assert reason_for(pick) == "Because you watched Dune: more drama and adventure"

    def test_the_comparison_is_with_the_watch_the_sentence_names(self, mock_tmdb):
        _tmdb(mock_tmdb, {1: [1], 2: [5]})
        mock_tmdb.suggestions.side_effect = lambda tmdb_id, media_type: [
            ({"id": 100, "title": "Suggested", "genre_ids": [1, 5]}, 1.0)
        ]

        (pick,) = gather_candidates(mock_tmdb, [_seed(1, "Old comedy", 0.1), _seed(2, "Last night's horror", 0.9)])

        assert reason_for(pick) == "Because you watched Last night's horror: more horror"

    def test_trakts_genre_slugs_match_the_watchs_genre_names(self, mock_tmdb):
        _tmdb(mock_tmdb, {1: [3]})

        class _Trakt:
            def related(self, tmdb_id, media_type):
                return [{"tmdb_id": 500, "title": "Related", "year": 2020, "genres": ["science-fiction", "horror"]}]

        (pick,) = gather_candidates(mock_tmdb, [_seed(1, "Dune")], sources=["trakt"], trakt=_Trakt())

        assert reason_for(pick) == "Because you watched Dune: more science fiction"

    def test_a_failed_genre_lookup_names_no_genre(self, mock_tmdb):
        _tmdb(mock_tmdb, {}, {1: [1]})

        (pick,) = gather_candidates(mock_tmdb, [_seed(1, "Dune")])

        assert reason_for(pick) == "Because you watched Dune"

    def test_a_watch_whose_genres_fail_is_asked_once_however_many_picks_it_gave(self, mock_tmdb):
        mock_tmdb.genre_ids_for.side_effect = RuntimeError("tmdb is down")
        pool = [
            Candidate(tmdb_id=n, title=f"Pick {n}", media_type=MediaType.MOVIE, seeds=[_seed(1, "Dune")])
            for n in range(100, 150)
        ]

        mark_shared_genres(mock_tmdb, pool, lambda media_type: _MOVIE_GENRES)

        mock_tmdb.genre_ids_for.assert_called_once_with(1, MediaType.MOVIE)

    def test_genre_lookups_stop_after_repeated_failures(self, mock_tmdb):
        mock_tmdb.genre_ids_for.side_effect = RuntimeError("tmdb is down")
        pool = [
            Candidate(tmdb_id=n, title=f"Pick {n}", media_type=MediaType.MOVIE, seeds=[_seed(n, f"Watch {n}")])
            for n in range(1, 21)
        ]

        mark_shared_genres(mock_tmdb, pool, lambda media_type: _MOVIE_GENRES)

        assert mock_tmdb.genre_ids_for.call_count == TRIP_AFTER


def _penalties(mock_tmdb, seeds: list[Seed], library: dict[str, int], *genres: str) -> float:
    candidate = Candidate(tmdb_id=900, title="Candidate", media_type=MediaType.MOVIE, genres=list(genres))
    stamp_genre_penalties(mock_tmdb, [candidate], seeds, {MediaType.MOVIE: library})
    return candidate.genre_penalty


class TestGenreAvoidanceWeighting:
    def test_a_recent_watch_counts_for_more_than_an_old_one(self, mock_tmdb):
        _tmdb(mock_tmdb, {1: [5], 2: [6]})
        library = {"Horror": 50, "Drama": 50}

        old_horror = _penalties(mock_tmdb, [_seed(1, "Horror", 0.01), _seed(2, "Drama", 1.0)], library, "Horror")
        new_horror = _penalties(mock_tmdb, [_seed(1, "Horror", 1.0), _seed(2, "Drama", 0.01)], library, "Horror")

        assert old_horror < 0.0
        assert new_horror == 0.0

    def test_the_evidence_is_the_number_of_watches_not_their_weights_or_genre_tags(self, mock_tmdb):
        """Three old two-genre watches are three watches: trust must be 3 / (3 + K)."""
        _tmdb(mock_tmdb, {1: [1, 6], 2: [1, 6], 3: [1, 6]})
        library = {"Comedy": 40, "Drama": 40, "Horror": 20}

        penalty = _penalties(mock_tmdb, [_seed(n, "Watch", 0.05) for n in (1, 2, 3)], library, "Horror")

        trust = 3 / (3 + candidates_mod.GENRE_SHRINK_K)
        assert penalty == pytest.approx(math.log2(1 - trust))
