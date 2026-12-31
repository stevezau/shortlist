"""MDBList client: ratings-by-TMDB-id, whole-set caching, normalisation, and quota handling."""

from __future__ import annotations

import json
from contextlib import suppress
from pathlib import Path

import httpx
import pytest
import respx

from shortlist.engine.breaker import TRIP_AFTER
from shortlist.engine.clients import http_retry
from shortlist.engine.clients.mdblist import (
    RATING_CACHE_TTL_S,
    MdbListClient,
    MdbListError,
    MdbListNoAnswerError,
    MdbListRateLimitError,
    MdbListUnavailableError,
)
from shortlist.engine.models import MediaType
from tests.log_support import captured_messages
from tests.unit.engine.picking.candidates_support import DictCache

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"


def _no_answer(client: MdbListClient, tmdb_id: int) -> type[MdbListNoAnswerError]:
    with pytest.raises(MdbListNoAnswerError) as raised:
        client.rating(tmdb_id, MediaType.MOVIE, "imdb")
    return raised.type


# A movie/tmdb response: IMDb is 0..10, every other source 0..100 (tests/fixtures/mdblist_ratings.json).
RATINGS = {
    "ids": {"imdb": "tt1", "tmdb": 273481},
    "ratings": [
        {"source": "imdb", "value": 8.2, "votes": 102000},
        {"source": "trakt", "value": 79, "votes": 4000},
        {"source": "tomatoes", "value": 92, "votes": 250},  # critic score, 0..100
        {"source": "metacritic", "value": 75, "votes": 40},
        {"source": "tmdb", "value": 80, "votes": 9000},
    ],
}


