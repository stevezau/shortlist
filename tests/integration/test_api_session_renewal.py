"""`GET /api/auth/session` renews the owner's sign-in while they use the app, up to a fixed limit."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shortlist.server.auth import (
    SESSION_COOKIE,
    SESSION_MAX_AGE_S,
    SESSION_RENEW_AFTER_S,
    SESSION_RENEW_FOR_S,
    session_serializer,
)
from tests.integration.conftest import OWNER_ID

DAY = 24 * 3600


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A wall clock the test moves by hand. Cookie signing and expiry both read `time.time`."""
    moved = SimpleNamespace(now=time.time())
    monkeypatch.setattr(time, "time", lambda: moved.now)
    return moved


def _sign_in(client: TestClient, account_id: int = OWNER_ID) -> str:
    """Hold a cookie signed at the current clock, as if this browser had just signed in."""
    payload = {"account_id": account_id, "username": "owner"}
    cookie = session_serializer(client.app.state.session_secret).dumps(payload)
    _hold(client, cookie)
    return cookie


def _hold(client: TestClient, cookie: str) -> None:
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, cookie)


def _renewed(response) -> str | None:
    return response.cookies.get(SESSION_COOKIE)


class TestASignInIsRenewedWhileItIsUsed:
    def test_opening_the_app_after_a_day_restarts_the_fourteen_days(self, client: TestClient, clock):
        old = _sign_in(client)

        clock.now += 10 * DAY
        renewed = _renewed(client.get("/api/auth/session"))
        assert renewed and renewed != old

        # Day 20: past the first cookie's 14 days, inside the renewed one's.
        clock.now += 10 * DAY
        _hold(client, old)
        assert client.get("/api/settings").status_code == 401
        _hold(client, renewed)
        assert client.get("/api/settings").status_code == 200

    def test_the_renewed_cookie_is_as_locked_down_as_the_first(self, client: TestClient, clock):
        _sign_in(client)
        clock.now += 2 * DAY

        response = client.get("/api/auth/session")

        attributes = response.headers["set-cookie"].lower()
        assert f"max-age={SESSION_MAX_AGE_S}" in attributes
        assert "httponly" in attributes
        assert "samesite=lax" in attributes
        assert "path=/" in attributes
        # A shared cache that stored this response would hand out the owner's cookie.
        assert response.headers["cache-control"] == "no-store"

    def test_a_cookie_less_than_a_day_old_is_left_alone(self, client: TestClient, clock):
        _sign_in(client)
        clock.now += SESSION_RENEW_AFTER_S - 60

        assert _renewed(client.get("/api/auth/session")) is None

    def test_two_weeks_away_still_signs_you_out(self, client: TestClient, clock):
        _sign_in(client)
        clock.now += SESSION_MAX_AGE_S + 60

        response = client.get("/api/auth/session")

        assert response.json()["authenticated"] is False
        assert _renewed(response) is None

    def test_the_renewal_date_is_not_in_the_answer(self, client: TestClient, clock):
        _sign_in(client)
        clock.now += 2 * DAY
        _hold(client, _renewed(client.get("/api/auth/session")))

        assert client.get("/api/auth/session").json() == {
            "authenticated": True,
            "login_required": True,
            "account_id": OWNER_ID,
            "username": "owner",
            "via": None,
            "sso_name": None,
        }


class TestRenewalEnds:
    def test_a_copied_cookie_cannot_be_kept_alive_for_ever(self, client: TestClient, clock):
        """Signing out only clears the browser's own copy, so the limit is what ends a stolen one."""
        _sign_in(client)
        start = clock.now

        while clock.now - start < 400 * DAY:
            clock.now += 5 * DAY
            response = client.get("/api/auth/session")
            if not response.json()["authenticated"]:
                break
            if renewed := _renewed(response):
                _hold(client, renewed)

        lasted = clock.now - start
        assert SESSION_RENEW_FOR_S < lasted <= SESSION_RENEW_FOR_S + SESSION_MAX_AGE_S + 5 * DAY

    def test_each_renewal_keeps_the_date_of_the_sign_in(self, client: TestClient, clock):
        """If a renewal counted from itself, the limit would never arrive."""
        _sign_in(client)
        signed_in = int(clock.now)
        clock.now += 3 * DAY

        first = _renewed(client.get("/api/auth/session"))
        _hold(client, first)
        clock.now += 3 * DAY
        second = _renewed(client.get("/api/auth/session"))

        reader = session_serializer(client.app.state.session_secret)
        assert reader.loads(first)["signed_in_at"] == signed_in
        assert reader.loads(second)["signed_in_at"] == signed_in


class TestOnlyTheOwnersOwnCookieIsRenewed:
    def test_another_account_is_not_renewed(self, client: TestClient, clock):
        _sign_in(client, account_id=OWNER_ID + 1)
        clock.now += 2 * DAY

        assert _renewed(client.get("/api/auth/session")) is None

    def test_a_tampered_cookie_is_not_renewed(self, client: TestClient, clock):
        cookie = _sign_in(client)
        clock.now += 2 * DAY
        _hold(client, cookie[:-4] + ("AAAA" if not cookie.endswith("AAAA") else "BBBB"))

        response = client.get("/api/auth/session")

        assert response.json()["authenticated"] is False
        assert _renewed(response) is None

    def test_an_api_token_earns_no_cookie(self, client: TestClient, clock):
        token = client.post("/api/system/api-token").json()["token"]
        client.cookies.clear()

        response = client.get("/api/auth/session", headers={"Authorization": f"Bearer {token}"})

        assert response.json()["authenticated"] is False
        assert _renewed(response) is None

    def test_signing_out_still_clears_the_cookie(self, client: TestClient, clock):
        _sign_in(client)
        clock.now += 2 * DAY

        response = client.post("/api/auth/logout")

        assert 'shortlist_session=""' in response.headers["set-cookie"]
