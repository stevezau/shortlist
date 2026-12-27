"""Shared `client` fixture for the API tests: real app via TestClient, tmp SQLite, forged owner session."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response

from shortlist.server import auth
from shortlist.server.api import sso
from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
from shortlist.server.db.models import Job, Server, User
from shortlist.server.services import jobs
from shortlist.server.services.setup import linked_server
from shortlist.server.settings_store import SettingsStore
from tests.seeded_install import OWNER_ACCOUNT_ID
from tests.shared_app import app_for

OWNER_ID = OWNER_ACCOUNT_ID


def _wait_for_idle_jobs(app, timeout_s: float = 60) -> None:
    """Let jobs queued after a run (watch sync, prune) finish: they write state a plan fingerprint covers."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with app.state.sessions() as session:
            busy = session.query(Job).filter(Job.status.in_(("queued", "running"))).count()
        if not busy:
            return
        time.sleep(0.1)
    raise AssertionError("background jobs still running")


def wait_for_drains(client: TestClient, timeout_s: float = 30) -> None:
    """Wait for the job drains a request started in the background: its response does not wait for them."""
    deadline = time.monotonic() + timeout_s
    while jobs._drain_lifecycle(client.app.state).tasks:
        if time.monotonic() > deadline:
            raise AssertionError("a job drain was still running")
        time.sleep(0.02)


def post_user_sync(client: TestClient) -> Response:
    """`POST /api/users/sync` once no job drain is in flight, so the request runs its job inline.

    The endpoint runs `sync.users` in the request only when the queue is free. A drain still running from earlier
    work (the share-filter pass the last sync queued starts its own drain) makes it answer `queued: true` and run
    the job a moment later, after the test has already looked.
    """
    wait_for_drains(client)
    return client.post("/api/users/sync")


def sync_users(client: TestClient) -> Response:
    """`post_user_sync`, failing unless the sync really ran: a test that goes on to assert that nothing happened
    would otherwise pass on a sync that failed, is still queued or was skipped."""
    response = post_user_sync(client)
    body = response.json()
    assert response.status_code == 200 and not body["queued"] and not body.get("skipped"), response.text
    return response


def store_plex_token(client: TestClient, token: str = "owner-token") -> None:
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("plex.token", token)


@pytest.fixture
def answering_pms(monkeypatch) -> Callable[[str | None], list[tuple[str, str, bool]]]:
    """Every PMS address answers as the given machine, or not at all when it is None.

    Returns the list each read is recorded in, as (address, token, follow_redirects).
    """

    def answer(machine_id: str | None) -> list[tuple[str, str, bool]]:
        asked: list[tuple[str, str, bool]] = []

        class Pms:
            def __init__(self, url: str, token: str, *, follow_redirects: bool = True, **_: object) -> None:
                if machine_id is None:
                    raise RuntimeError("no answer")
                asked.append((url, token, follow_redirects))
                self.machine_id = machine_id

        def identity(url: str) -> httpx.Response:
            if machine_id is None:
                raise RuntimeError("no answer")
            return httpx.Response(200, text=f'<MediaContainer machineIdentifier="{machine_id}"/>')

        monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient", Pms)
        monkeypatch.setattr(linked_server, "ask_identity", identity)
        return asked

    return answer


@pytest.fixture(autouse=True)
def _no_share_filter_waits(no_share_filter_waits) -> None:
    """Every run an integration test starts skips the share-filter waits (see tests/conftest.py)."""


@pytest.fixture(autouse=True)
def _fresh_rate_limits() -> Iterator[None]:
    """The sign-in limiters are process-wide and every TestClient is one address, so without this a test's
    sign-ins count against the next one's and it gets a 429."""

    def clear() -> None:
        # In place: test_auth_rate_limit.py asserts `_PIN_HITS` stays the same object.
        for hits in (auth._PIN_HITS, auth._PIN_ALL, auth._POLL_ALL, auth._TOKEN_FAILS, sso._REDEEMED):
            hits.clear()

    clear()
    yield
    clear()


# plex.tv `GET /api/v2/user` — the same payload the PIN login (auth.py) and the wizard's capability
# probe already read from a live server; `thumb` is the one key the user sync adds on top.
OWNER_JSON = {
    "id": OWNER_ID,
    "uuid": "abc123",
    "username": "steve",
    "title": "Steve",
    "email": "steve@example.com",
    "thumb": "https://plex.tv/users/abc/avatar",
    "subscription": {"active": True},
}


def link_server(app: FastAPI) -> None:
    """Link a Plex server owned by `OWNER_ID`, which is what turns the owner checks on."""
    with app.state.sessions() as session:
        session.add(Server(machine_id="m1", url="http://pms:32400", owner_account_id=OWNER_ID))
        session.commit()


@pytest.fixture
def client(tmp_path: Path):
    """The default `client` fixture (requests_support.py adds queued titles to it): a real app + TestClient,
    a linked server (so owner checks are active), and two pre-seeded users (sarah, mike)."""
    app = app_for(tmp_path)
    with TestClient(app) as test_client:
        link_server(app)
        with app.state.sessions() as session:
            session.add(User(plex_account_id=555000100, username="sarah", slug="sarah", enabled=True))
            session.add(User(plex_account_id=555000200, username="mike", slug="mike"))
            session.commit()
        cookie = session_serializer(app.state.session_secret).dumps({"account_id": OWNER_ID, "username": "owner"})
        test_client.cookies.set(SESSION_COOKIE, cookie)
        test_client.headers[CSRF_HEADER] = "1"
        yield test_client
