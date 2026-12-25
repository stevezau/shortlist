"""Tests for the web-search clients (the llm_web external-search backends: Exa and SearXNG)."""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import respx

from shortlist.engine.clients import search as search_mod
from shortlist.engine.clients.search import (
    _EXA_TIMEOUTS,
    _EXA_TITLE_SCHEMA,
    DEFAULT_EXA_SEARCH_TYPE,
    EXA_SEARCH_TYPES,
    EXA_SEARCH_URL,
    KEENABLE_PUBLIC_SEARCH_URL,
    KEENABLE_SEARCH_URL,
    ExaClient,
    KeenableClient,
    SearchResult,
    SearxngClient,
    TitleCandidate,
    extracts_titles,
)

_KEENABLE = json.loads((Path(__file__).parents[1] / "fixtures" / "keenable_search.json").read_text())
_KEENABLE_HOURLY_CAP = json.loads(
    (Path(__file__).parents[1] / "fixtures" / "keenable_rate_limit_hourly.json").read_text()
)
_FIXTURE = json.loads((Path(__file__).parents[1] / "fixtures" / "searxng_search.json").read_text())
# A real Exa `deep-lite` response with `outputSchema` attached, recorded 2026-09-02. Verbatim except
# the `grounding` array, trimmed from 93 near-identical entries to 3 (40KB of the 59KB).
_EXA_STRUCTURED = json.loads((Path(__file__).parents[1] / "fixtures" / "exa_search_structured.json").read_text())

_RESULTS = {
    "results": [
        {"title": "The 25 best sci-fi films of 2024", "url": "https://ex.com/a", "text": "Dune: Part Two ..."},
        {"title": "What to watch next", "url": "https://ex.com/b", "text": "Shogun is a must ..."},
        {"title": "", "url": "https://ex.com/c", "text": "no title — skipped"},
    ]
}


def _basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


class TestExaClient:
    @respx.mock
    def test_search_sends_key_header_and_query_then_parses_results(self):
        route = respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(200, json=_RESULTS))
        out = ExaClient("exa-key-123").search("what to watch next if you liked Arrival", num_results=5)

        # SUT-controlled contract: the key rides the header (never the URL), and our query + count go up.
        request = route.calls.last.request
        assert request.headers["x-api-key"] == "exa-key-123"
        body = json.loads(request.content)
        assert body["query"] == "what to watch next if you liked Arrival"
        assert body["numResults"] == 5
        assert body["contents"]["text"]["maxCharacters"] > 0  # we ask for extracted text to feed the LLM

        # Parsing: two titled results kept in order, the title-less one dropped.
        assert out == [
            SearchResult(title="The 25 best sci-fi films of 2024", url="https://ex.com/a", text="Dune: Part Two ..."),
            SearchResult(title="What to watch next", url="https://ex.com/b", text="Shogun is a must ..."),
        ]

    @respx.mock
    def test_ping_confirms_the_key_when_exa_answers(self):
        respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(200, json={"results": [{"title": "x"}]}))
        assert ExaClient("k").ping() == "Exa key works"

    @respx.mock
    def test_ping_still_confirms_the_key_when_the_probe_finds_nothing(self):
        """A working key that happened to return no rows read as "ok — 0 result" in green, which is
        how a success renders as a failure. The probe runs on the cheapest mode, which measurably
        returns nothing sometimes, so this is the normal case rather than an edge one. Whether Exa
        answered at all is the entire question the Test button asks."""
        respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(200, json={"results": []}))
        assert ExaClient("k").ping() == "Exa key works"

    @respx.mock
    def test_ping_still_raises_on_a_bad_key(self):
        """The message must not become reassuring in every case — a dead key still has to fail."""
        respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(401, json={"error": "bad key"}))
        with pytest.raises(httpx.HTTPStatusError):
            ExaClient("bad").ping()

    @respx.mock
    @pytest.mark.parametrize(
        "reply",
        [httpx.Response(200, text="<html>busy</html>"), httpx.Response(200, json=[{"title": "x"}])],
        ids=["not-json", "a-list"],
    )
    def test_a_200_that_is_not_a_json_object_is_an_unreadable_answer(self, reply):
        respx.post(EXA_SEARCH_URL).mock(return_value=reply)
        with pytest.raises(search_mod.SearchAnswerUnreadable):
            ExaClient("k").search("q")

    @respx.mock
    def test_search_raises_on_http_error(self):
        respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(401, json={"error": "bad key"}))
        with pytest.raises(httpx.HTTPStatusError):
            ExaClient("bad").search("q")

    @respx.mock
    def test_429_is_retried_then_succeeds(self, monkeypatch):
        import shortlist.engine.clients.http_retry as http_retry

        monkeypatch.setattr(http_retry.time, "sleep", lambda *_: None)  # don't actually wait in tests
        route = respx.post(EXA_SEARCH_URL)
        route.side_effect = [httpx.Response(429), httpx.Response(200, json={"results": [{"title": "ok"}]})]
        out = ExaClient("k").search("q")
        assert [r.title for r in out] == ["ok"]
        assert len(route.calls) == 2  # rate-limited once, retried once


