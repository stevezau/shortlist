"""What gathering records about genres: the ones a pick's reason may name, and the ones a person avoids."""

import math

import pytest

from shortlist.engine import candidates as candidates_mod
from shortlist.engine.candidates import stamp_genre_penalties
from shortlist.engine.models import Candidate, MediaType, Seed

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


def _penalties(mock_tmdb, seeds: list[Seed], library: dict[str, int], *genres: str) -> float:
    candidate = Candidate(tmdb_id=900, title="Candidate", media_type=MediaType.MOVIE, genres=list(genres))
    stamp_genre_penalties(mock_tmdb, [candidate], seeds, library)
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
