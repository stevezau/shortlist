"""TmdbClient's tag reads and the studio search behind the request holds."""

from __future__ import annotations

import httpx
import pytest
import respx

from shortlist.engine.clients.tmdb import TmdbClient, rank_companies

API = "https://api.themoviedb.org/3"
CONCERT, ANIME, A24 = 6029, 210024, 41077


class TestKeywordClient:
    @respx.mock
    def test_reads_the_movie_keywords_endpoint(self):
        respx.get(f"{API}/movie/100/keywords").mock(
            return_value=httpx.Response(200, json={"id": 100, "keywords": [{"id": CONCERT, "name": "concert"}]})
        )
        assert TmdbClient("k").movie_keywords(100) == {CONCERT: "concert"}

    @respx.mock
    def test_a_movie_with_no_keywords_is_an_empty_answer(self):
        respx.get(f"{API}/movie/100/keywords").mock(return_value=httpx.Response(200, json={"id": 100, "keywords": []}))
        assert TmdbClient("k").movie_keywords(100) == {}

    @respx.mock
    @pytest.mark.parametrize("payload", [{}, {"keywords": None}, {"keywords": [{"name": "x"}]}])
    def test_a_missing_or_malformed_payload_raises(self, payload):
        respx.get(f"{API}/movie/100/keywords").mock(return_value=httpx.Response(200, json=payload))
        with pytest.raises(ValueError):
            TmdbClient("k").movie_keywords(100)

    @respx.mock
    def test_reads_the_tv_keywords_endpoint_which_lists_them_under_results(self):
        """`GET /tv/{id}/keywords` answers ``{"id", "results": [...]}`` where the movie one says ``keywords``."""
        respx.get(f"{API}/tv/100/keywords").mock(
            return_value=httpx.Response(200, json={"id": 100, "results": [{"id": ANIME, "name": "anime"}]})
        )
        assert TmdbClient("k").show_keywords(100) == {ANIME: "anime"}

    @respx.mock
    @pytest.mark.parametrize("payload", [{}, {"keywords": [{"id": ANIME, "name": "anime"}]}, {"results": None}])
    def test_a_tv_payload_without_its_results_list_raises(self, payload):
        """A movie-shaped payload is not a show's answer: reading `keywords` here would hold every show."""
        respx.get(f"{API}/tv/100/keywords").mock(return_value=httpx.Response(200, json=payload))
        with pytest.raises(ValueError):
            TmdbClient("k").show_keywords(100)


def _company(cid: int, name: str, logo: bool = False, country: str = "US") -> dict:
    """One `/search/company` result, as TMDB returns it."""
    return {"id": cid, "name": name, "logo_path": f"/{cid}.png" if logo else None, "origin_country": country}


def _pages(*pages: list[dict]) -> respx.Route:
    """`/search/company` answering page by page, with TMDB's `total_pages`."""

    def answer(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", 1))
        return httpx.Response(200, json={"page": page, "results": pages[page - 1], "total_pages": len(pages)})

    return respx.get(f"{API}/search/company").mock(side_effect=answer)


class TestCompanySearch:
    @respx.mock
    def test_returns_each_company_with_its_country_and_logo(self):
        route = _pages([_company(A24, "A24", logo=True), _company(7, "A24 Films", country=""), {"name": "no id"}])

        assert TmdbClient("k").search_companies(" a24 ") == [
            {"id": A24, "name": "A24", "country": "US", "logo_path": f"/{A24}.png"},
            {"id": 7, "name": "A24 Films", "country": "", "logo_path": ""},
        ]
        assert route.call_count == 1
        assert route.calls[0].request.url.params["query"] == "a24"

    @respx.mock
    def test_a_blank_query_makes_no_call(self):
        # respx refuses any request it has no route for, so a call would fail the test.
        assert TmdbClient("k").search_companies("  ") == []

    @respx.mock
    def test_reads_a_second_page_and_finds_the_studio_tmdb_left_off_the_first(self):
        """Shaped like TMDB's answer for "disney" (2026-11-12): ten Disney offices and channels lead, and
        neither Walt Disney Animation Studios (6125) nor Walt Disney Pictures (2) is in the first ten."""
        offices = ["Türkiye", "Interactive", "Destinations", "Research", "Junior", "Channel", "XD", "Theatrical"]
        first = [_company(900 + i, f"Disney {n}", logo=n in ("Junior", "Channel")) for i, n in enumerate(offices)]
        first += [_company(950, "The Disney Archives"), _company(951, "Ub Iwerks and Disney")]
        second = [
            _company(952, "Euro Disney"),
            _company(6125, "Walt Disney Animation Studios", logo=True),
            _company(2, "Walt Disney Pictures", logo=True),
            _company(900, "Disney Türkiye"),  # TMDB repeats an entry across pages now and then
        ]
        route = _pages(first, second)

        found = [c["name"] for c in TmdbClient("k").search_companies("disney")]

        assert found == [
            *(f"Disney {n}" for n in offices),  # names starting with the query, in TMDB's order
            "Walt Disney Animation Studios",  # then anything with a logo
            "Walt Disney Pictures",
            "The Disney Archives",  # then the rest
            "Ub Iwerks and Disney",
            "Euro Disney",
        ]
        assert [call.request.url.params.get("page") for call in route.calls] == [None, "2"]

    def test_an_exact_name_leads_then_names_starting_with_the_query(self):
        """Shaped like "dreamworks", where TMDB had DreamWorks Animation (521) ninth."""
        companies = [
            {"id": 1, "name": "Amblin DreamWorks", "logo_path": "/1.png"},
            {"id": 2, "name": "DreamWorks Television", "logo_path": ""},
            {"id": 3, "name": "Pacific Data Images (DreamWorks)", "logo_path": ""},
            {"id": 7, "name": "dreamworks", "logo_path": ""},
            {"id": 521, "name": "DreamWorks Animation", "logo_path": "/521.png"},
        ]
        assert [c["id"] for c in rank_companies(companies, "DreamWorks")] == [7, 2, 521, 1, 3]

    def test_walt_disney_finds_the_studios_past_the_archives(self):
        """Shaped like "walt disney": Walt Disney Studio (171657), Walt Disney Atrractions and the archives
        lead TMDB's list; the two studios an owner means sit behind them."""
        companies = [
            {"id": 171657, "name": "Walt Disney Studio", "logo_path": ""},
            {"id": 11, "name": "The Walt Disney Company", "logo_path": "/11.png"},
            {"id": 12, "name": "Walt Disney Atrractions", "logo_path": ""},
            {"id": 13, "name": "Archives of Walt Disney", "logo_path": ""},
            {"id": 6125, "name": "Walt Disney Animation Studios", "logo_path": "/6125.png"},
            {"id": 2, "name": "Walt Disney Pictures", "logo_path": "/2.png"},
        ]
        ranked = [c["id"] for c in rank_companies(companies, "walt disney")]
        assert ranked == [171657, 12, 6125, 2, 11, 13]
