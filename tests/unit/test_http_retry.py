"""The shared HTTP retry/backoff layer for the service clients."""

from __future__ import annotations

import httpx
import pytest

from shortlist.engine.clients import http_retry


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch):
    """Record backoff durations without actually waiting, so the retry tests run instantly."""
    waited: list[float] = []
    monkeypatch.setattr(http_retry.time, "sleep", waited.append)
    return waited


def _responder(monkeypatch, sequence):
    """Drive http_retry off a scripted sequence of results — each item is a Response or an Exception."""
    calls: list[str] = []

    def fake_request(method, url, **kwargs):
        calls.append(method)
        item = sequence[min(len(calls) - 1, len(sequence) - 1)]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(httpx, "request", fake_request)
    return calls


class TestGet:
    def test_retries_a_read_timeout_then_succeeds(self, monkeypatch, _no_real_sleep):
        calls = _responder(monkeypatch, [httpx.ReadTimeout("slow"), httpx.ReadTimeout("slow"), httpx.Response(200)])
        r = http_retry.get("http://svc/x", attempts=3)
        assert r.status_code == 200
        assert len(calls) == 3 and len(_no_real_sleep) == 2  # two backoffs before the win

    def test_gives_up_after_attempts_and_reraises(self, monkeypatch):
        calls = _responder(monkeypatch, [httpx.ConnectTimeout("down")])
        with pytest.raises(httpx.ConnectTimeout):
            http_retry.get("http://svc/x", attempts=3)
        assert len(calls) == 3

    def test_retries_429_and_honours_retry_after(self, monkeypatch, _no_real_sleep):
        _responder(monkeypatch, [httpx.Response(429, headers={"Retry-After": "2"}), httpx.Response(200)])
        r = http_retry.get("http://svc/x", attempts=3)
        assert r.status_code == 200
        assert _no_real_sleep == [2.0]  # the server's Retry-After, not the computed backoff

    def test_retries_a_500(self, monkeypatch, _no_real_sleep):
        calls = _responder(monkeypatch, [httpx.Response(503), httpx.Response(200)])
        assert http_retry.get("http://svc/x", attempts=3).status_code == 200
        assert len(calls) == 2

    def test_a_caller_can_keep_a_429_for_itself(self, monkeypatch):
        calls = _responder(monkeypatch, [httpx.Response(429), httpx.Response(200)])
        r = http_retry.get("http://svc/x", attempts=3, retry_status=http_retry.SERVER_ERROR_STATUS)
        assert r.status_code == 429 and len(calls) == 1

    def test_does_not_retry_a_404(self, monkeypatch):
        calls = _responder(monkeypatch, [httpx.Response(404), httpx.Response(200)])
        r = http_retry.get("http://svc/x", attempts=3)
        assert r.status_code == 404 and len(calls) == 1  # a 4xx (not 429) is a real answer, not transient


class TestWrite:
    def test_does_not_retry_a_read_timeout(self, monkeypatch):
        # A read timeout on a POST/PUT may mean the mutation already applied — retrying could double it.
        calls = _responder(monkeypatch, [httpx.ReadTimeout("maybe applied")])
        with pytest.raises(httpx.ReadTimeout):
            http_retry.request("POST", "http://svc/x", attempts=3)
        assert len(calls) == 1

    def test_retries_a_connect_error(self, monkeypatch, _no_real_sleep):
        # A connect error proves the request never reached the server, so re-sending is safe.
        calls = _responder(monkeypatch, [httpx.ConnectError("never sent"), httpx.Response(201)])
        assert http_retry.request("POST", "http://svc/x", attempts=3).status_code == 201
        assert len(calls) == 2

    def test_retries_a_429_but_not_a_500(self, monkeypatch, _no_real_sleep):
        calls_429 = _responder(monkeypatch, [httpx.Response(429), httpx.Response(200)])
        assert http_retry.request("PUT", "http://svc/x", attempts=3).status_code == 200
        assert len(calls_429) == 2
        # A 5xx on a write is NOT retried (the mutation may have applied server-side).
        calls_500 = _responder(monkeypatch, [httpx.Response(500), httpx.Response(200)])
        assert http_retry.request("PUT", "http://svc/x", attempts=3).status_code == 500
        assert len(calls_500) == 1


class TestAnAddressThatIsNotAUrl:
    """httpx raises InvalidURL, which is not an HTTPError, so it slipped past every client's handler."""

    @pytest.mark.parametrize(
        "send", [http_retry.get, lambda url: http_retry.request("POST", url)], ids=["get", "write"]
    )
    def test_it_is_an_http_error_that_never_repeats_the_address(self, send, _no_real_sleep):
        with pytest.raises(httpx.UnsupportedProtocol) as raised:
            send("http://radarr:78x8/api/v3/movie")
        assert "78x8" not in str(raised.value)
        assert _no_real_sleep == []