class TestExaStructuredExtraction:
    """Exa's `outputSchema` synthesis — the titles the found pages recommend, extracted server-side."""

    @respx.mock
    def test_extracts_titles_from_a_recorded_response(self):
        """Shape proven against a real response, not a hand-built one (rule 11).

        The synthesis lands at `output.content`, NOT at the top level and not where `/answer` puts
        it (`answer`) or where `/agent` does (`output.structured`) — three sibling endpoints, three
        different keys.
        """
        respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(200, json=_EXA_STRUCTURED))
        results, titles = ExaClient("k").search_detailed("shows like Severance")

        assert len(results) == 3  # the page snippets still come back alongside
        assert len(titles) == 31
        assert TitleCandidate(title="Lost", year=2004, media="show") in titles
        # Half the extraction carries no year, because the source article never printed one. The
        # recorded response has 15 of 31 — the resolver has to cope, so the parser must not drop them.
        assert sum(1 for t in titles if t.year is None) == 16
        assert TitleCandidate(title="From", year=None, media="show") in titles

    @respx.mock
    def test_sends_the_configured_search_type_and_a_schema(self):
        route = respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(200, json=_EXA_STRUCTURED))
        ExaClient("k", search_type="deep").search_detailed("q", num_results=10)

        body = json.loads(route.calls.last.request.content)
        assert body["type"] == "deep"
        assert body["numResults"] == 10
        assert body["outputSchema"]["properties"]["titles"]["type"] == "array"
        assert body["systemPrompt"]

    def test_an_unknown_search_type_falls_back_to_the_default(self):
        """A typo in the setting would otherwise be a 400 on every seed of every run, all night."""
        assert ExaClient("k", search_type="deep-litex")._search_type == DEFAULT_EXA_SEARCH_TYPE
        assert ExaClient("k", search_type="")._search_type == DEFAULT_EXA_SEARCH_TYPE

    def test_the_default_is_not_auto(self):
        """`auto` returned ZERO titles on a live run with 26k characters of page text in front of it,
        and 8-13 where `deep-lite` found 36-47. It is offered, but it must not be what people get."""
        assert DEFAULT_EXA_SEARCH_TYPE == "deep-lite"

    def test_the_schema_stays_at_three_fields(self):
        """A regression guard with a live cause: a fourth field came back empty every time and made Exa
        drop the year and media from the titles (see the note above `_EXA_TITLE_SCHEMA`), so a new field
        needs a live check first."""
        fields = _EXA_TITLE_SCHEMA["properties"]["titles"]["items"]["properties"]
        assert sorted(fields) == ["media", "title", "year"]

    @respx.mock
    def test_a_response_with_no_synthesis_still_returns_its_snippets(self):
        """Degrade, never fail: a mode that declines to synthesise (or a shape change at Exa) leaves
        the page text, and the caller falls back to the prose path that shipped before this."""
        respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(200, json=_RESULTS))
        results, titles = ExaClient("k").search_detailed("q")
        assert titles == []
        assert [r.title for r in results] == ["The 25 best sci-fi films of 2024", "What to watch next"]

    @respx.mock
    def test_plain_search_still_returns_only_snippets(self):
        """`search()` is the protocol both backends share; the extraction rides on the same request."""
        respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(200, json=_EXA_STRUCTURED))
        assert all(isinstance(r, SearchResult) for r in ExaClient("k").search("q"))

    def test_only_exa_advertises_extraction(self):
        """SearXNG is a metasearch proxy with no synthesis of its own — the source branches on this."""
        assert extracts_titles(ExaClient("k")) is True
        assert extracts_titles(SearxngClient(_SEARX)) is False


