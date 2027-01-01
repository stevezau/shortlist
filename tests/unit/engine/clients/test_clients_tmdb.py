"""TMDB and Trakt clients, and how every client names itself on an unusable reply."""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import httpx
import pytest
import respx

from shortlist.engine.breaker import TRIP_AFTER
from shortlist.engine.clients import http_retry
from shortlist.engine.clients.tautulli import TautulliClient
from shortlist.engine.clients.tmdb import TmdbClient, TmdbError
from shortlist.engine.clients.trakt import TraktClient, TraktError
from shortlist.engine.models import MediaType
from shortlist.engine.picking.title_match import release_year
from tests.log_support import captured_logs
from tests.unit.engine.clients.clients_support import FIXTURES
from tests.unit.engine.picking.candidates_support import DictCache


class TestTmdbClient:
    @respx.mock
    def test_suggestions_pools_recommendations_and_similar(self):
        respx.get("https://api.themoviedb.org/3/movie/1/recommendations").mock(
            return_value=httpx.Response(200, json={"results": [{"id": 10}, {"id": 20}]})
        )
        respx.get("https://api.themoviedb.org/3/movie/1/similar").mock(
            return_value=httpx.Response(200, json={"results": [{"id": 20}, {"id": 30}]})
        )
        pooled = TmdbClient("k").suggestions(1, MediaType.MOVIE)
        assert sorted(item["id"] for item, _affinity in pooled) == [10, 20, 30]
        affinities = {item["id"]: affinity for item, affinity in pooled}
        assert affinities[10] > affinities[30], "/recommendations vouches harder than /similar"
        # id 20 is second in /recommendations and FIRST in /similar. With lists this short the
        # /similar claim (0.6, top of its list) actually beats the /recommendations one (0.5,
        # bottom of its list) — and taking the max is the point: a title keeps the best case made
        # for it, whichever endpoint made it.
        assert affinities[20] == 0.6
        assert affinities[10] == 1.0 and affinities[30] == pytest.approx(0.3)

    @respx.mock
    def test_discover_asks_once_per_genre_and_takes_turns(self):
        """A comma between genre ids means "all of them" to TMDB, so each genre is its own query."""
        pages = {"18": [{"id": 1}, {"id": 2}, {"id": 3}], "28": [{"id": 4}, {"id": 1}]}
        route = respx.get("https://api.themoviedb.org/3/discover/movie").mock(
            side_effect=lambda request: httpx.Response(200, json={"results": pages[request.url.params["with_genres"]]})
        )
        results = TmdbClient("k").discover(MediaType.MOVIE, [18, 28])
        assert [r["id"] for r in results] == [1, 4, 2, 3]
        assert [call.request.url.params["with_genres"] for call in route.calls] == ["18", "28"]
        # The sort and vote filters must reach TMDB (they're the whole point of discover).
        params = route.calls.last.request.url.params
        assert params.get("sort_by") == "popularity.desc"
        assert params.get("vote_count.gte") == "200"

    @respx.mock
    def test_discover_returns_no_more_than_one_page_across_genres(self):
        respx.get("https://api.themoviedb.org/3/discover/movie").mock(
            side_effect=lambda request: httpx.Response(
                200,
                json={"results": [{"id": int(request.url.params["with_genres"]) * 100 + n} for n in range(20)]},
            )
        )
        results = TmdbClient("k").discover(MediaType.MOVIE, [1, 2, 3])
        assert len(results) == 20
        assert [r["id"] for r in results[:4]] == [100, 200, 300, 101]

    @respx.mock
    def test_discover_pages_reads_no_further_than_it_is_asked_to_and_stops_at_the_last(self):
        route = respx.get("https://api.themoviedb.org/3/discover/tv").mock(
            side_effect=lambda request: httpx.Response(
                200, json={"total_pages": 7, "results": [{"id": int(request.url.params["page"])}]}
            )
        )
        pages = TmdbClient("k").discover_pages(MediaType.SHOW, {"with_keywords": "378"}, pages=9)
        assert next(pages) == [{"id": 1}]
        assert len(route.calls) == 1
        assert next(pages) == [{"id": 2}]
        assert len(route.calls) == 5, "the next four are read at once"
        assert list(pages) == [[{"id": n}] for n in range(3, 8)]
        assert route.calls.last.request.url.params["with_keywords"] == "378"
        assert len(list(TmdbClient("k").discover_pages(MediaType.SHOW, {"with_keywords": "378"}, pages=2))) == 2

    @respx.mock
    def test_discover_all_sorts_shows_by_first_air_date(self):
        """TV has no release date to sort on; an unknown sort key is silently ignored rather than refused."""
        recorded = json.loads((FIXTURES / "tmdb_discover_paged.json").read_text())
        route = respx.get("https://api.themoviedb.org/3/discover/tv").mock(
            return_value=httpx.Response(200, json=recorded["tv_page_1"])
        )
        TmdbClient("k").discover_all(MediaType.SHOW, {"with_keywords": "3335"})
        assert route.calls.last.request.url.params["sort_by"] == "first_air_date.asc"

    @respx.mock
    def test_discover_all_stops_at_page_500(self):
        """TMDB answers HTTP 400 for a page past 500, so asking for one would fail the whole list."""
        route = respx.get("https://api.themoviedb.org/3/discover/movie").mock(
            return_value=httpx.Response(200, json={"page": 1, "total_pages": 800, "results": []})
        )
        TmdbClient("k").discover_all(MediaType.MOVIE, {"with_genres": "27"})
        requested = [int(call.request.url.params["page"]) for call in route.calls]
        assert max(requested) == 500 and len(requested) == 500

    @respx.mock
    def test_discover_all_is_cached_as_one_entry_and_read_back_without_a_call(self):
        """One entry, not one per page: pages cached at different moments would expire at different moments
        and be re-read against a list that has shifted since — the drift the stable sort exists to avoid."""
        route = respx.get("https://api.themoviedb.org/3/discover/movie").mock(
            return_value=httpx.Response(
                200,
                json={
                    "page": 1,
                    "total_pages": 2,
                    "results": [{"id": 7, "title": "A", "genre_ids": [27], "vote_average": 6.1, "overview": "x" * 500}],
                },
            )
        )
        cache = DictCache()
        first = TmdbClient("k", cache=cache).discover_all(MediaType.MOVIE, {"with_genres": "27"})
        calls = len(route.calls)
        second = TmdbClient("k", cache=cache).discover_all(MediaType.MOVIE, {"with_genres": "27"})

        assert len(route.calls) == calls
        assert len(cache.store) == 1
        assert second == first
        # Only what a candidate is built from is kept: a Christmas list is ~3,700 titles, and overviews
        # alone would make it megabytes.
        assert first == [{"id": 7, "title": "A", "genre_ids": [27], "vote_average": 6.1}]

    @respx.mock
    def test_discover_all_reads_its_pages_under_the_callers_logging_context(self):
        """The pages are read on a pool, whose threads start with an empty context — so a warning from a
        page read lost the run it belonged to and never reached that run's activity log."""
        from loguru import logger

        def serve(request):
            page = int(request.url.params["page"])
            logger.warning("probe page {}", page)
            return httpx.Response(200, json={"page": page, "total_pages": 3, "results": [{"id": page}]})

        respx.get("https://api.themoviedb.org/3/discover/movie").mock(side_effect=serve)
        with captured_logs("WARNING") as records, logger.contextualize(probe_run=7):
            TmdbClient("k").discover_all(MediaType.MOVIE, {"with_genres": "27"})

        tagged = {r["message"]: r["extra"].get("probe_run") for r in records if r["message"].startswith("probe page")}
        assert tagged == {"probe page 1": 7, "probe page 2": 7, "probe page 3": 7}

    @respx.mock
    def test_discover_all_raises_rather_than_returning_part_of_a_list(self):
        """A list missing a page would quietly drop titles from someone's season — and be cached for a week."""

        def serve(request):
            if request.url.params["page"] == "2":
                return httpx.Response(500)
            return httpx.Response(200, json={"page": 1, "total_pages": 2, "results": [{"id": 1}]})

        respx.get("https://api.themoviedb.org/3/discover/movie").mock(side_effect=serve)
        cache = DictCache()
        with pytest.raises(RuntimeError, match="HTTP 500"):
            TmdbClient("k", cache=cache).discover_all(MediaType.MOVIE, {"with_genres": "27"})
        assert cache.store == {}

    @respx.mock
    def test_discover_all_refuses_a_page_that_came_back_empty_handed(self):
        """A 404 on one page reads as {} — which, taken as an empty page, would cache a short list for a week."""

        def serve(request):
            if request.url.params["page"] == "2":
                return httpx.Response(404)
            return httpx.Response(200, json={"page": 1, "total_pages": 2, "results": [{"id": 1}]})

        respx.get("https://api.themoviedb.org/3/discover/movie").mock(side_effect=serve)
        cache = DictCache()
        with pytest.raises(RuntimeError, match="page 2"):
            TmdbClient("k", cache=cache).discover_all(MediaType.MOVIE, {"with_genres": "27"})
        assert cache.store == {}

    @respx.mock
    @pytest.mark.parametrize(
        "params",
        [{}, {"with_keywords": ""}, {"with_genres": " "}, {"with_keywords": "|"}, {"vote_count.gte": 200}],
    )
    def test_discover_all_refuses_a_query_with_no_filter(self, params):
        """With no filter TMDB answers with every title it holds: 500 pages read, and cached for a week."""
        route = respx.get("https://api.themoviedb.org/3/discover/movie").mock(
            return_value=httpx.Response(200, json={"page": 1, "total_pages": 1, "results": []})
        )
        with pytest.raises(ValueError, match="filter"):
            TmdbClient("k").discover_all(MediaType.MOVIE, params)
        assert not route.called

    @respx.mock
    def test_discover_with_no_genres_makes_no_call(self):
        # No genres -> no query at all (respx would raise on any unmocked request).
        assert TmdbClient("k").discover(MediaType.MOVIE, []) == []

    @respx.mock
    def test_search_sends_only_the_query_and_ranks_the_year_locally(self):
        """The year ranks, it no longer filters — and that is the point of the change.

        Sending `year=` (or `first_air_date_year=`) made TMDB exclude everything else, so a proposal
        whose year was one out returned NOTHING and the title was lost entirely. Sources disagree
        about years constantly: a series gets dated by its premiere, a film by its festival run.
        Ranking keeps the near-miss and still puts the right release first.
        """
        route = respx.get("https://api.themoviedb.org/3/search/movie").mock(
            return_value=httpx.Response(200, json={"results": [{"id": 42, "title": "Dune"}, {"id": 43}]})
        )
        found = TmdbClient("k").search("Dune", MediaType.MOVIE, year=2021)
        assert found["id"] == 42
        params = route.calls.last.request.url.params
        assert params.get("query") == "Dune"
        assert params.get("year") is None
        assert params.get("first_air_date_year") is None

    @respx.mock
    def test_search_prefers_an_exact_title_over_a_more_popular_one(self):
        """TMDB's own order is popularity, which is quietly wrong for shared and remade titles —
        exactly the case that puts an unrelated film in someone's row."""
        respx.get("https://api.themoviedb.org/3/search/movie").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"id": 1, "title": "Poor Things: The Making Of", "release_date": "2024-01-01"},
                        {"id": 2, "title": "Poor Things", "release_date": "2023-12-07"},
                    ]
                },
            )
        )
        assert TmdbClient("k").search("Poor Things", MediaType.MOVIE, year=2023)["id"] == 2

    @respx.mock
    def test_search_uses_the_year_to_separate_two_exact_titles(self):
        """A remake and its original share a title exactly, so only the year can tell them apart."""
        respx.get("https://api.themoviedb.org/3/search/movie").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"id": 1, "title": "Dune", "release_date": "1984-12-14"},
                        {"id": 2, "title": "Dune", "release_date": "2021-09-15"},
                    ]
                },
            )
        )
        assert TmdbClient("k").search("Dune", MediaType.MOVIE, year=2021)["id"] == 2
        assert TmdbClient("k").search("Dune", MediaType.MOVIE, year=1984)["id"] == 1

    @respx.mock
    def test_search_prefers_a_namesake_one_year_out_to_a_far_one(self):
        """Plenty of proposed years are off by one; the nearer namesake must still beat the first listed."""
        respx.get("https://api.themoviedb.org/3/search/tv").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"id": 11, "name": "Severance", "first_air_date": "2010-01-01"},
                        {"id": 95396, "name": "Severance", "first_air_date": "2022-02-17"},
                    ]
                },
            )
        )
        assert TmdbClient("k").search("Severance", MediaType.SHOW, year=2023)["id"] == 95396

    @respx.mock
    def test_search_keeps_the_only_result_when_no_year_is_proposed(self):
        respx.get("https://api.themoviedb.org/3/search/tv").mock(
            return_value=httpx.Response(
                200, json={"results": [{"id": 95396, "name": "Severance", "first_air_date": "2022-02-17"}]}
            )
        )
        assert TmdbClient("k").search("Severance", MediaType.SHOW)["id"] == 95396

    @respx.mock
    def test_search_ignores_punctuation_differences_in_the_title(self):
        """A title copied out of an article carries a curly apostrophe; TMDB stores a straight one."""
        respx.get("https://api.themoviedb.org/3/search/tv").mock(
            return_value=httpx.Response(
                200,
                json={
                    "results": [
                        {"id": 1, "name": "Daredevil", "first_air_date": "2015-04-10"},
                        {"id": 2, "name": "Marvel's Daredevil", "first_air_date": "2015-04-10"},
                    ]
                },
            )
        )
        # The curly apostrophe is the point of the test, not a typo — hence the noqa.
        assert TmdbClient("k").search("Marvel’s Daredevil", MediaType.SHOW)["id"] == 2  # noqa: RUF001

    @respx.mock
    def test_search_falls_back_to_tmdb_order_when_nothing_matches_well(self):
        """No title or year signal to go on — keep the old behaviour rather than invent a preference."""
        respx.get("https://api.themoviedb.org/3/search/movie").mock(
            return_value=httpx.Response(200, json={"results": [{"id": 7}, {"id": 8}]})
        )
        assert TmdbClient("k").search("Something Else", MediaType.MOVIE)["id"] == 7

    @respx.mock
    def test_search_returns_none_when_nothing_matches(self):
        respx.get("https://api.themoviedb.org/3/search/tv").mock(return_value=httpx.Response(200, json={"results": []}))
        assert TmdbClient("k").search("Nonexistent Show", MediaType.SHOW) is None

    def test_search_blank_title_makes_no_call(self):
        # An empty proposed title never hits the network (respx.mock not needed — no request).
        assert TmdbClient("k").search("   ", MediaType.MOVIE) is None

    @respx.mock
    def test_tvdb_id_reads_external_ids_for_a_show(self):
        respx.get("https://api.themoviedb.org/3/tv/95396/external_ids").mock(
            return_value=httpx.Response(200, json={"tvdb_id": 371980, "imdb_id": "tt11280740"})
        )
        assert TmdbClient("k").tvdb_id(95396, MediaType.SHOW) == 371980

    @respx.mock
    def test_tvdb_id_is_none_when_tmdb_has_no_mapping(self):
        # TMDB returns the key present but null for titles with no TheTVDB entry.
        respx.get("https://api.themoviedb.org/3/tv/95396/external_ids").mock(
            return_value=httpx.Response(200, json={"tvdb_id": None})
        )
        assert TmdbClient("k").tvdb_id(95396, MediaType.SHOW) is None

    @respx.mock
    def test_poster_path_reads_the_movie_detail_endpoint(self):
        respx.get("https://api.themoviedb.org/3/movie/603").mock(
            return_value=httpx.Response(200, json={"id": 603, "poster_path": "/matrix.jpg"})
        )
        assert TmdbClient("k").poster_path(603, MediaType.MOVIE) == "/matrix.jpg"

    @respx.mock
    def test_poster_path_reads_the_tv_detail_endpoint(self):
        # The movie/tv split is the whole branch in this method — a show must not be asked for at
        # /movie/{id}, which is a DIFFERENT title (ids are unique only within their namespace).
        respx.get("https://api.themoviedb.org/3/tv/95396").mock(
            return_value=httpx.Response(200, json={"id": 95396, "poster_path": "/severance.jpg"})
        )
        assert TmdbClient("k").poster_path(95396, MediaType.SHOW) == "/severance.jpg"

    @respx.mock
    def test_poster_path_is_empty_when_tmdb_has_no_artwork(self):
        # TMDB returns the key present but null for a title with no poster. This MUST become "" and
        # never None: it is written to a NOT NULL column, so a None would fail the whole persist.
        respx.get("https://api.themoviedb.org/3/movie/603").mock(
            return_value=httpx.Response(200, json={"id": 603, "poster_path": None})
        )
        assert TmdbClient("k").poster_path(603, MediaType.MOVIE) == ""

    @respx.mock
    def test_poster_path_is_empty_when_the_title_is_unknown(self):
        respx.get("https://api.themoviedb.org/3/movie/999999").mock(return_value=httpx.Response(404, json={}))
        assert TmdbClient("k").poster_path(999999, MediaType.MOVIE) == ""

    @respx.mock
    def test_cache_prevents_second_fetch(self):
        route = respx.get("https://api.themoviedb.org/3/movie/1/recommendations").mock(
            return_value=httpx.Response(200, json={"results": []})
        )
        respx.get("https://api.themoviedb.org/3/movie/1/similar").mock(
            return_value=httpx.Response(200, json={"results": []})
        )

        client = TmdbClient("k", cache=DictCache())
        client.suggestions(1, MediaType.MOVIE)
        client.suggestions(1, MediaType.MOVIE)
        assert route.call_count == 1

    @respx.mock
    def test_404_returns_empty_not_error(self):
        respx.get("https://api.themoviedb.org/3/movie/1/recommendations").mock(return_value=httpx.Response(404))
        respx.get("https://api.themoviedb.org/3/movie/1/similar").mock(return_value=httpx.Response(404))
        assert TmdbClient("k").suggestions(1, MediaType.MOVIE) == []

    @respx.mock
    def test_a_404_miss_is_cached_like_trakts_related_deliberately_does(self):
        """Without this, a title TMDB 404s on gets re-fetched every run for every user who has it as
        a seed — trakt.py's `related()` already caches its own misses, with a comment saying why."""
        route = respx.get("https://api.themoviedb.org/3/tv/95396/external_ids").mock(return_value=httpx.Response(404))
        client = TmdbClient("k", cache=DictCache())

        first = client.tvdb_id(95396, MediaType.SHOW)
        second = client.tvdb_id(95396, MediaType.SHOW)

        assert first is None and second is None
        assert route.call_count == 1, "the second call must be a cache hit, not a second 404"

    @respx.mock
    def test_api_key_never_appears_in_error_messages(self):
        respx.get("https://api.themoviedb.org/3/movie/1/recommendations").mock(return_value=httpx.Response(500))
        with pytest.raises(RuntimeError) as excinfo:
            TmdbClient("SUPERSECRETKEY").suggestions(1, MediaType.MOVIE)
        assert "SUPERSECRETKEY" not in str(excinfo.value)
        assert "500" in str(excinfo.value)

    @respx.mock
    def test_list_item_is_a_list_shaped_title_with_its_genres_as_ids(self):
        """A season's hand picks and collection films arrive as bare ids; the pool reads list items, so the
        detail payload is cut to a list item's keys, with ``genres`` turned into the list's ``genre_ids``."""
        route = respx.get("https://api.themoviedb.org/3/movie/603").mock(
            return_value=httpx.Response(
                200,
                json={
                    "id": 603,
                    "title": "The Matrix",
                    "release_date": "1999-03-31",
                    "genres": [{"id": 28, "name": "Action"}, {"id": 878, "name": "Science Fiction"}],
                    "vote_average": 8.2,
                    "vote_count": 26000,
                    "poster_path": "/matrix.jpg",
                    "overview": "A hacker learns the truth.",
                    "original_language": "en",
                    "runtime": 136,
                    "credits": {"cast": [{"name": "Keanu Reeves"}]},
                },
            )
        )
        item = TmdbClient("k").list_item(603, MediaType.MOVIE)
        assert item == {
            "id": 603,
            "title": "The Matrix",
            "release_date": "1999-03-31",
            "genre_ids": [28, 878],
            "vote_average": 8.2,
            "vote_count": 26000,
            "poster_path": "/matrix.jpg",
            "overview": "A hacker learns the truth.",
            "original_language": "en",
        }
        # The same cached read `details` makes, so a title the run already looked up costs nothing.
        assert route.calls.last.request.url.params["append_to_response"] == "credits"

    @respx.mock
    def test_list_item_names_a_show_by_its_tv_keys(self):
        respx.get("https://api.themoviedb.org/3/tv/1399").mock(
            return_value=httpx.Response(
                200, json={"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17", "genres": []}
            )
        )
        item = TmdbClient("k").list_item(1399, MediaType.SHOW)
        assert item == {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17", "genre_ids": []}

    @respx.mock
    def test_list_item_is_none_for_a_title_tmdb_no_longer_has(self):
        respx.get("https://api.themoviedb.org/3/movie/999999").mock(return_value=httpx.Response(404))
        assert TmdbClient("k").list_item(999999, MediaType.MOVIE) is None

    @respx.mock
    def test_ping_says_the_key_works(self):
        respx.get("https://api.themoviedb.org/3/configuration").mock(
            return_value=httpx.Response(200, json={"images": {}})
        )
        assert TmdbClient("k").ping() == "TMDB key works"

    @respx.mock
    def test_a_refused_key_is_named_as_the_key(self):
        respx.get("https://api.themoviedb.org/3/configuration").mock(return_value=httpx.Response(401))
        with pytest.raises(TmdbError, match=r"^TMDB rejected the API key$"):
            TmdbClient("secret-key").ping()

    @respx.mock
    def test_ping_fails_when_the_address_has_no_configuration(self):
        respx.get("https://api.themoviedb.org/3/configuration").mock(return_value=httpx.Response(404))
        with pytest.raises(TmdbError, match="returned nothing"):
            TmdbClient("k").ping()

    @respx.mock
    def test_matching_tags_makes_no_count_reads(self):
        respx.get("https://api.themoviedb.org/3/search/keyword").mock(
            return_value=httpx.Response(200, json={"results": [{"id": 4543, "name": "thanksgiving"}]})
        )
        counts = respx.get("https://api.themoviedb.org/3/discover/movie")

        assert TmdbClient("k").match_keywords("thanksgiving") == [{"id": 4543, "name": "thanksgiving"}]
        assert not counts.called

    @pytest.mark.parametrize(
        "item,year",
        [
            ({"release_date": "2021-10-22"}, 2021),
            ({"release_date": "", "first_air_date": "2011-04-17"}, 2011),
            ({"release_date": "soon"}, None),
            ({"release_date": "202"}, None),
            ({}, None),
        ],
    )
    def test_release_year(self, item, year):
        assert release_year(item) == year

    @respx.mock
    def test_search_keywords_counts_each_tags_films_from_discover(self):
        """The editor shows how many films each tag holds; page 1 of discover carries ``total_results``. The
        keyword search answers what TMDB really answered (`tmdb_search_keyword.json`, rule 11); the counts are
        the ones TMDB gave for those tags the same day."""
        recorded = json.loads((FIXTURES / "tmdb_search_keyword.json").read_text())
        search = respx.get("https://api.themoviedb.org/3/search/keyword").mock(
            return_value=httpx.Response(200, json=recorded)
        )
        totals = {"4543": 133, "337336": 1}
        discover = respx.get("https://api.themoviedb.org/3/discover/movie").mock(
            side_effect=lambda request: httpx.Response(
                200, json={"page": 1, "results": [], "total_results": totals[request.url.params["with_keywords"]]}
            )
        )
        cache = DictCache()

        found = TmdbClient("k", cache=cache).search_keywords("thanksgiving", limit=2)
        TmdbClient("k", cache=cache).search_keywords("thanksgiving", limit=2)

        assert found == [
            {"id": 4543, "name": "thanksgiving", "movies": 133},
            {"id": 337336, "name": "thanksgiving prayer", "movies": 1},
        ]
        assert search.calls[0].request.url.params["query"] == "thanksgiving"
        assert sorted(call.request.url.params["with_keywords"] for call in discover.calls) == ["337336", "4543"]
        assert all(call.request.url.params["include_adult"] == "false" for call in discover.calls)

    @respx.mock
    def test_a_show_search_counts_each_tags_shows_from_tv_discover(self):
        """Tags are one id space, so the search is the same; only the count asks the TV list."""
        recorded = json.loads((FIXTURES / "tmdb_search_keyword.json").read_text())
        respx.get("https://api.themoviedb.org/3/search/keyword").mock(return_value=httpx.Response(200, json=recorded))
        movies = respx.get("https://api.themoviedb.org/3/discover/movie").mock(return_value=httpx.Response(500))
        tv = respx.get("https://api.themoviedb.org/3/discover/tv").mock(
            return_value=httpx.Response(200, json={"page": 1, "results": [], "total_results": 9})
        )

        found = TmdbClient("k").search_keywords("thanksgiving", limit=1, media_type=MediaType.SHOW)

        assert found == [{"id": 4543, "name": "thanksgiving", "shows": 9}]
        assert tv.calls[0].request.url.params["with_keywords"] == "4543"
        assert not movies.called

    def test_search_keywords_for_a_blank_query_makes_no_call(self):
        assert TmdbClient("k").search_keywords("  ") == []

    @respx.mock
    @pytest.mark.parametrize("workers", [1, 4])
    def test_discover_all_returns_the_same_list_however_many_pages_it_reads_at_once(self, workers):
        """A season's list is read to the end. Paged by popularity it silently loses ~7% of titles, because
        popularity moves between page reads; by release date it returns them all
        (tests/fixtures/tmdb_discover_paged.json)."""
        recorded = json.loads((FIXTURES / "tmdb_discover_paged.json").read_text())
        pages = {1: recorded["movie_page_1"], 34: recorded["movie_last_page"]}
        blank = {"page": 0, "total_pages": 34, "total_results": 676, "results": []}
        route = respx.get("https://api.themoviedb.org/3/discover/movie").mock(
            side_effect=lambda request: httpx.Response(
                200, json=pages.get(int(request.url.params["page"]), {**blank, "page": request.url.params["page"]})
            )
        )

        titles = TmdbClient("k").discover_all(MediaType.MOVIE, {"with_keywords": "3335|180193"}, workers=workers)

        expected = [r["id"] for r in recorded["movie_page_1"]["results"] + recorded["movie_last_page"]["results"]]
        assert [t["id"] for t in titles] == expected, "pages reassemble in page order"
        requested = [int(call.request.url.params["page"]) for call in route.calls]
        assert sorted(requested) == list(range(1, 35))
        params = route.calls.last.request.url.params
        assert params["sort_by"] == "primary_release_date.asc"
        assert params["include_adult"] == "false"
        assert params["with_keywords"] == "3335|180193"
        if workers == 1:
            assert requested == list(range(1, 35)), "one at a time, in order"


class TestMediaTypeAsAPlainString:
    """`MediaType` is a StrEnum and the API layer hands plain strings on, so "movie" must mean the movie index."""

    @respx.mock
    def test_a_plain_movie_string_searches_the_movie_index(self):
        movie = respx.get("https://api.themoviedb.org/3/search/movie").mock(
            return_value=httpx.Response(200, json={"results": [{"id": 438631, "title": "Dune"}]})
        )
        assert TmdbClient("k").search("Dune", "movie")["id"] == 438631
        assert movie.call_count == 1

    def test_an_unknown_media_type_raises_rather_than_reading_the_tv_index(self):
        with pytest.raises(KeyError):
            TmdbClient("k").search("Dune", "film")


class TestOneDetailReadPerTitle:
    @respx.mock
    def test_details_poster_and_synopsis_share_one_request(self):
        route = respx.get("https://api.themoviedb.org/3/movie/603").mock(
            return_value=httpx.Response(200, json={"id": 603, "poster_path": "/matrix.jpg", "overview": "Neo."})
        )
        client = TmdbClient("k", cache=DictCache())

        client.details(603, MediaType.MOVIE)

        assert client.poster_path(603, MediaType.MOVIE) == "/matrix.jpg"
        assert client.overview(603, MediaType.MOVIE) == "Neo."
        assert route.call_count == 1


class TestAnUnusableReplyNamesTheService:
    """A dropped connection or a proxy's page raises the client's own error, in words the owner can act on."""

    CLIENTS = (
        pytest.param(lambda: TmdbClient("k").ping(), "TMDB", id="tmdb"),
        pytest.param(lambda: TautulliClient("http://taut.test", "k").ping(), "Tautulli", id="tautulli"),
        pytest.param(lambda: TraktClient("cid").ping(), "Trakt", id="trakt"),
    )

    @respx.mock
    @pytest.mark.parametrize("call,app", CLIENTS)
    def test_a_proxy_page(self, call, app):
        respx.get().mock(return_value=httpx.Response(200, text="<html>sign in</html>"))
        with pytest.raises(RuntimeError, match=f"{app} returned a non-JSON body"):
            call()

    @respx.mock
    @pytest.mark.parametrize("call,app", CLIENTS)
    def test_nothing_answering(self, call, app, monkeypatch):
        monkeypatch.setattr(http_retry.time, "sleep", lambda _seconds: None)
        respx.get().mock(side_effect=httpx.ConnectError("down"))
        with pytest.raises(RuntimeError, match=rf"{app} unreachable \(ConnectError\)"):
            call()

    @respx.mock
    def test_a_tautulli_reply_of_the_wrong_shape(self):
        respx.get().mock(return_value=httpx.Response(200, json={"status": "ok"}))
        with pytest.raises(RuntimeError, match="Tautulli sent an unexpected reply"):
            TautulliClient("http://taut.test", "k").friendly_names()


class TestTraktClient:
    @respx.mock
    def test_related_crosses_tmdb_then_normalizes(self):
        respx.get("https://api.trakt.tv/search/tmdb/550").mock(
            return_value=httpx.Response(200, json=[{"movie": {"ids": {"slug": "fight-club-1999", "tmdb": 550}}}])
        )
        respx.get("https://api.trakt.tv/movies/fight-club-1999/related").mock(
            return_value=httpx.Response(
                200, json=[{"title": "Se7en", "year": 1995, "ids": {"tmdb": 807}, "genres": ["thriller"]}]
            )
        )
        out = TraktClient("cid").related(550, MediaType.MOVIE)
        assert out == [{"tmdb_id": 807, "title": "Se7en", "year": 1995, "genres": ["thriller"]}]

    @respx.mock
    def test_related_uses_the_show_endpoints_for_shows(self):
        search = respx.get("https://api.trakt.tv/search/tmdb/1399").mock(
            return_value=httpx.Response(200, json=[{"show": {"ids": {"slug": "game-of-thrones"}}}])
        )
        related = respx.get("https://api.trakt.tv/shows/game-of-thrones/related").mock(
            return_value=httpx.Response(
                200, json=[{"title": "Rome", "year": 2005, "ids": {"tmdb": 1234}, "genres": ["drama"]}]
            )
        )
        out = TraktClient("cid").related(1399, MediaType.SHOW)
        assert out == [{"tmdb_id": 1234, "title": "Rome", "year": 2005, "genres": ["drama"]}]
        assert related.called  # the /shows/ endpoint (not /movies/) was used
        assert search.calls.last.request.url.params.get("type") == "show"

    @respx.mock
    def test_unknown_seed_returns_empty_not_error(self):
        respx.get("https://api.trakt.tv/search/tmdb/999").mock(return_value=httpx.Response(200, json=[]))
        assert TraktClient("cid").related(999, MediaType.MOVIE) == []

    @respx.mock
    def test_bad_key_raises_clean_error_without_leaking_it(self):
        respx.get("https://api.trakt.tv/movies/trending").mock(return_value=httpx.Response(403))
        with pytest.raises(TraktError) as excinfo:
            TraktClient("secret-cid").ping()
        assert "rejected the API key" in str(excinfo.value)
        assert "secret-cid" not in str(excinfo.value)
        # Named as the likely cause, because Trakt made API keys VIP-only and a lapsed subscription
        # takes a working key down with it — "rejected" alone sent a reporter checking a good key.
        assert "VIP" in str(excinfo.value)

    @respx.mock
    def test_trakt_saying_not_vip_is_reported_as_that_and_not_as_a_bad_key(self):
        """Issue #73. 426 is Trakt's own "you are not a VIP" signal (docs.trakt.tv/docs/vip-methods),
        and it is the ONLY authoritative answer available to us: the endpoint that reports VIP status
        needs an OAuth user token, and Shortlist is deliberately client-id-only. Reporting it as a bad
        key would send someone to regenerate a key that is perfectly valid."""
        respx.get("https://api.trakt.tv/movies/trending").mock(return_value=httpx.Response(426))
        with pytest.raises(TraktError) as excinfo:
            TraktClient("secret-cid").ping()
        assert "426" in str(excinfo.value)
        assert "VIP" in str(excinfo.value)
        assert "rejected the API key" not in str(excinfo.value)
        assert "secret-cid" not in str(excinfo.value)

    @respx.mock
    def test_related_is_cached_across_calls(self):
        # The related graph depends only on (tmdb_id, media_type), so a second call — a second user,
        # or the next nightly run — must serve from cache without re-hitting Trakt.
        search = respx.get("https://api.trakt.tv/search/tmdb/550").mock(
            return_value=httpx.Response(200, json=[{"movie": {"ids": {"slug": "fight-club-1999", "tmdb": 550}}}])
        )
        related = respx.get("https://api.trakt.tv/movies/fight-club-1999/related").mock(
            return_value=httpx.Response(200, json=[{"title": "Se7en", "ids": {"tmdb": 807}}])
        )
        client = TraktClient("cid", cache=DictCache())
        first = client.related(550, MediaType.MOVIE)
        second = client.related(550, MediaType.MOVIE)
        assert first == second
        assert search.call_count == 1 and related.call_count == 1  # second call served from cache

    @respx.mock
    def test_empty_related_is_cached_too(self):
        # A seed Trakt doesn't know stays unknown for the TTL rather than being re-looked-up every run.
        search = respx.get("https://api.trakt.tv/search/tmdb/999").mock(return_value=httpx.Response(200, json=[]))
        client = TraktClient("cid", cache=DictCache())
        assert client.related(999, MediaType.MOVIE) == []
        assert client.related(999, MediaType.MOVIE) == []
        assert search.call_count == 1  # the miss was cached, not re-attempted

    @respx.mock
    def test_a_trakt_error_is_never_cached(self):
        # A failure must not poison the cache — the next run should retry, not serve []. (403 isn't
        # retried, so this stays fast: no backoff sleeps.)
        respx.get("https://api.trakt.tv/search/tmdb/550").mock(return_value=httpx.Response(403))
        cache = DictCache()
        with pytest.raises(TraktError):
            TraktClient("cid", cache=cache).related(550, MediaType.MOVIE)
        assert cache.store == {}

    @respx.mock
    @pytest.mark.parametrize("status", [401, 403, 426])
    def test_a_refused_key_stops_every_later_call_without_a_request(self, status):
        route = respx.get(url__startswith="https://api.trakt.tv/").mock(return_value=httpx.Response(status))
        client = TraktClient("cid")

        with pytest.raises(TraktError) as first:
            client.related(550, MediaType.MOVIE)
        with pytest.raises(TraktError, match="not being asked again") as second:
            client.related(551, MediaType.MOVIE)

        assert route.call_count == 1
        assert str(first.value) in str(second.value)

    @respx.mock
    def test_an_outage_is_given_up_on_after_five_failures_in_a_row_and_said_once(self):
        route = respx.get(url__startswith="https://api.trakt.tv/").mock(return_value=httpx.Response(501))
        client = TraktClient("cid")

        with captured_logs("WARNING") as records:
            for seed in range(8):
                with pytest.raises(TraktError):
                    client.related(seed, MediaType.MOVIE)

        assert route.call_count == TRIP_AFTER
        assert sum("Giving up on Trakt" in r["message"] for r in records) == 1

    @respx.mock
    def test_a_404_about_one_title_is_not_counted_as_an_outage(self):
        route = respx.get(url__startswith="https://api.trakt.tv/").mock(return_value=httpx.Response(404))
        client = TraktClient("cid")

        for seed in range(TRIP_AFTER + 1):
            with pytest.raises(TraktError, match="HTTP 404"):
                client.related(seed, MediaType.MOVIE)

        assert route.call_count == TRIP_AFTER + 1


class TestTrending:
    @respx.mock
    @pytest.mark.parametrize(("media", "kind"), [(MediaType.MOVIE, "movie"), (MediaType.SHOW, "tv")])
    def test_reads_the_list_and_keeps_it_six_hours(self, media: MediaType, kind: str):
        route = respx.get(f"https://api.themoviedb.org/3/trending/{kind}/day").mock(
            return_value=httpx.Response(200, json={"results": [{"id": 1}]})
        )
        cache = MagicMock()
        cache.get.return_value = None

        assert TmdbClient("k", cache=cache).trending(media, "day") == [{"id": 1}]
        assert route.call_count == 1
        assert cache.set.call_args.args[2] == 6 * 3600

    def test_an_unknown_window_is_refused(self):
        with pytest.raises(ValueError, match="day"):
            TmdbClient("k").trending(MediaType.MOVIE, "month")
