"""Boot the real app and drive the auth gates over HTTP, on an instance with no server linked yet:
empty, or seeded with a secret. The linked (claimed) state is booted in `test_api_auth_setup.py`.

Unit-level auth tests fake `app.state`; these boot `create_app` so the wiring — which state each
router is in, whether a seeded secret counts, whether the token ever leaves — is exercised for
real. It is the layer that would have caught the seeded-Tautulli hole.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import respx
from starlette.testclient import TestClient

from shortlist.engine.clients.plextv import PLEXTV
from shortlist.server import auth
from shortlist.server.auth import CSRF_HEADER
from shortlist.server.db.models import Server
from shortlist.server.main import (
    _AccessNoiseFilter,
    _instance_secret,
    _recover_from_previous_process,
)
from shortlist.server.rate_limit import SlidingWindow
from shortlist.server.services import jobs
from shortlist.server.services.setup import server_link
from shortlist.server.settings_store import SettingsStore
from tests.log_support import captured_messages
from tests.shared_app import app_for


@contextmanager
def _booted(config_dir: Path, **env: str) -> Iterator[TestClient]:
    """A booted app with `env` seeded on first boot (the ENV_SEEDS path)."""
    with pytest.MonkeyPatch.context() as monkeypatch:
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        with TestClient(app_for(config_dir)) as client:
            yield client


class TestASeededTautulliKeyClosesTheGate:
    """`holds_secrets` once counted only the Plex token, so an instance seeded
    with just a Tautulli key booted 'empty' — and its owner-only routes opened to anonymous
    callers, one of whom could POST /settings/test/tautulli and have the key mailed to their host.
    """

    def test_an_instance_seeded_with_only_a_tautulli_key_demands_a_login(self, tmp_path: Path):
        with _booted(tmp_path, TAUTULLI_URL="http://taut", TAUTULLI_APIKEY="secret-key") as client:
            session = client.get("/api/auth/session").json()
            assert session["login_required"] is True, "a seeded secret must require a sign-in"

    def test_the_settings_routes_are_owner_only_even_before_a_server_is_linked(self, tmp_path: Path):
        with _booted(tmp_path, TAUTULLI_URL="http://taut", TAUTULLI_APIKEY="secret-key") as client:
            # No session: the connection-test endpoint that would exfiltrate the key is refused
            # outright — settings is never open, claimed or not.
            r = client.post("/api/settings/test/tautulli", headers={CSRF_HEADER: "1"})
            assert r.status_code == 401, r.text


class TestALostSecretKeyKeepsTheGateClosed:
    def test_an_unreadable_seeded_secret_still_demands_a_login(self, tmp_path: Path):
        """A restore without secret.key leaves credentials nothing can decrypt. That must not be a 500, and
        it must not read as "nothing to protect"."""
        with _booted(tmp_path, TAUTULLI_APIKEY="secret-key"):
            pass
        (tmp_path / "secret.key").unlink()
        with _booted(tmp_path) as client:
            session = client.get("/api/auth/session")

            assert session.status_code == 200, session.text
            assert session.json()["login_required"] is True


def _lose_the_key_of_a_seeded_plex_token(config_dir: Path) -> None:
    with _booted(config_dir, PLEX_TOKEN="seeded-token"):
        pass
    (config_dir / "secret.key").unlink()


def _sign_in(client: TestClient, router: respx.MockRouter, *, account_id: int) -> httpx.Response:
    """Sign in as `account_id`, who owns server m1. The seeded token belongs to account 42."""

    def whose(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"id": 42 if request.headers["X-Plex-Token"] == "seeded-token" else account_id})

    owned = [{"clientIdentifier": "m1", "provides": "server", "owned": True}]
    router.post(f"{PLEXTV}/api/v2/pins").mock(return_value=httpx.Response(201, json={"id": 7, "code": "c"}))
    router.get(f"{PLEXTV}/api/v2/pins/7").mock(return_value=httpx.Response(200, json={"authToken": "signed-in-token"}))
    router.get(f"{PLEXTV}/api/v2/user").mock(side_effect=whose)
    router.get(f"{PLEXTV}/api/v2/resources").mock(return_value=httpx.Response(200, json=owned))
    assert client.post("/api/auth/pin", headers={CSRF_HEADER: "1"}).status_code == 200
    return client.get("/api/auth/pin/7")


class TestALostSecretKeyBeforeAServerIsLinked:
    def test_nobody_can_claim_it_when_plex_token_is_not_set(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.delenv("PLEX_TOKEN", raising=False)
        _lose_the_key_of_a_seeded_plex_token(tmp_path)

        with _booted(tmp_path) as client, respx.mock(assert_all_called=False) as router:
            poll = _sign_in(client, router, account_id=999)

            assert poll.status_code == 409, poll.text
            assert "can't be read" in poll.json()["detail"]
            assert "PLEX_TOKEN" in poll.json()["detail"]
            assert client.get("/api/auth/session").json()["authenticated"] is False

    def test_plex_token_still_set_refuses_another_account(self, tmp_path: Path):
        _lose_the_key_of_a_seeded_plex_token(tmp_path)

        with _booted(tmp_path, PLEX_TOKEN="seeded-token") as client, respx.mock(assert_all_called=False) as router:
            poll = _sign_in(client, router, account_id=999)

            assert poll.status_code == 403, poll.text
            assert client.get("/api/auth/session").json()["authenticated"] is False

    def test_plex_token_still_set_lets_its_account_sign_in_and_link(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        _lose_the_key_of_a_seeded_plex_token(tmp_path)
        monkeypatch.setattr(server_link, "read_machine_id", lambda *args, **kwargs: "m1")

        with _booted(tmp_path, PLEX_TOKEN="seeded-token") as client, respx.mock(assert_all_called=False) as router:
            assert _sign_in(client, router, account_id=42).status_code == 200
            link = client.post(
                "/api/setup/link",
                json={"plex_url": "http://pms:32400", "machine_id": "m1", "owner_account_id": 42},
                headers={CSRF_HEADER: "1"},
            )

            assert link.status_code == 200, link.text
            state = client.app.state
            assert state.owner_account_id() == 42
            with state.sessions() as session:
                assert SettingsStore(session, state.secrets).get("plex.token") == "signed-in-token"


class TestATrulyEmptyInstanceOpensTheWizard:
    def test_no_secret_no_server_means_no_login_required(self, tmp_path: Path):
        with _booted(tmp_path) as client:
            assert client.get("/api/auth/session").json()["login_required"] is False
            # ...the wizard RENDERS without a session: GET /state is open.
            assert client.get("/api/setup/state").status_code == 200
            # ...but WRITING progress needs one (nothing worth saving happens before connect), and
            # settings is never open.
            assert client.put("/api/setup/state", json={"step": 3}, headers={CSRF_HEADER: "1"}).status_code == 401
            assert client.get("/api/settings").status_code == 401


class TestAccessNoiseFilter:
    @staticmethod
    def _logged(path: str, status: int = 200) -> bool:
        """Whether the filter lets a request through, given the record uvicorn builds for it."""
        record = logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            "",
            0,
            '%s - "%s %s HTTP/%s" %d',
            ("127.0.0.1:5959", "GET", path, "1.1", status),
            None,
        )
        return _AccessNoiseFilter().filter(record)

    @pytest.mark.parametrize("prefix", ["", "/shortlist"])
    @pytest.mark.parametrize("path", ["/api/system/health", "/api/events", "/api/events?since=4"])
    def test_drops_the_healthcheck_and_the_event_stream(self, prefix: str, path: str):
        assert self._logged(prefix + path) is False

    @pytest.mark.parametrize(
        "path",
        ["/api/runs", "/api/events/log?limit=5", "/api/settings?x=/api/events", "/api/settings?x=/api/system/health"],
    )
    def test_keeps_every_other_request_even_one_that_names_a_noisy_path(self, path: str):
        assert self._logged(path) is True

    @pytest.mark.parametrize(("path", "status"), [("/api/events", 401), ("/api/system/health", 503)])
    def test_keeps_a_noisy_route_that_failed(self, path: str, status: int):
        assert self._logged(path, status) is True

    def test_lets_through_a_record_that_is_not_uvicorns_access_line(self):
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "GET /api/events", None, None)

        assert _AccessNoiseFilter().filter(record) is True


class TestTheSigningSecretFile:
    def test_a_regenerated_secret_is_readable_by_the_owner_only(self, tmp_path: Path):
        """The mode given to `os.open` applies only to a new file, so a short world-readable one kept its mode."""
        secret_file = tmp_path / "session.secret"
        secret_file.touch()
        secret_file.chmod(0o644)

        secret = _instance_secret(tmp_path, "session.secret")

        assert secret_file.read_text() == secret
        assert len(secret) >= 32
        assert stat.S_IMODE(secret_file.stat().st_mode) == 0o600

    def test_a_write_that_dies_leaves_the_old_file_and_nothing_half_written(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        secret_file = tmp_path / "session.secret"
        secret_file.write_text("short")

        def disk_full(fd: int) -> None:
            raise OSError("no space left on device")

        monkeypatch.setattr(os, "fsync", disk_full)

        with pytest.raises(OSError, match="no space"):
            _instance_secret(tmp_path, "session.secret")

        assert secret_file.read_text() == "short"
        assert list(tmp_path.glob("*.partial")) == []


class TestANonAsciiApiToken:
    def test_it_is_refused_like_any_wrong_token(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        """`hmac.compare_digest` raises on non-ASCII text, which made this a 500 that skipped the limiter."""
        with _booted(tmp_path) as client:
            with client.app.state.sessions() as session:
                session.add(Server(url="http://plex", machine_id="m", owner_account_id=1))
                SettingsStore(session, client.app.state.secrets).set(auth.API_TOKEN_KEY, "shl_the-real-token")
                session.commit()
            failures = SlidingWindow(auth._TOKEN_MAX_FAILS, auth._TOKEN_WINDOW_S)
            monkeypatch.setattr(auth, "_TOKEN_FAILS", failures)

            response = client.get("/api/settings", headers={"Authorization": "Bearer é".encode("latin-1")})

            assert response.status_code == 401, response.text
            assert len(failures) == 1


class TestTheConsistencyPassAfterACrash:
    def test_a_failure_to_queue_it_is_logged_and_the_boot_carries_on(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        def refuse(*args: object, **kwargs: object) -> None:
            raise RuntimeError("database is locked")

        with _booted(tmp_path) as client:
            monkeypatch.setattr(jobs, "enqueue", refuse)
            with captured_messages("DEBUG", format="{level} {message}") as lines:
                _recover_from_previous_process(client.app.state.sessions, [SimpleNamespace(id=1)], [], restored=True)

            assert any(line.startswith("ERROR") and "was not queued" in line for line in lines), lines
            assert not any("queued a privacy sync" in line for line in lines), lines