_SEARX = "http://searx.local:8080"


class TestSearxngClient:
    @respx.mock
    def test_search_asks_for_json_and_maps_content_to_text(self):
        """The real fixture's `content` snippet is what the RAG prompt reads — Exa calls it `text`."""
        route = respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=_FIXTURE))
        out = SearxngClient(_SEARX).search("shows like Severance", num_results=3)

        params = route.calls.last.request.url.params
        assert params["q"] == "shows like Severance"
        assert params["format"] == "json"  # without this SearXNG serves HTML, and parsing would explode
        assert params["categories"] == "general"
        # Free — measured against a real instance, identical yield with and without — and a
        # "what to watch next" row has no business surfacing adult results.
        assert params["safesearch"] == "1"

        expected = _FIXTURE["results"][:3]
        assert [r.title for r in out] == [r["title"] for r in expected]
        assert [r.url for r in out] == [r["url"] for r in expected]
        assert [r.text for r in out] == [r["content"] for r in expected]

    @respx.mock
    def test_search_truncates_to_num_results(self):
        """SearXNG has no result-count parameter — it returns a whole page, so WE slice it."""
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=_FIXTURE))
        assert len(_FIXTURE["results"]) > 2  # fixture must be able to prove truncation happened
        assert len(SearxngClient(_SEARX).search("q", num_results=2)) == 2

    @respx.mock
    def test_search_skips_results_with_no_title(self):
        body = {"results": [{"title": "", "url": "u", "content": "c"}, {"title": "Keep", "url": "u2", "content": "c2"}]}
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=body))
        assert SearxngClient(_SEARX).search("q") == [SearchResult(title="Keep", url="u2", text="c2")]

    @respx.mock
    def test_403_says_json_format_must_be_enabled(self):
        """A stock SearXNG serves `formats: [html]` and answers format=json with a bare HTML 403.

        Verified against a real container: the body carries no machine-readable hint, so the ONLY way
        an owner learns what to fix is us saying it.
        """
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(403, html="<h1>Forbidden</h1>"))
        with pytest.raises(RuntimeError, match=r"search\.formats"):
            SearxngClient(_SEARX).search("q")

    @respx.mock
    def test_403_message_never_leaks_the_url_or_credentials(self):
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(403, html="nope"))
        with pytest.raises(RuntimeError) as excinfo:
            SearxngClient(_SEARX, username="admin", password="hunter2").search("q")
        assert "hunter2" not in str(excinfo.value)
        assert "admin" not in str(excinfo.value)

    @respx.mock
    def test_an_html_answer_is_a_clear_error(self):
        """Any other web page answers 200 to the same address, and a JSON parse error says nothing."""
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, html="<h1>Welcome</h1>"))
        with pytest.raises(RuntimeError, match="other than SearXNG JSON") as excinfo:
            SearxngClient(_SEARX).search("q")
        assert _SEARX not in str(excinfo.value)

    @respx.mock
    def test_a_non_403_http_error_never_carries_the_url(self):
        """`raise_for_status()` embeds the full request URL, and that string reaches the API response
        and an `events` row. Pointing at the wrong host (verified live against a PMS, which answers
        400) would publish whatever the URL contains — see the userinfo test below."""
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(400, text="bad request"))
        with pytest.raises(RuntimeError) as excinfo:
            SearxngClient(_SEARX).search("q")
        assert "/search?" not in str(excinfo.value)
        assert "400" in str(excinfo.value)  # the owner still learns what happened

    @respx.mock
    def test_credentials_pasted_into_the_url_are_moved_out_of_it(self):
        """`http://user:pass@host:8080` is the obvious thing to paste for a password-protected
        instance. Left in the URL it would ride into every error string and log line, so it is moved
        to the auth header at construction and the stored URL is clean (rule 9)."""
        route = respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=_FIXTURE))
        client = SearxngClient("http://admin:hunter2@searx.local:8080")
        client.search("q")

        assert "hunter2" not in client._search_url
        assert route.calls.last.request.headers["Authorization"] == _basic("admin", "hunter2")
        assert str(route.calls.last.request.url).startswith(f"{_SEARX}/search?")

    @respx.mock
    def test_a_password_in_the_url_never_reaches_an_error_message(self):
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(500, text="boom"))
        with pytest.raises(RuntimeError) as excinfo:
            SearxngClient("http://admin:hunter2@searx.local:8080").search("q")
        assert "hunter2" not in str(excinfo.value)

    @respx.mock
    def test_explicit_credentials_win_over_any_in_the_url(self):
        route = respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=_FIXTURE))
        SearxngClient("http://old:stale@searx.local:8080", username="admin", password="new").search("q")
        assert route.calls.last.request.headers["Authorization"] == _basic("admin", "new")

    @respx.mock
    def test_search_returns_empty_when_engines_are_down(self):
        """One dead seed must not kill the whole source — other seeds still search (hence [] not raise)."""
        body = {"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"]]}
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=body))
        assert SearxngClient(_SEARX).search("q") == []

    @respx.mock
    def test_search_sends_basic_auth_when_credentials_are_set(self):
        route = respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=_FIXTURE))
        SearxngClient(_SEARX, username="admin", password="hunter2").search("q")
        assert route.calls.last.request.headers["Authorization"] == _basic("admin", "hunter2")

    @respx.mock
    def test_no_auth_header_without_credentials(self):
        route = respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=_FIXTURE))
        SearxngClient(_SEARX).search("q")
        assert "Authorization" not in route.calls.last.request.headers

    @respx.mock
    @pytest.mark.parametrize("base", [_SEARX, f"{_SEARX}/", f"{_SEARX}///"])
    def test_trailing_slashes_in_the_configured_url_are_tolerated(self, base):
        """Owners paste URLs with and without a trailing slash; `//search` 404s on some reverse proxies."""
        route = respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=_FIXTURE))
        SearxngClient(base).search("q")
        assert str(route.calls.last.request.url).startswith(f"{_SEARX}/search?")

    @respx.mock
    def test_a_subpath_deployment_keeps_its_prefix(self):
        """SearXNG behind a reverse proxy at `/searxng` is a normal deployment. Resolving "search"
        as a RELATIVE reference would replace the last segment and silently drop the prefix."""
        route = respx.get("http://proxy.local/searxng/search").mock(return_value=httpx.Response(200, json=_FIXTURE))
        SearxngClient("http://proxy.local/searxng").search("q")
        assert route.called

    @respx.mock
    def test_ping_reports_the_result_count(self):
        # Names the service, not "ok" — a Test button's answer should say WHICH thing responded, the
        # way the Plex and TMDB cards beside it do.
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=_FIXTURE))
        assert SearxngClient(_SEARX).ping() == f"SearXNG responded: {len(_FIXTURE['results'])} results"

    @respx.mock
    def test_ping_names_the_dead_engines_when_nothing_came_back(self):
        """`search` shrugs at an empty page; the Settings test button must NOT — it has to explain."""
        body = {"results": [], "unresponsive_engines": [["duckduckgo", "CAPTCHA"], ["brave", "too many requests"]]}
        respx.get(f"{_SEARX}/search").mock(return_value=httpx.Response(200, json=body))
        with pytest.raises(RuntimeError, match="duckduckgo"):
            SearxngClient(_SEARX).ping()

    @respx.mock
    def test_limiter_429_is_retried(self, monkeypatch):
        """SearXNG's bot limiter is ON by default and 429s API callers — a retry rides out the burst."""
        import shortlist.engine.clients.http_retry as http_retry

        monkeypatch.setattr(http_retry.time, "sleep", lambda *_: None)
        route = respx.get(f"{_SEARX}/search")
        route.side_effect = [httpx.Response(429), httpx.Response(200, json=_FIXTURE)]
        assert SearxngClient(_SEARX).search("q")
        assert len(route.calls) == 2

    def test_both_backends_ask_for_ten_results_for_different_reasons(self):
        """Ten each, and neither number is arbitrary.

        Exa used to ask for five because it bills per search and each result carried 800 characters
        of page text that had to fit a capped RAG prompt. Neither half holds now: Exa includes the
        first ten results in the base price (past ten bills $1/1k on top), a measured sweep found
        n=5, 10 and 20 all yielding the same range of usable titles, and the structured path sends a
        title list rather than prose so prompt size no longer rations the count. SearXNG returns a
        whole page regardless, so ten is simply how much of it we keep.
        """
        assert ExaClient("k").results_per_query == 10
        assert SearxngClient(_SEARX).results_per_query == 10