class TestMdbListRating:
    @respx.mock
    def test_returns_the_chosen_source_normalised_to_a_0_10_scale(self):
        respx.get("https://api.mdblist.com/tmdb/movie/273481").mock(return_value=httpx.Response(200, json=RATINGS))
        client = MdbListClient("k")
        assert client.rating(273481, MediaType.MOVIE, "imdb") == (8.2, 102000)
        # RT is 0..100 in MDBList; normalised to 9.2 on our 0..10 floor scale.
        rt = client.rating(273481, MediaType.MOVIE, "tomatoes")
        assert rt is not None and rt[0] == 9.2

    @respx.mock
    def test_a_low_rt_score_normalises_below_the_floor_not_above_it(self):
        # Regression: a genuine RT 8% (0..100) must become 0.8, NOT 8.0 — else a panned title clears a
        # min_rating of 7 and gets auto-requested. Scale by source, never by magnitude.
        respx.get("https://api.mdblist.com/tmdb/movie/9").mock(
            return_value=httpx.Response(200, json={"ratings": [{"source": "tomatoes", "value": 8, "votes": 200}]})
        )
        rt = MdbListClient("k").rating(9, MediaType.MOVIE, "tomatoes")
        assert rt == (0.8, 0)  # 8/100 -> 0.8; RT votes aren't an audience count, so 0

    @respx.mock
    def test_one_call_caches_every_source(self):
        route = respx.get("https://api.mdblist.com/tmdb/movie/273481").mock(
            return_value=httpx.Response(200, json=RATINGS)
        )
        cache = DictCache()
        client = MdbListClient("k", cache=cache)
        assert client.rating(273481, MediaType.MOVIE, "imdb")[0] == 8.2
        # A different source for the SAME title is served from cache — no second HTTP call.
        assert client.rating(273481, MediaType.MOVIE, "metacritic")[0] == 7.5
        assert route.call_count == 1
        # Only the first cost quota. The request gate budgets against THIS, not against how many
        # titles it inspected — billing cache hits is what starved it in production.
        assert client.live_lookups == 1

    @respx.mock
    def test_told_to_use_the_cache_only_it_asks_about_nothing_new(self):
        route = respx.get("https://api.mdblist.com/tmdb/movie/273481").mock(
            return_value=httpx.Response(200, json=RATINGS)
        )
        client = MdbListClient("k", cache=DictCache())
        client.cached_only = True
        assert client.rating(273481, MediaType.MOVIE, "imdb") is None and not route.called

        client.cached_only = False
        client.rating(273481, MediaType.MOVIE, "imdb")
        client.cached_only = True

        assert client.rating(273481, MediaType.MOVIE, "tomatoes")[0] == 9.2
        assert route.call_count == client.live_lookups == 1

    @respx.mock
    def test_a_failed_call_still_counts_against_the_quota(self):
        respx.get("https://api.mdblist.com/tmdb/movie/9").mock(return_value=httpx.Response(500))
        client = MdbListClient("k", cache=DictCache())
        with pytest.raises(MdbListNoAnswerError):
            client.rating(9, MediaType.MOVIE, "imdb")
        assert client.live_lookups == 1, "MDBList bills the request, not the useful answer"

    @respx.mock
    def test_it_stops_calling_a_dead_mdblist_instead_of_walking_the_whole_budget(self, monkeypatch):
        """The failure this pins cost over an hour of a real run.

        MDBList went down mid-run on 2026-09-04. Every lookup burned the full retry ladder (3
        attempts x a 15s timeout plus backoff, ~43s each) and returned a soft None, so the run walked
        its entire 100-lookup budget one dead call at a time — and would have done it again every
        night until MDBList came back.
        """
        monkeypatch.setattr("shortlist.engine.clients.http_retry.time.sleep", lambda _s: None)
        route = respx.get(url__regex=r"https://api\.mdblist\.com/tmdb/movie/\d+").mock(
            side_effect=httpx.ReadTimeout("mdblist is down")
        )
        client = MdbListClient("k", cache=DictCache())

        raised = [_no_answer(client, tmdb_id) for tmdb_id in range(1, 21)]

        # One failed lookup each, then "stopped answering" from the call that opened the breaker onwards.
        assert raised == [MdbListNoAnswerError] * (TRIP_AFTER - 1) + [MdbListUnavailableError] * (21 - TRIP_AFTER)
        # 20 titles asked for, but the client stopped CALLING after it was sure.
        assert route.call_count == TRIP_AFTER * http_retry.DEFAULT_ATTEMPTS
        assert client.live_lookups == TRIP_AFTER, "a title nothing was asked about cost no quota"

    @respx.mock
    def test_one_good_answer_clears_the_failures_behind_it(self):
        """A blip must not creep the client toward giving up over a whole run."""
        down = [httpx.Response(500)] * http_retry.DEFAULT_ATTEMPTS * (TRIP_AFTER - 1)
        route = respx.get(url__regex=r"https://api\.mdblist\.com/tmdb/movie/\d+").mock(
            side_effect=[*down, httpx.Response(200, json=RATINGS), *down, httpx.Response(200, json=RATINGS)]
        )
        client = MdbListClient("k", cache=DictCache())

        # One title each: a repeated id would be served from the cache after the first answer.
        for tmdb_id in range(1, 2 * TRIP_AFTER):
            with suppress(MdbListNoAnswerError):
                client.rating(tmdb_id, MediaType.MOVIE, "imdb")

        assert client.rating(2 * TRIP_AFTER, MediaType.MOVIE, "imdb") == (8.2, 102000)
        assert route.call_count == 2 * len(down) + 2

    @respx.mock
    def test_a_429_does_not_trip_the_breaker(self):
        """A quota verdict has its own handling and means something different from an outage."""
        respx.get("https://api.mdblist.com/tmdb/movie/9").mock(return_value=httpx.Response(429))
        client = MdbListClient("k", cache=DictCache())
        for _ in range(6):
            with pytest.raises(MdbListRateLimitError):
                client.rating(9, MediaType.MOVIE, "imdb")
        assert client._breaker.open is False

    @respx.mock
    def test_a_404_does_not_trip_the_breaker(self):
        """A 404 means "not in our catalogue", not "we are down".

        Observed on the live server 2026-09-05: five unstocked titles in a row opened the breaker at
        03:37, so MDBList went dark for the REST of that run and every remaining title went unrated
        — which silently drops request ordering back to TMDB. The endpoint was healthy throughout
        (probed the same morning: a bad key answers 401, a retired path answers 404, and production
        was getting 404 with a valid key — i.e. a genuine per-title miss).
        """
        route = respx.get(url__regex=r"https://api\.mdblist\.com/tmdb/movie/\d+").mock(return_value=httpx.Response(404))
        client = MdbListClient("k", cache=DictCache())

        for tmdb_id in range(1, 21):
            assert client.rating(tmdb_id, MediaType.MOVIE, "imdb") is None

        assert client._breaker.open is False
        # The real regression was invisible in the return values — every lookup answers None either
        # way. It only shows in whether the client KEPT ASKING, so assert the call count: with 404
        # counted as a failure this stopped at 5.
        assert route.call_count == 20, route.call_count

    @respx.mock
    def test_a_404_clears_the_failures_behind_it(self):
        """A miss proves the server is answering, so it resets the run of failures like a 200 does.

        Without this, four real failures plus a scattering of misses would still creep the client to
        the trip point over a long run.
        """
        respx.get("https://api.mdblist.com/tmdb/movie/9").mock(return_value=httpx.Response(404))
        client = MdbListClient("k", cache=DictCache())
        for _ in range(TRIP_AFTER - 1):
            client._breaker.failed()

        assert client.rating(9, MediaType.MOVIE, "imdb") is None

        assert client._breaker._streak == 0
        assert client._breaker.open is False

    @respx.mock
    def test_a_title_mdblist_does_not_carry_is_asked_about_once(self):
        route = respx.get("https://api.mdblist.com/tmdb/movie/9").mock(return_value=httpx.Response(404))
        cache = DictCache()
        client = MdbListClient("k", cache=cache)

        assert client.rating(9, MediaType.MOVIE, "imdb") is None
        assert client.rating(9, MediaType.MOVIE, "imdb") is None

        assert route.call_count == 1
        assert client.live_lookups == 1
        assert cache.ttls["v2:movie:9"] == RATING_CACHE_TTL_S

    @respx.mock
    def test_defer_recheck_restamps_the_ttl_without_refetching(self):
        route = respx.get("https://api.mdblist.com/tmdb/movie/273481").mock(
            return_value=httpx.Response(200, json=RATINGS)
        )
        cache = DictCache()
        client = MdbListClient("k", cache=cache)
        client.rating(273481, MediaType.MOVIE, "imdb")
        assert cache.ttls["v2:movie:273481"] == RATING_CACHE_TTL_S

        client.defer_recheck(273481, MediaType.MOVIE, 60 * 24 * 3600)

        assert cache.ttls["v2:movie:273481"] == 60 * 24 * 3600
        assert route.call_count == 1, "holding a score must not buy it again"
        assert client.live_lookups == 1
        # The score itself is untouched, so a later run reads the real value — a deferral holds the
        # rating, never a verdict, and a lowered floor admits the title straight away.
        assert client.rating(273481, MediaType.MOVIE, "imdb") == (8.2, 102000)

    def test_defer_recheck_on_an_uncached_title_is_a_no_op(self):
        cache = DictCache()
        MdbListClient("k", cache=cache).defer_recheck(1, MediaType.MOVIE, 999)
        assert cache.store == {}, "there is no verdict to hold on to, and none may be invented"

    @respx.mock
    def test_shows_hit_the_show_path(self):
        route = respx.get("https://api.mdblist.com/tmdb/show/99").mock(return_value=httpx.Response(200, json=RATINGS))
        MdbListClient("k").rating(99, MediaType.SHOW, "imdb")
        assert route.called

    @respx.mock
    def test_429_raises_rate_limit_error(self):
        route = respx.get("https://api.mdblist.com/tmdb/movie/5").mock(
            return_value=httpx.Response(429, headers={"Retry-After": "60"})
        )
        with pytest.raises(MdbListRateLimitError):
            MdbListClient("k").rating(5, MediaType.MOVIE, "imdb")
        assert route.call_count == 1, "a spent daily quota does not come back in a minute"

    @respx.mock
    def test_a_missing_source_returns_none(self):
        respx.get("https://api.mdblist.com/tmdb/movie/6").mock(
            return_value=httpx.Response(200, json={"ratings": [{"source": "imdb", "value": 8.0, "votes": 10}]})
        )
        # letterboxd isn't among the ones we surface.
        assert MdbListClient("k").rating(6, MediaType.MOVIE, "letterboxd") is None

    @respx.mock
    def test_ping_reports_quota_from_a_single_user_call(self):
        route = respx.get("https://api.mdblist.com/user").mock(
            return_value=httpx.Response(200, json={"api_requests": 1000, "api_requests_count": 137})
        )

        # The Test button auto-fires on page load, so a second call would bill two requests against
        # the daily cap every time someone opens Settings.
        assert "137 of 1000" in MdbListClient("k").ping()
        assert route.call_count == 1