class TestRedact:
    def test_strips_a_plex_token_from_error_text(self):
        from shortlist.engine.clients.http_retry import redact

        raw = "HTTPError 401 for http://pms:32400/library?X-Plex-Token=abc123SECRETxyz&foo=1"
        out = redact(raw)
        assert "abc123SECRETxyz" not in out
        assert "X-Plex-Token=REDACTED" in out
        assert "foo=1" in out  # only the token is scrubbed

    def test_strips_service_api_keys_from_error_text(self):
        from shortlist.engine.clients.http_retry import redact

        # Tautulli/MDBList carry `apikey=` in the URL; TMDB carries `api_key=` — both must be scrubbed,
        # not just the Plex token, or a client that doesn't suppress raise_for_status could leak one.
        tautulli = redact("HTTPError for http://tautulli:8181/api/v2?apikey=DEADBEEFsecret&cmd=x")
        assert "DEADBEEFsecret" not in tautulli
        assert "apikey=REDACTED" in tautulli
        assert "cmd=x" in tautulli
        tmdb = redact("500 for https://api.themoviedb.org/3/movie/1?api_key=TMDBsecretKEY")
        assert "TMDBsecretKEY" not in tmdb
        assert "api_key=REDACTED" in tmdb

    def test_leaves_token_free_text_unchanged(self):
        from shortlist.engine.clients.http_retry import redact

        assert redact("ConnectTimeout: pms unreachable") == "ConnectTimeout: pms unreachable"

    @pytest.mark.parametrize(
        ("secret", "text"),
        [
            # Header form — not a query parameter, so the original `_SECRET_RE` alone missed it.
            ("abc123", "X-Plex-Token: abc123"),
            # JSON/dict form, single-quoted.
            ("SECRET", "{'X-Api-Key': 'SECRET'}"),
            # JSON form with a different credential field name.
            ("SECRETVALUE", '{"accessToken": "SECRETVALUE"}'),
            # HTTP Basic — the reverse-proxy credential a SearXNG connection can carry. The ladder
            # knew `Bearer` but not `Basic`, so a proxied instance's password probed through intact.
            ("YWRtaW46aHVudGVyMg==", "Authorization: Basic YWRtaW46aHVudGVyMg=="),
            # Credentials inline in a URL. The settings boundary now refuses this shape for
            # `searxng.url`, but redaction is the backstop for every OTHER path a URL can travel —
            # a client's exception text, a logged request line, an `events` row.
            ("hunter2", "ConnectError for http://admin:hunter2@searx.local:8080/search"),
            # Scheme/host case is whatever the owner typed — every sibling pattern uses re.I, and
            # this one silently did not, so an uppercased URL walked straight through.
            ("Hunter2", "HTTPS://Admin:Hunter2@Searx.local/search"),
        ],
    )
    def test_redacts_shapes_that_are_not_query_params(self, secret: str, text: str):
        """These probed unchanged before `_EXTRA_SECRETS` was merged in from `log_reader.scrub`
        — and `redact()` is what guards API 502 details and `events` rows (plex-safety rule 9), so it
        must be at least as strong as the log view's own redaction."""
        from shortlist.engine.clients.http_retry import redact

        out = redact(text)
        assert secret not in out
        assert "REDACTED" in out


class TestErrorText:
    """The one reader for a refusal body, shared by the Radarr/Sonarr and Overseerr clients."""

    def test_a_key_crossing_the_limit_is_redacted_whole(self):
        # Cut first, this leaves a stub too short for the pattern to recognise.
        key = "sk-ant-" + "A" * 40
        body = "x" * (http_retry.MAX_ERROR_TEXT - 12) + " " + key
        text = http_retry.error_text(httpx.Response(502, text=body))
        assert "sk-ant" not in text
        assert text.endswith("REDACTED")

    @pytest.mark.parametrize(
        "response",
        [
            pytest.param(httpx.Response(400, text="y" * 1000), id="text"),
            pytest.param(httpx.Response(400, json={"message": "y" * 1000}), id="object"),
            pytest.param(httpx.Response(400, json=[{"errorMessage": "y" * 1000}]), id="validation-list"),
        ],
    )
    def test_every_shape_is_cut_to_the_limit(self, response):
        assert http_retry.error_text(response) == "y" * http_retry.MAX_ERROR_TEXT

    @pytest.mark.parametrize(
        ("payload", "expected"),
        [
            ([{"errorMessage": "already added"}], "already added"),
            ([{"message": "no profile"}], "no profile"),
            ({"message": "quota spent"}, "quota spent"),
            ({"error": "x"}, "{'error': 'x'}"),
            ([], "[]"),
        ],
    )
    def test_reads_the_servers_own_message(self, payload, expected):
        assert http_retry.error_text(httpx.Response(400, json=payload)) == expected