class TestExaTimeouts:
    def test_the_wait_matches_the_mode(self):
        """One timeout cannot serve every mode, and the deep ones need far longer than a serial
        measurement suggests. The first real 46-user run lost 13 of 21 searches to ReadTimeout at a
        45s ceiling: mainstream titles synthesise much more slowly than the prestige TV the original
        numbers came from ("Anyone But You" 35.6s, "Avatar: The Way of Water" 32.7s), and the run's
        own concurrency adds to it. Exa's CDN returns a 524 past ~100s, so 90s is the useful ceiling.
        """
        assert ExaClient("k", search_type="instant")._timeout < ExaClient("k", search_type="deep-lite")._timeout
        assert ExaClient("k", search_type="deep-lite")._timeout == ExaClient("k", search_type="deep")._timeout
        assert ExaClient("k", search_type="instant")._timeout >= 20

    def test_the_deep_modes_clear_the_slowest_real_response(self):
        """A regression guard with a number behind it: the slowest successful search observed on a
        real seed was 35.6s, and the run saw worse under load. A ceiling near that is how 13 of 21
        searches were lost, so it must stay comfortably clear of it — and under Exa's ~100s 524."""
        deep = ExaClient("k", search_type="deep-lite")._timeout
        assert 60 <= deep <= 100, deep

    def test_every_offered_mode_is_one_the_client_accepts(self):
        """The clamp makes a wrong mode SILENT, so nothing else would catch this.

        The Settings Test button hardcoded `search_type="fast"`. When `fast` was dropped for
        returning no titles, `ExaClient` clamped the unknown value to the DEFAULT — so every
        auto-test on the Settings page quietly ran `deep-lite` at 1.7x the price, and the only
        evidence was a log line. Found on a live provider check, not by any test.
        """
        for mode in EXA_SEARCH_TYPES:
            assert ExaClient("k", search_type=mode)._search_type == mode, mode
            assert mode in _EXA_TIMEOUTS, f"{mode} has no timeout, so building the client would raise"

    def test_instant_is_first_because_the_test_button_pings_whatever_is(self):
        """The Test button pings `EXA_SEARCH_TYPES[0]`, so this order is load-bearing, not cosmetic.

        Asserts the IDENTITY, not "the smallest timeout": `instant` and `auto` share a 30s ceiling,
        so a timeout comparison stays green if they swap — and `auto` measured the worst of every
        mode (2 picks where `instant` gave 7, at the same price).
        """
        assert EXA_SEARCH_TYPES[0] == "instant", EXA_SEARCH_TYPES

    def test_an_explicit_timeout_still_wins(self):
        assert ExaClient("k", search_type="deep", timeout=5.0)._timeout == 5.0