class TestAFailedPing:
    @respx.mock
    @pytest.mark.parametrize(
        ("outcome", "message"),
        [
            (httpx.ConnectError("no route"), "MDBList unreachable (ConnectError)"),
            (httpx.Response(401), "MDBList refused the API key. Check it, then press Test."),
            (httpx.Response(403), "MDBList refused the API key. Check it, then press Test."),
            (httpx.Response(503), "MDBList returned HTTP 503"),
        ],
        ids=["unreachable", "bad-key", "refused-key", "server-error"],
    )
    def test_the_test_button_says_what_failed_without_the_key(self, outcome, message):
        route = respx.get("https://api.mdblist.com/user")
        route.side_effect = [outcome] * http_retry.DEFAULT_ATTEMPTS

        with pytest.raises(MdbListError) as raised:
            MdbListClient("SECRETKEY").ping()

        assert str(raised.value) == message
        assert "SECRETKEY" not in str(raised.value)


class TestAnUnreadableReply:
    """A 200 that is not a ratings reply: warned about, never cached, and never read as "no ratings"."""

    URL = r"https://api\.mdblist\.com/tmdb/movie/\d+"

    @respx.mock
    @pytest.mark.parametrize(
        "response",
        [
            pytest.param(httpx.Response(200, text="<html>proxy</html>"), id="html"),
            pytest.param(httpx.Response(200, json=[]), id="list"),
        ],
    )
    def test_a_reply_that_is_not_an_object_counts_toward_the_breaker(self, response):
        route = respx.get(url__regex=self.URL).mock(return_value=response)
        cache = DictCache()
        client = MdbListClient("k", cache=cache)

        with captured_messages() as lines:
            for tmdb_id in range(1, 21):
                _no_answer(client, tmdb_id)

        assert route.call_count == TRIP_AFTER
        assert cache.store == {}
        assert "unreadable" in lines[0]

    @respx.mock
    @pytest.mark.parametrize("body", [{"error": "x"}, {"ratings": None}], ids=["no-ratings", "null-ratings"])
    def test_an_object_without_a_ratings_list_is_not_cached_and_not_an_outage(self, body):
        route = respx.get(url__regex=self.URL).mock(return_value=httpx.Response(200, json=body))
        cache = DictCache()
        client = MdbListClient("k", cache=cache)

        with captured_messages() as lines:
            for tmdb_id in range(1, 21):
                assert client.rating(tmdb_id, MediaType.MOVIE, "imdb") is None

        assert route.call_count == 20
        assert cache.store == {}
        assert len(lines) == 20

    @respx.mock
    def test_ping_of_a_user_body_that_is_not_an_object_just_says_connected(self):
        respx.get("https://api.mdblist.com/user").mock(return_value=httpx.Response(200, json=[1]))
        assert MdbListClient("k").ping() == "Connected to MDBList"


