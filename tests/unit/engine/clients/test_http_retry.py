"""The shared HTTP retry/backoff layer for the service clients."""

from __future__ import annotations

import errno
import sqlite3

import httpx
import pytest
from sqlalchemy.exc import OperationalError

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.http_retry import redact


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
    """The one table of credential shapes. `redact` guards events rows, API error details, the Logs view
    and the support report, so a miss is a token in someone's issue tracker."""

    @pytest.mark.parametrize(
        ("secret", "text"),
        [
            # Query parameters.
            ("abc123SECRET", "GET https://plex.tv/api/users?X-Plex-Token=abc123SECRET -> 200"),
            ("abc123SECRET", "GET http://pms:32400/library?api_key=abc123SECRET"),
            ("DEADBEEFsecret", "HTTPError for http://tautulli:8181/api/v2?apikey=DEADBEEFsecret&cmd=x"),
            ("deadbeef", "http://pms:32400/x?token=deadbeef"),
            # Labelled values.
            ("deadbeef", "api-key=deadbeef"),
            ("deadbeef", "secret=deadbeef"),
            ("deadbeef", "token: deadbeef"),
            ("deadbeef", "refused: key=deadbeef"),
            ("deadbeef", "client_secret=deadbeef&grant_type=refresh"),
            ("deadbeef", "POST /token access_token=deadbeef"),
            # Header form.
            ("abc123", "X-Plex-Token: abc123"),
            ("tok_SUPERSECRET", "headers {'X-Plex-Token': 'tok_SUPERSECRET'}"),
            ("SECRET", "{'X-Api-Key': 'SECRET'}"),
            ("bearer_tok_12345678", "Authorization: Bearer bearer_tok_12345678"),
            # HTTP Basic: the reverse-proxy credential a SearXNG connection can carry.
            ("YWRtaW46aHVudGVyMg==", "Authorization: Basic YWRtaW46aHVudGVyMg=="),
            # JSON/dict form.
            ("json_tok_value", 'payload {"token": "json_tok_value"}'),
            ("json_key_value", "payload {'apikey': 'json_key_value'}"),
            ("SECRETVALUE", '{"accessToken": "SECRETVALUE"}'),
            # Bare provider keys, in the real wire shapes, hyphens and all.
            ("sk-ant-api03-AAAABBBBCCCCDDDDEEEE", "curator key sk-ant-api03-AAAABBBBCCCCDDDDEEEE rejected"),
            (
                "sk-proj-AbCdEf0123456789GhIjKlMnOpQrStUvWxYz012345",
                "openai key sk-proj-AbCdEf0123456789GhIjKlMnOpQrStUvWxYz012345 rejected",
            ),
            (
                "sk-or-v1-0123456789abcdef0123456789abcdef",
                "openrouter rejected sk-or-v1-0123456789abcdef0123456789abcdef",
            ),
            ("AIzaSyA0123456789abcdefghijklmnop", "google key AIzaSyA0123456789abcdefghijklmnop rejected"),
            ("xai-0123456789abcdefghijklmnop", "xai key xai-0123456789abcdefghijklmnop rejected"),
            ("gsk_0123456789abcdefghijklmnop", "groq key gsk_0123456789abcdefghijklmnop rejected"),
            # Credentials inline in a URL, in whatever case the owner typed it.
            ("hunter2", "ConnectError for http://admin:hunter2@searx.local:8080/search"),
            ("Hunter2", "HTTPS://Admin:Hunter2@Searx.local/search"),
        ],
    )
    def test_every_known_credential_shape_is_stripped(self, secret: str, text: str):
        out = redact(text)
        assert secret not in out
        assert "REDACTED" in out

    def test_a_password_holding_an_at_sign_is_masked_up_to_the_host(self):
        assert redact("http://bob:p@ss@plex:32400/x") == "http://bob:REDACTED@plex:32400/x"

    def test_the_line_still_reads_sensibly_afterwards(self):
        """The secret is replaced, not the context."""
        raw = "GET https://plex.tv/api/users?X-Plex-Token=abc123SECRET&foo=1 -> 200"
        assert redact(raw) == "GET https://plex.tv/api/users?X-Plex-Token=REDACTED&foo=1 -> 200"

    @pytest.mark.parametrize(
        "text",
        [
            "ConnectTimeout: pms unreachable",
            "moviefan42: promotion skipped, a share filter was refused for account 12345",
            "no item with rating_key=123",
            "monkey: banana",
        ],
    )
    def test_ordinary_text_is_left_alone(self, text: str):
        assert redact(text) == text

    def test_an_exception_is_described_with_its_type_and_masked_text(self):
        error = RuntimeError("GET /x?X-Plex-Token=abc123SECRET failed")
        assert http_retry.describe_error(error) == "RuntimeError: GET /x?X-Plex-Token=REDACTED failed"

    @pytest.mark.parametrize(
        ("cause", "words"),
        [
            (sqlite3.OperationalError("database is locked"), "OperationalError: database is locked"),
            (sqlite3.OperationalError("database or disk is full"), http_retry.DISK_FULL),
        ],
    )
    def test_a_database_error_never_repeats_what_was_being_saved(self, cause, words):
        error = OperationalError("INSERT INTO run_users VALUES (?)", ("Fight Club",), cause)
        assert http_retry.describe_error(error) == words

    def test_a_file_that_does_not_fit_says_the_disk_is_full(self):
        assert http_retry.describe_error(OSError(errno.ENOSPC, "No space left on device")) == http_retry.DISK_FULL

    @pytest.mark.parametrize(
        ("text", "cleaned"),
        [
            ("http://tok3n@plex:32400/x", "http://REDACTED@plex:32400/x"),
            ("http://tok3n:@plex/x", "http://REDACTED@plex/x"),
            ("http://plex:32400/a@b", "http://plex:32400/a@b"),
            ("https://example.com?q=a@b", "https://example.com?q=a@b"),
        ],
    )
    def test_a_user_name_alone_in_an_address_is_masked_as_a_token(self, text: str, cleaned: str):
        assert redact(text) == cleaned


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