class TestKeenableClient:
    @respx.mock
    def test_without_a_key_it_posts_to_the_public_endpoint_with_a_title_header(self):
        public = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json=_KEENABLE))
        keyed = respx.post(KEENABLE_SEARCH_URL).mock(return_value=httpx.Response(200, json=_KEENABLE))
        KeenableClient().search("shows like Severance", num_results=3)

        assert len(public.calls) == 1 and len(keyed.calls) == 0
        request = public.calls.last.request
        assert request.headers["x-keenable-title"] == "Shortlist"  # the keyless path requires it
        assert "x-api-key" not in request.headers
        body = json.loads(request.content)
        assert body["query"] == "shows like Severance"
        assert body["max_results"] == 3
        assert body["snippet_max_length"] == 800  # Exa's text budget; the API accepts 180-10,000
        assert body["moderation"] == "moderate"  # SearXNG's safesearch=1 equivalent

    @respx.mock
    def test_with_a_key_it_posts_to_the_keyed_endpoint_and_the_key_rides_a_header(self):
        keyed = respx.post(KEENABLE_SEARCH_URL).mock(return_value=httpx.Response(200, json=_KEENABLE))
        public = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json=_KEENABLE))
        KeenableClient("kn-key-123").search("q")

        assert len(keyed.calls) == 1 and len(public.calls) == 0
        request = keyed.calls.last.request
        assert request.headers["x-api-key"] == "kn-key-123"
        assert "kn-key-123" not in str(request.url)  # never the URL (rule 9)
        assert "x-keenable-title" not in request.headers

    @respx.mock
    def test_a_blank_key_counts_as_no_key(self):
        public = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json=_KEENABLE))
        KeenableClient("   ").search("q")
        assert len(public.calls) == 1

    @respx.mock
    def test_search_maps_the_recorded_snippet_to_text_in_ranking_order(self):
        respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json=_KEENABLE))
        out = KeenableClient().search("shows like Severance", num_results=3)

        expected = _KEENABLE["results"]
        assert [r.title for r in out] == [r["title"] for r in expected]
        assert [r.url for r in out] == [r["url"] for r in expected]
        assert [r.text for r in out] == [r["snippet"] for r in expected]

    @respx.mock
    def test_search_never_returns_more_than_it_was_asked_for(self):
        respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json=_KEENABLE))
        assert len(_KEENABLE["results"]) > 2  # the recording must be able to prove the cap
        assert len(KeenableClient().search("q", num_results=2)) == 2

    @respx.mock
    def test_results_with_no_title_are_skipped_and_an_empty_page_is_not_an_error(self):
        body = {"results": [{"title": "", "url": "u", "snippet": "s"}, {"title": "Keep", "url": "u2", "snippet": "s2"}]}
        respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json=body))
        assert KeenableClient().search("q") == [SearchResult(title="Keep", url="u2", text="s2")]
        respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json={"results": []}))
        assert KeenableClient().search("q") == []

    @respx.mock
    @pytest.mark.parametrize("asked, sent", [(0, 1), (5, 5), (500, 50)])
    def test_max_results_stays_inside_the_range_the_api_accepts(self, asked, sent):
        route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json={"results": []}))
        KeenableClient().search("q", num_results=asked)
        assert json.loads(route.calls.last.request.content)["max_results"] == sent

    def test_it_returns_snippets_only_so_the_curator_reads_them(self):
        """No `search_detailed`: like SearXNG, a model has to turn the snippets into titles."""
        assert extracts_titles(KeenableClient()) is False

    @respx.mock
    def test_a_rejected_key_says_so_without_echoing_it(self):
        respx.post(KEENABLE_SEARCH_URL).mock(return_value=httpx.Response(401, json={"error": "Unauthorized"}))
        with pytest.raises(RuntimeError, match="rejected the API key") as excinfo:
            KeenableClient("kn-secret-key").search("q")
        assert "kn-secret-key" not in str(excinfo.value)

    @respx.mock
    def test_out_of_credits_is_translated_and_not_retried(self):
        route = respx.post(KEENABLE_SEARCH_URL).mock(
            return_value=httpx.Response(402, json={"code": "insufficient_credits"})
        )
        with pytest.raises(RuntimeError, match="out of credits"):
            KeenableClient("kn-key").search("q")
        assert len(route.calls) == 1  # the docs say stop on 402, don't retry

    @respx.mock
    def test_a_rate_limit_is_not_retried_and_names_the_per_ip_limit_for_the_keyless_path(self):
        route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(
            return_value=httpx.Response(429, headers={"Retry-After": "1"})
        )
        with pytest.raises(RuntimeError, match="limited per IP"):
            KeenableClient().search("q")
        assert len(route.calls) == 1

    @respx.mock
    def test_a_server_error_is_still_retried(self):
        route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(
            side_effect=[httpx.Response(503), httpx.Response(200, json=_KEENABLE)]
        )
        assert KeenableClient().search("q", num_results=3)
        assert len(route.calls) == 2

    @respx.mock
    def test_a_server_error_never_carries_the_url(self):
        respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(500, text="boom"))
        with pytest.raises(RuntimeError) as excinfo:
            KeenableClient().search("q")
        assert "/v1/search" not in str(excinfo.value)
        assert "500" in str(excinfo.value)

    @respx.mock
    def test_an_html_answer_is_a_clear_error(self):
        respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, html="<h1>captive portal</h1>"))
        with pytest.raises(RuntimeError, match="other than JSON"):
            KeenableClient().search("q")

    @respx.mock
    def test_ping_reports_which_path_answered(self):
        respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=httpx.Response(200, json=_KEENABLE))
        respx.post(KEENABLE_SEARCH_URL).mock(return_value=httpx.Response(200, json=_KEENABLE))
        assert KeenableClient().ping() == "Keenable works without a key (1,000 searches an hour per IP address)"
        assert KeenableClient("k").ping() == "Keenable key works"

    @respx.mock
    def test_ping_passes_when_moderation_leaves_no_results(self):
        respx.post(KEENABLE_SEARCH_URL).mock(return_value=httpx.Response(200, json={"results": []}))
        assert KeenableClient("k").ping() == "Keenable key works"

    @respx.mock
    def test_ping_surfaces_a_bad_key(self):
        respx.post(KEENABLE_SEARCH_URL).mock(return_value=httpx.Response(403))
        with pytest.raises(RuntimeError, match="rejected the API key"):
            KeenableClient("bad").ping()