class TestRealReplies:
    """Two recorded replies. MDBList sends Trakt and TMDB scores out of 100; read as out of 10, any title cleared
    the owner's minimum rating."""

    @pytest.mark.parametrize(
        ("path", "source", "expected"),
        [
            ("movie/278", "imdb", (9.3, 3277099)),
            ("movie/278", "trakt", (9.1, 50621)),
            ("movie/278", "tmdb", (8.7, 32197)),
            ("movie/278", "tomatoes", (8.9, 0)),
            ("movie/278", "metacritic", (8.2, 0)),
            ("show/1396", "imdb", (9.5, 2718696)),
            ("show/1396", "trakt", (9.3, 76894)),
            ("show/1396", "tmdb", (9.0, 19388)),
        ],
    )
    @respx.mock
    def test_every_source_is_read_out_of_ten(self, path: str, source: str, expected: tuple[float, int]):
        replies = json.loads((FIXTURES / "mdblist_ratings.json").read_text())
        respx.get(f"https://api.mdblist.com/tmdb/{path}").mock(return_value=httpx.Response(200, json=replies[path]))
        kind, tmdb_id = path.split("/")

        assert MdbListClient("k").rating(int(tmdb_id), MediaType(kind), source) == expected

    @respx.mock
    def test_a_score_cached_before_the_scale_was_right_is_asked_for_again(self):
        """The old key could hold a Trakt 8 out of 100, which reads as a good 8 out of 10."""
        cache = DictCache()
        cache.set("movie:7", json.dumps({"trakt": [8.0, 4000]}), RATING_CACHE_TTL_S)
        payload = {"ratings": [{"source": "trakt", "value": 8, "votes": 4000}]}
        respx.get("https://api.mdblist.com/tmdb/movie/7").mock(return_value=httpx.Response(200, json=payload))

        assert MdbListClient("k", cache=cache).rating(7, MediaType.MOVIE, "trakt") == (0.8, 4000)


class TestAScoreOffItsScale:
    """`SCALE_100` says which sources MDBList reports out of 100. If it is wrong for one, every title would
    clear the request gate, so a score above 10 after scaling is refused."""

    @respx.mock
    def test_it_is_refused_from_a_fresh_reply_and_from_the_cache_and_warned_once(self):
        payload = {"ratings": [{"source": "imdb", "value": 79, "votes": 4000}]}
        route = respx.get("https://api.mdblist.com/tmdb/movie/7").mock(return_value=httpx.Response(200, json=payload))
        client = MdbListClient("k", cache=DictCache())

        with captured_messages() as lines:
            assert client.rating(7, MediaType.MOVIE, "imdb") is None
            assert client.rating(7, MediaType.MOVIE, "imdb") is None

        assert route.call_count == 1
        assert [line for line in lines if "above 10" in line] == [
            "MDBList returned a imdb score above 10 (79.0), so it is not on the scale Shortlist reads. "
            "Titles are left unrated by imdb."
        ]
