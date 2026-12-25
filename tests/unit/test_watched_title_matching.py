"""Watched titles: kept out of the AI's offered list, matched whatever year suffix or quote style they carry."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from shortlist.engine.candidates import GatherStats, _drop_watched_proposals, _watched_titles, gather_candidates
from shortlist.engine.clients.search import TitleCandidate
from shortlist.engine.curator.base import _title_lines, taste_summary
from shortlist.engine.models import MediaType, Seed, WatchedItem
from shortlist.engine.title_match import TitleSet, normalise_title, title_words
from tests.unit.candidates_support import DictCache, FakeExtractingSearch, TextCurator, make_result, seed


def _watch(title: str, year: int | None = None, tmdb_id: int | None = None) -> WatchedItem:
    return WatchedItem(
        title=title, media_type=MediaType.SHOW, watched_at=datetime(2026, 1, 1, tzinfo=UTC), year=year, tmdb_id=tmdb_id
    )


def _movie(title: str, year: int) -> WatchedItem:
    return WatchedItem(title=title, media_type=MediaType.MOVIE, watched_at=datetime(2026, 1, 1, tzinfo=UTC), year=year)


class TestOneKeyForATitle:
    def test_a_trailing_year_and_curly_quotes_are_ignored(self):
        assert normalise_title("Bluey (2018)") == normalise_title("Bluey")
        assert normalise_title("Grey\u2019s Anatomy") == normalise_title("Grey's Anatomy")

    def test_a_year_inside_the_title_is_kept(self):
        assert normalise_title("Blade Runner 2049") == "blade runner 2049"
        assert normalise_title("(500) Days of Summer") == "(500) days of summer"

    def test_a_watched_title_with_its_year_matches_with_or_without_the_year(self):
        watched = TitleSet([("Bluey (2018)", None)])
        assert watched.matches("Bluey")
        assert watched.matches("Bluey (2018)")
        assert watched.matches("Bluey", 2018)


class TestWatchedProposalsAreDropped:
    def test_a_watched_title_that_carries_its_year_still_matches_a_bare_proposal(self):
        profile = SimpleNamespace(history=[_watch("Bluey (2018)", 2018), _watch("Grey\u2019s Anatomy")])
        recs = [{"title": "Bluey"}, {"title": "Grey's Anatomy"}, {"title": "Silo"}]

        kept = _drop_watched_proposals(recs, _watched_titles([], profile), {})

        assert [r["title"] for r in kept] == ["Silo"]

    def test_the_watched_set_holds_seeds_and_history(self):
        profile = SimpleNamespace(history=[_watch("Bluey (2018)")])
        watched = _watched_titles([Seed(tmdb_id=1, title="Dune", media_type=MediaType.MOVIE, weight=1.0)], profile)
        assert watched.matches("Bluey") and watched.matches("Dune") and not watched.matches("Silo")

    def test_a_watched_remake_with_the_same_name_does_not_hide_the_other_one(self):
        profile = SimpleNamespace(history=[_watch("Doctor Who (2005)", 2005)])
        recs = [{"title": "Doctor Who", "year": 2023, "media": "show"}, {"title": "Doctor Who", "year": 2005}]

        kept = _drop_watched_proposals(recs, _watched_titles([], profile), {})

        assert [r["year"] for r in kept] == [2023]

    def test_a_proposal_naming_the_watched_year_in_its_title_is_dropped_and_another_year_kept(self):
        profile = SimpleNamespace(history=[_watch("Doctor Who (2005)", 2005)])
        recs = [{"title": "Doctor Who (2005)"}, {"title": "Doctor Who (2023)"}]

        assert [r["title"] for r in _drop_watched_proposals(recs, _watched_titles([], profile), {})] == [
            "Doctor Who (2023)"
        ]

    def test_a_watched_show_still_drops_the_same_show_with_its_year_or_without_one(self):
        profile = SimpleNamespace(history=[_watch("Bluey (2018)", 2018)])
        recs = [
            {"title": "Bluey", "year": 2018, "media": "show"},
            {"title": "Bluey", "year": 2019, "media": "show"},
            {"title": "Bluey"},
            {"title": "Bluey", "year": 2023, "media": "show"},
        ]

        assert [r.get("year") for r in _drop_watched_proposals(recs, _watched_titles([], profile), {})] == [2023]

    def test_a_year_one_apart_matches_and_a_remake_decades_on_stays_apart(self):
        watched = TitleSet([("Dune", 1984)])
        assert watched.matches("Dune", 1984)
        assert watched.matches("Dune", 1985)
        assert not watched.matches("Dune", 2021)
        assert not watched.matches("Dune", 1986)

    def test_a_film_dated_a_year_off_by_another_source_is_still_watched(self):
        profile = SimpleNamespace(history=[_movie("Poor Things", 2023)])
        recs = [{"title": "Poor Things", "year": 2024, "media": "movie"}]

        assert _drop_watched_proposals(recs, _watched_titles([], profile), {}) == []

    def test_a_year_the_history_does_not_know_matches_any_year(self):
        assert TitleSet([("Dune", None)]).matches("Dune", 2021)

    def test_a_seed_takes_its_year_from_the_history_so_a_newer_series_of_the_name_shows_through(self):
        history = [_watch("Doctor Who", 2005, tmdb_id=57243)]
        doctor_who = Seed(tmdb_id=57243, title="Doctor Who", media_type=MediaType.SHOW)
        profile = SimpleNamespace(history=history)
        recs = [{"title": "Doctor Who", "year": 2023, "media": "show"}, {"title": "Doctor Who", "year": 2005}]

        kept = _drop_watched_proposals(recs, _watched_titles([doctor_who], profile), {})

        assert [r["year"] for r in kept] == [2023]

    def test_a_seed_the_history_holds_only_by_name_takes_that_names_year(self):
        profile = SimpleNamespace(history=[_watch("Doctor Who", 2005)])
        doctor_who = Seed(tmdb_id=57243, title="Doctor Who", media_type=MediaType.SHOW)

        watched = _watched_titles([doctor_who], profile)

        assert watched.matches("Doctor Who", 2005) and not watched.matches("Doctor Who", 2023)

    def test_a_seed_with_no_history_entry_matches_any_year(self):
        dune = Seed(tmdb_id=1, title="Dune", media_type=MediaType.MOVIE)
        assert _watched_titles([dune], SimpleNamespace(history=[])).matches("Dune", 2021)


class TestYearIsPrintedOnce:
    def test_the_recent_list_does_not_repeat_a_year_the_title_has(self):
        profile = SimpleNamespace(history=[_watch("Bluey (2018)", 2018), _watch("Silo", 2023)])
        text = taste_summary(profile)
        assert "- Bluey (2018)\n" in text + "\n"
        assert "(2018) (2018)" not in text
        assert "- Silo (2023)" in text

    def test_the_candidate_lines_do_not_repeat_a_year_the_title_has(self):
        lines = _title_lines([TitleCandidate(title="Bluey (2018)", year=2018, media="show")])
        assert lines == "- Bluey (2018) [show]"


class TestTheModelIsNotOfferedWhatWasWatched:
    def test_a_title_from_the_wider_history_is_left_out_of_the_prompt(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: []
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search.side_effect = lambda title, mt, year=None: None
        found = [
            TitleCandidate(title="Bluey", year=2018, media="show"),
            TitleCandidate(title="Silo", year=2023, media="show"),
            TitleCandidate(title="Counterpart", year=2017, media="show"),
        ]
        search = FakeExtractingSearch([make_result("a", "b")], found)
        curator = TextCurator("[]")
        profile = SimpleNamespace(history=[_watch("Bluey (2018)", 2018)])

        gather_candidates(
            mock_tmdb,
            [seed(1, "Dune")],
            sources=["llm_web"],
            curator=curator,
            profile=profile,
            search=search,
            web_search_mode="exa",
            web_search_cache=DictCache(),
        )

        assert "Silo" in curator.last_user and "Counterpart" in curator.last_user
        offered = curator.last_user.split("Titles recommended")[1]
        assert "Bluey" not in offered


class TestSearchedSeedsAreFilteredToo:
    def test_a_searched_favourite_and_the_history_are_both_left_out_of_the_prompt(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: []
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search.side_effect = lambda title, mt, year=None: None
        found = [
            TitleCandidate(title="Bluey", year=2018, media="show"),
            TitleCandidate(title="Severance", year=2022, media="show"),
            TitleCandidate(title="Silo", year=2023, media="show"),
        ]
        search = FakeExtractingSearch([make_result("a", "b")], found)
        curator = TextCurator("[]")
        profile = SimpleNamespace(history=[_watch("Bluey (2018)", 2018)])
        stats = GatherStats()

        gather_candidates(
            mock_tmdb,
            [seed(1, "Dune")],
            sources=["llm_web"],
            curator=curator,
            profile=profile,
            search=search,
            web_search_mode="exa",
            web_search_cache=DictCache(),
            favourite_seeds=[seed(2, "Severance")],
            favourite_count=1,
            stats=stats,
        )

        offered = curator.last_user.split("Titles recommended")[1]
        assert "Silo" in offered
        assert "Severance" not in offered and "Bluey" not in offered
        assert stats.trace["web"]["watched_before_prompt"] == 2


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Amélie", "amelie"),
        ("Mission: Impossible - Dead  Reckoning", "mission impossible dead reckoning"),
        ("ガンダム", "ガンダム"),  # the voicing marks are part of the kana, not accents
        ("\uff26\uff35\uff2c\uff2c\uff0dwidth", "full width"),  # full-width forms
    ],
)
def test_title_words_folds_case_accents_and_punctuation_only(text, expected):
    assert title_words(text) == expected