def _hourly_cap(reset_in_s: float | None) -> httpx.Response:
    """The documented keyless hourly-cap 429, with its reset moved relative to now."""
    headers = dict(_KEENABLE_HOURLY_CAP["headers"])
    del headers["X-RateLimit-Reset"]
    if reset_in_s is not None:
        headers["X-RateLimit-Reset"] = (datetime.now(UTC) + timedelta(seconds=reset_in_s)).isoformat()
    return httpx.Response(429, headers=headers, json=_KEENABLE_HOURLY_CAP["body"])


class TestKeenableHourlyCap:
    """The keyless endpoint allows 1,000 searches an hour per IP. Once spent, every search fails until the
    reset, so retrying (Retry-After can be up to an hour) or asking again for the next seed only wastes the run.
    """

    @respx.mock
    def test_the_cap_is_not_retried_and_skips_every_later_search(self):
        route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=_hourly_cap(reset_in_s=1800))
        client = KeenableClient()
        with pytest.raises(RuntimeError, match="1,000 searches an hour"):
            client.search("q")
        with pytest.raises(RuntimeError, match="1,000 searches an hour"):
            client.search("next seed")
        assert len(route.calls) == 1

    @respx.mock
    def test_a_success_that_spends_the_last_search_skips_the_next_one(self):
        reset = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
        headers = {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset}
        route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(
            return_value=httpx.Response(200, headers=headers, json=_KEENABLE)
        )
        client = KeenableClient()
        assert client.search("q", num_results=3)
        with pytest.raises(RuntimeError, match="1,000 searches an hour"):
            client.search("next seed")
        assert len(route.calls) == 1

    @respx.mock
    def test_a_reset_already_past_sets_no_cap(self):
        route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=_hourly_cap(reset_in_s=-1))
        client = KeenableClient()
        with pytest.raises(RuntimeError, match="1,000 searches an hour"):
            client.search("q")
        with pytest.raises(RuntimeError):
            client.search("next seed")
        assert len(route.calls) == 2

    @respx.mock
    @pytest.mark.parametrize("reset_in_s, ends_after_s", [(1800, 1800), (5 * 3600, 3600)])
    def test_the_cap_ends_at_the_reset_time_and_never_holds_over_an_hour(self, monkeypatch, reset_in_s, ends_after_s):
        clock = [1000.0]
        # The module's clock only: `time.monotonic` itself is shared by the whole process.
        monkeypatch.setattr(search_mod, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(
            side_effect=[_hourly_cap(reset_in_s), httpx.Response(200, json=_KEENABLE)]
        )
        client = KeenableClient()
        with pytest.raises(RuntimeError, match="1,000 searches an hour"):
            client.search("q")
        clock[0] += ends_after_s - 60
        with pytest.raises(RuntimeError, match="1,000 searches an hour"):
            client.search("next seed")
        assert len(route.calls) == 1
        clock[0] += 120
        assert client.search("later seed", num_results=3)
        assert len(route.calls) == 2

    @respx.mock
    def test_with_no_reset_time_the_cap_still_holds(self):
        route = respx.post(KEENABLE_PUBLIC_SEARCH_URL).mock(return_value=_hourly_cap(reset_in_s=None))
        client = KeenableClient()
        with pytest.raises(RuntimeError):
            client.search("q")
        with pytest.raises(RuntimeError, match="1,000 searches an hour"):
            client.search("next seed")
        assert len(route.calls) == 1

    @respx.mock
    def test_a_keyed_rate_limit_never_skips_later_searches(self):
        """Keyed calls have no hourly cap, only a per-second one, so the next seed may go ahead."""
        route = respx.post(KEENABLE_SEARCH_URL).mock(
            return_value=httpx.Response(429, headers={"Retry-After": "1"}, json={"code": "rate_limit_per_second"})
        )
        client = KeenableClient("k")
        for _ in range(2):
            with pytest.raises(RuntimeError, match="rate limited"):
                client.search("q")
        assert len(route.calls) == 2


class TestANullResultsList:
    """`"results": null` is an empty page for every provider, never a TypeError that loses the search."""

    @respx.mock
    def test_exa_keeps_the_titles_it_extracted(self):
        payload = {"results": None, "output": {"content": {"titles": [{"title": "Silo", "media": "show"}]}}}
        respx.post(EXA_SEARCH_URL).mock(return_value=httpx.Response(200, json=payload))
        results, titles = ExaClient("k").search_detailed("q")
        assert results == []
        assert [t.title for t in titles] == ["Silo"]

    @respx.mock
    def test_searxng_search_reads_it_as_an_empty_page(self):
        respx.get("http://searx.test/search").mock(return_value=httpx.Response(200, json={"results": None}))
        assert SearxngClient("http://searx.test").search("q") == []

    @respx.mock
    def test_searxng_test_button_explains_it_like_any_empty_page(self):
        respx.get("http://searx.test/search").mock(return_value=httpx.Response(200, json={"results": None}))
        with pytest.raises(RuntimeError, match="no engine returned anything"):
            SearxngClient("http://searx.test").ping()


def test_only_a_non_default_exa_depth_is_cached_apart():
    """The default depth keeps the plain name, so titles cached before this are not bought again."""
    assert ExaClient("k").cache_identity == "exa"
    assert ExaClient("k", search_type="instant").cache_identity == "exa-instant"
    assert SearxngClient(_SEARX).cache_identity == "searxng"
    assert KeenableClient("").cache_identity == "keenable"
