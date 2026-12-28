"""Single sign-on end to end: the real app, a real provider on loopback, and every way a sign-in is refused."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from shortlist.server import auth
from shortlist.server.api import sso
from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, SESSION_RENEW_AFTER_S, session_serializer
from shortlist.server.db.models import Server, Setting
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore
from tests.fakes.fake_oidc import CLIENT_ID, CLIENT_SECRET, FakeOidc
from tests.integration.conftest import OWNER_ID, link_server
from tests.integration.sso_support import (  # noqa: F401
    CONNECT,
    CONNECTED,
    LOGIN,
    SETTINGS,
    _configure,
    _connect,
    _connected,
    _details,
    _events,
    _follow,
    _visit_provider,
    provider,
)
from tests.log_support import captured_messages
from tests.shared_app import app_for

FLOW_COOKIE = "shortlist_sso"
NOT_CONNECTED = "/settings/system?sso=failed#single-sign-on"
FAILED = "/login?sso=failed"
REFUSED = "/login?sso=refused"


def _login(client: TestClient):
    """A sign-in from a browser with no cookies at all."""
    client.cookies.clear()
    return _follow(client, _visit_provider(client.post(LOGIN)))


def _hold(client: TestClient, cookie: str) -> None:
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, cookie)


def _plex_session(client: TestClient) -> None:
    payload = {"account_id": OWNER_ID, "username": "owner"}
    _hold(client, session_serializer(client.app.state.session_secret).dumps(payload))


def _sso_session(client: TestClient, provider: FakeOidc) -> str:
    """Connect, then sign in through the provider. Leaves the client holding only that session."""
    _connected(client, provider)
    cookie = _login(client).cookies[SESSION_COOKIE]
    _hold(client, cookie)
    return cookie


class TestSettings:
    def test_saving_reports_everything_but_the_secret(self, client: TestClient, provider: FakeOidc):
        saved = _configure(client, provider)

        assert saved == {
            "name": "Authentik",
            "issuer": provider.issuer,
            "client_id": CLIENT_ID,
            "has_secret": True,
            "callback_url": "http://testserver/api/auth/sso/callback",
            "connected_as": None,
        }
        assert client.get(SETTINGS).json() == saved
        assert [event["actor"]["via"] for event in _events(client, "sso.settings")] == ["browser"]

    def test_each_save_records_what_changed_without_the_secret(self, client: TestClient, provider: FakeOidc):
        _configure(client, provider)
        _configure(client, provider, client_secret="")
        _configure(client, provider, client_id="another-app", client_secret="another-secret")

        events = _events(client, "sso.settings")

        saved = {"issuer": provider.issuer, "client_id": CLIENT_ID}
        assert [(e["before"], e["after"], e["secret_changed"]) for e in events] == [
            ({"issuer": "", "client_id": ""}, saved, True),
            (saved, saved, False),
            (saved, {**saved, "client_id": "another-app"}, True),
        ]
        assert CLIENT_SECRET not in str(events) and "another-secret" not in str(events)

    def test_the_secret_is_encrypted_and_absent_from_the_general_settings(self, client: TestClient, provider: FakeOidc):
        _configure(client, provider)

        with client.app.state.sessions() as session:
            assert CLIENT_SECRET not in str(session.get(Setting, "sso.client_secret").value)
        general = client.get("/api/settings").json()
        assert not [key for key in general if key.startswith("sso.")]

    def test_the_general_settings_route_cannot_write_a_connection(self, client: TestClient):
        for key in ("sso.issuer", "sso.connection", "sso.client_secret"):
            assert client.put("/api/settings", json={"values": {key: "x"}}).status_code == 422

    def test_a_blank_secret_keeps_the_stored_one(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)

        saved = _configure(client, provider, client_secret="", name="Home")

        assert saved["has_secret"] and saved["connected_as"] == "steve"
        assert _login(client).headers["location"] == "/"

    def test_a_changed_secret_disconnects_until_the_account_is_connected_again(
        self, client: TestClient, provider: FakeOidc
    ):
        _connected(client, provider)

        saved = _configure(client, provider, client_secret="a-mistyped-secret")

        assert saved["connected_as"] is None
        client.cookies.clear()
        assert client.post(LOGIN).status_code == 404

    def test_reconnecting_after_a_changed_secret_connects_again(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        _configure(client, provider, client_secret="a-mistyped-secret")

        assert _configure(client, provider)["connected_as"] is None
        _connect(client, provider)

        assert client.get(SETTINGS).json()["connected_as"] == "steve"

    def test_saving_the_same_secret_stays_connected(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)

        assert _configure(client, provider)["connected_as"] == "steve"

    def test_a_new_provider_address_never_gets_the_old_providers_secret(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        with FakeOidc() as other:
            response = client.put(SETTINGS, json=_details(other, client_secret=""))

        assert response.status_code == 422
        assert "client secret" in response.json()["detail"]
        assert client.get(SETTINGS).json()["issuer"] == provider.issuer

    @pytest.mark.parametrize("missing", ["issuer", "client_id", "client_secret"])
    def test_a_first_save_needs_every_detail(self, client: TestClient, provider: FakeOidc, missing: str):
        assert client.put(SETTINGS, json=_details(provider, **{missing: "  "})).status_code == 422
        assert client.get(SETTINGS).json()["has_secret"] is False

    def test_a_provider_that_fails_discovery_is_not_saved(self, client: TestClient, provider: FakeOidc):
        provider.metadata = {"id_token_signing_alg_values_supported": ["HS256"]}

        response = client.put(SETTINGS, json=_details(provider))

        assert response.status_code == 422
        assert "Choose a signing key" in response.json()["detail"]
        assert client.get(SETTINGS).json()["issuer"] == ""

    def test_a_save_that_lands_during_another_never_mixes_their_secrets(self, client: TestClient, provider: FakeOidc):
        """A blank secret means the one stored for this address, which must still be true when the save is written."""
        _configure(client, provider)
        with FakeOidc() as other, client.app.state.sessions() as session:

            def the_other_save() -> None:
                store = SettingsStore(session, client.app.state.secrets)
                store.set("sso.issuer", other.issuer)
                store.set("sso.client_secret", "the-other-providers-secret")

            provider.during["/application/o/shortlist/.well-known/openid-configuration"] = the_other_save

            assert client.put(SETTINGS, json=_details(provider, client_secret="")).status_code == 422
            assert client.get(SETTINGS).json()["issuer"] == other.issuer

    def test_a_secret_that_cannot_be_read_counts_as_missing(self, client: TestClient, provider: FakeOidc, tmp_path):
        """After `/config/secret.key` is replaced, the card is where the owner has to enter the secret again."""
        _connected(client, provider)
        elsewhere = tmp_path / "another-install"
        elsewhere.mkdir()
        with client.app.state.sessions() as session:
            session.get(Setting, "sso.client_secret").value = {"v": SecretBox(elsewhere).encrypt(CLIENT_SECRET)}
            session.commit()

        assert client.get(SETTINGS).json()["has_secret"] is False
        assert client.put(SETTINGS, json=_details(provider, client_secret="")).status_code == 422
        assert client.post(LOGIN).status_code == 404
        _configure(client, provider)
        assert _login(client).headers["location"] == "/"

    def test_connecting_before_the_provider_is_saved_is_refused(self, client: TestClient):
        assert client.post(CONNECT).status_code == 409


class TestWhoMayChangeIt:
    def test_the_api_token_is_refused(self, client: TestClient, provider: FakeOidc):
        _configure(client, provider)
        token = client.post("/api/system/api-token").json()["token"]
        client.cookies.clear()
        bearer = {"Authorization": f"Bearer {token}"}

        assert client.get(SETTINGS, headers=bearer).status_code == 403
        assert client.put(SETTINGS, headers=bearer, json=_details(provider)).status_code == 403
        assert client.post(CONNECT, headers=bearer).status_code == 403
        assert client.delete(CONNECT, headers=bearer).status_code == 403

    def test_a_single_sign_on_session_may_read_and_disconnect_but_not_change(
        self, client: TestClient, provider: FakeOidc
    ):
        _sso_session(client, provider)

        assert client.get(SETTINGS).status_code == 200
        for response in (client.put(SETTINGS, json=_details(provider)), client.post(CONNECT)):
            assert response.status_code == 403
            assert response.json()["detail"] == "Sign in with Plex to change single sign-on."
        assert client.delete(CONNECT).status_code == 200

    def test_nobody_signed_out_reaches_it(self, client: TestClient, provider: FakeOidc):
        client.cookies.clear()

        assert client.get(SETTINGS).status_code == 401
        assert client.put(SETTINGS, json=_details(provider)).status_code == 401
        assert client.post(CONNECT).status_code == 401
        assert client.delete(CONNECT).status_code == 401

    def test_every_change_needs_the_csrf_header(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        del client.headers[CSRF_HEADER]

        assert client.put(SETTINGS, json=_details(provider)).status_code == 403
        assert client.post(CONNECT).status_code == 403
        assert client.delete(CONNECT).status_code == 403
        assert client.post(LOGIN).status_code == 403


class TestConnectAndSignIn:
    def test_connect_then_sign_in(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        assert client.get(SETTINGS).json()["connected_as"] == "steve"
        assert _events(client, "sso.connect")

        response = _login(client)

        assert response.headers["location"] == "/"
        payload = session_serializer(client.app.state.session_secret).loads(response.cookies[SESSION_COOKIE])
        assert payload == {
            "account_id": OWNER_ID,
            "username": "steve",
            "via": "oidc",
            "connection": client.app.state.sso_connection().id,
        }
        _hold(client, response.cookies[SESSION_COOKIE])
        assert client.get("/api/settings").status_code == 200
        assert client.get("/api/auth/session").json() == {
            "authenticated": True,
            "login_required": True,
            "account_id": OWNER_ID,
            "username": "steve",
            "via": "oidc",
            "sso_name": "Authentik",
        }

    def test_the_login_page_learns_the_button_name_only_once_connected(self, client: TestClient, provider: FakeOidc):
        _configure(client, provider, name="")
        client.cookies.clear()
        assert client.get("/api/auth/session").json()["sso_name"] is None
        assert client.post(LOGIN).status_code == 404

        _plex_session(client)
        _connect(client, provider)
        client.cookies.clear()

        assert client.get("/api/auth/session").json()["sso_name"] == "SSO"

    def test_the_flow_cookie_is_locked_down_and_deleted_by_the_callback(self, client: TestClient, provider: FakeOidc):
        _configure(client, provider)

        start = client.post(CONNECT)
        set_cookie = start.headers["set-cookie"].lower()
        assert set_cookie.startswith(f"{FLOW_COOKIE}=")
        for attribute in ("httponly", "samesite=lax", "max-age=600", "path=/api/auth/sso"):
            assert attribute in set_cookie
        assert "secure" not in set_cookie

        done = _follow(client, _visit_provider(start))
        cleared = done.headers["set-cookie"].lower()
        assert f'{FLOW_COOKIE}=""' in cleared and "path=/api/auth/sso" in cleared
        assert done.headers["cache-control"] == "no-store"

    def test_over_https_the_cookies_are_secure(self, client: TestClient, provider: FakeOidc):
        _configure(client, provider)

        start = client.post(f"https://testserver{CONNECT}")

        assert "secure" in start.headers["set-cookie"].lower()
        assert parse_qs(urlsplit(start.json()["url"]).query)["redirect_uri"] == [
            "https://testserver/api/auth/sso/callback"
        ]

    def test_the_name_comes_from_userinfo_when_the_id_token_has_none(self, client: TestClient, provider: FakeOidc):
        provider.profile = {}

        _connected(client, provider)

        assert client.get(SETTINGS).json()["connected_as"] == "steve-from-userinfo"

    def test_a_userinfo_answer_about_someone_else_is_ignored(self, client: TestClient, provider: FakeOidc):
        provider.profile = {}
        provider.userinfo_subject = "another-person"

        _connected(client, provider)

        assert client.get(SETTINGS).json()["connected_as"] == "your account"

    def test_renewing_the_sign_in_keeps_who_it_was(
        self, client: TestClient, provider: FakeOidc, monkeypatch: pytest.MonkeyPatch
    ):
        _sso_session(client, provider)
        later = time.time() + SESSION_RENEW_AFTER_S + 60
        monkeypatch.setattr(time, "time", lambda: later)

        renewed = client.get("/api/auth/session").cookies[SESSION_COOKIE]

        payload = session_serializer(client.app.state.session_secret).loads(renewed)
        assert (payload["via"], payload["connection"]) == ("oidc", client.app.state.sso_connection().id)
        assert client.get("/api/settings").status_code == 200


#: Each way a provider's token can be dishonest, as the attributes to set on the fake provider.
KNOBS: dict[str, Callable[[FakeOidc], dict]] = {
    "another issuer": lambda provider: {"claims": {"iss": "https://someone-else.example.com"}},
    "another audience": lambda provider: {"claims": {"aud": "another-app"}},
    "another audience naming us as azp": lambda provider: {"claims": {"aud": "another-app", "azp": CLIENT_ID}},
    "no audience": lambda provider: {"claims": {"aud": None}},
    "another nonce": lambda provider: {"claims": {"nonce": "not-the-one"}},
    "no nonce": lambda provider: {"claims": {"nonce": None}},
    "expired": lambda provider: {"claims": {"exp": int(time.time()) - 600}},
    "no expiry": lambda provider: {"claims": {"exp": None}},
    "no subject": lambda provider: {"claims": {"sub": None}},
    "empty subject": lambda provider: {"claims": {"sub": ""}},
    "unsigned": lambda provider: {"alg": "none"},
    "signed with the client secret": lambda provider: {"alg": "HS256-secret"},
    "signed with the public key as a secret": lambda provider: {"alg": "HS256-public"},
    "signed with another key": lambda provider: {"wrong_key": True},
    "no id token": lambda provider: {"send_id_token": False},
    "no id token but a userinfo member": lambda provider: {
        "send_id_token": False,
        "token_extra": {"userinfo": {"iss": provider.issuer, "sub": provider.subject}},
    },
}


def _tampered(provider: FakeOidc, knob: str) -> None:
    for name, value in KNOBS[knob](provider).items():
        setattr(provider, name, value)


class TestADishonestToken:
    @pytest.mark.parametrize("knob", KNOBS)
    def test_it_signs_nobody_in(self, client: TestClient, provider: FakeOidc, knob: str):
        _connected(client, provider)
        _tampered(provider, knob)

        response = _login(client)

        assert response.headers["location"] == FAILED
        assert SESSION_COOKIE not in response.cookies

    @pytest.mark.parametrize("knob", KNOBS)
    def test_it_connects_nothing(self, client: TestClient, provider: FakeOidc, knob: str):
        _configure(client, provider)
        _tampered(provider, knob)

        response = _connect(client, provider)

        assert response.headers["location"] == NOT_CONNECTED
        assert client.get(SETTINGS).json()["connected_as"] is None


class TestRefusals:
    def test_another_person_at_the_provider_is_refused(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        provider.subject = "another-person"

        response = _login(client)

        assert response.headers["location"] == REFUSED
        assert SESSION_COOKIE not in response.cookies

    def test_the_same_subject_under_a_differently_written_issuer_is_refused(
        self, client: TestClient, provider: FakeOidc
    ):
        """A subject only names a person together with its issuer, and both must be the ones connected."""
        _connected(client, provider)
        renamed = provider.issuer.removesuffix("/")  # it was connected with the slash
        provider.metadata = {"issuer": renamed}
        provider.claims = {"iss": renamed}

        response = _login(client)

        assert response.headers["location"] == REFUSED
        assert SESSION_COOKIE not in response.cookies

    def test_a_callback_from_another_browsers_flow_is_refused(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()
        theirs = _visit_provider(client.post(LOGIN))
        client.cookies.clear()
        client.post(LOGIN)
        provider.requests.clear()

        response = _follow(client, theirs)

        assert response.headers["location"] == FAILED
        assert SESSION_COOKIE not in response.cookies
        assert provider.requests == []

    def test_a_callback_with_no_flow_cookie_fetches_nothing(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()
        callback = _visit_provider(client.post(LOGIN))
        client.cookies.clear()
        provider.requests.clear()

        assert _follow(client, callback).headers["location"] == FAILED
        assert provider.requests == []

    def test_a_forged_flow_cookie_is_refused(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()
        callback = _visit_provider(client.post(LOGIN))
        client.cookies.clear()
        client.cookies.set(FLOW_COOKIE, "forged")

        assert _follow(client, callback).headers["location"] == FAILED

    def test_the_provider_being_changed_during_a_connect_refuses_it(self, client: TestClient, provider: FakeOidc):
        _configure(client, provider)
        callback = _visit_provider(client.post(CONNECT))
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            provider.during["/token"] = lambda: store.set("sso.client_id", "another-app")

            assert _follow(client, callback).headers["location"] == NOT_CONNECTED
        assert client.app.state.sso_connection() is None

    def test_one_flow_cannot_be_replayed_to_flood_the_provider(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()
        start = client.post(LOGIN)
        flow = start.cookies[FLOW_COOKIE]
        state = parse_qs(urlsplit(start.json()["url"]).query)["state"][0]
        provider.requests.clear()

        for _ in range(sso._REDEEM_MAX_PER_MINUTE + 5):
            client.cookies.set(FLOW_COOKIE, flow)
            assert _follow(client, f"/api/auth/sso/callback?code=made-up&state={state}").headers["location"] == FAILED

        # The connect used one.
        assert provider.requests.count("/token") == sso._REDEEM_MAX_PER_MINUTE - 1

    def test_a_connect_past_the_cap_says_so_on_the_settings_page(self, client: TestClient, provider: FakeOidc):
        _configure(client, provider)
        callback = _visit_provider(client.post(CONNECT))
        for _ in range(sso._REDEEM_MAX_PER_MINUTE):
            sso._REDEEMED.record()

        assert _follow(client, callback).headers["location"] == NOT_CONNECTED

    def test_starting_a_sign_in_is_rate_limited(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()

        answers = [client.post(LOGIN).status_code for _ in range(auth._PIN_MAX_PER_WINDOW + 1)]

        assert answers == [200] * auth._PIN_MAX_PER_WINDOW + [429]

    def test_the_providers_single_use_code_stops_a_replayed_callback(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()
        start = client.post(LOGIN)
        flow = start.cookies[FLOW_COOKIE]
        callback = _visit_provider(start)
        assert _follow(client, callback).headers["location"] == "/"
        client.cookies.clear()
        client.cookies.set(FLOW_COOKIE, flow)

        replayed = _follow(client, callback)

        assert replayed.headers["location"] == FAILED
        assert SESSION_COOKIE not in replayed.cookies

    def test_a_flow_older_than_ten_minutes_is_refused(
        self, client: TestClient, provider: FakeOidc, monkeypatch: pytest.MonkeyPatch
    ):
        _connected(client, provider)
        client.cookies.clear()
        start = client.post(LOGIN)
        flow = start.cookies[FLOW_COOKIE]
        callback = _visit_provider(start)
        client.cookies.clear()
        client.cookies.set(FLOW_COOKIE, flow)
        later = time.time() + 601
        monkeypatch.setattr(time, "time", lambda: later)
        provider.requests.clear()

        assert _follow(client, callback).headers["location"] == FAILED
        assert provider.requests == []

    def test_the_provider_saying_no_is_a_failure(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()
        start = client.post(LOGIN)
        state = parse_qs(urlsplit(start.json()["url"]).query)["state"][0]

        response = _follow(client, f"/api/auth/sso/callback?error=access_denied&state={state}")

        assert response.headers["location"] == FAILED

    @pytest.mark.parametrize("ending", ["signed out", "a single sign-on session", "an API token"])
    def test_a_connect_callback_needs_a_plex_sign_in_still(self, client: TestClient, provider: FakeOidc, ending: str):
        _connected(client, provider)
        start = client.post(CONNECT)
        flow = start.cookies[FLOW_COOKIE]
        callback = _visit_provider(start)
        headers = {}
        if ending == "a single sign-on session":
            _hold(client, _login(client).cookies[SESSION_COOKIE])
        elif ending == "an API token":
            headers = {"Authorization": f"Bearer {client.post('/api/system/api-token').json()['token']}"}
            client.cookies.clear()
        else:
            client.cookies.clear()
        client.cookies.set(FLOW_COOKIE, flow)
        provider.subject = "another-person"

        response = client.get(callback, headers=headers, follow_redirects=False)

        assert response.headers["location"] == NOT_CONNECTED
        with client.app.state.sessions() as session:
            assert session.get(Setting, "sso.connection").value["v"]["subject"] == "provider-subject-owner"

    def test_an_unclaimed_instance_lets_nobody_in(self, client: TestClient, provider: FakeOidc):
        cookie = _sso_session(client, provider)
        client.cookies.clear()
        start = client.post(LOGIN)
        callback = _visit_provider(start)
        with client.app.state.sessions() as session:
            session.query(Server).delete()
            session.commit()

        response = _follow(client, callback)
        assert response.headers["location"] == FAILED
        assert SESSION_COOKIE not in response.cookies
        assert client.post(LOGIN).status_code == 404
        _hold(client, cookie)
        assert client.get("/api/auth/session").json()["authenticated"] is False
        assert client.get("/api/setup/state").status_code == 401


class TestEndingAConnection:
    def test_disconnect_ends_live_single_sign_on_sessions(self, client: TestClient, provider: FakeOidc):
        cookie = _sso_session(client, provider)

        response = client.delete(CONNECT)

        assert response.json()["connected_as"] is None and response.json()["has_secret"]
        assert _events(client, "sso.disconnect")
        _hold(client, cookie)
        assert client.get("/api/settings").status_code == 401
        assert client.post(LOGIN).status_code == 404

    def test_connecting_the_same_account_again_does_not_revive_them(self, client: TestClient, provider: FakeOidc):
        """A lost laptop's cookie must stay dead after the owner disconnects and sets it up again."""
        lost = _sso_session(client, provider)
        _plex_session(client)
        client.delete(CONNECT)

        assert _connect(client, provider).headers["location"] == CONNECTED

        _hold(client, lost)
        assert client.get("/api/settings").status_code == 401
        assert client.get("/api/auth/session").json()["authenticated"] is False
        assert _login(client).headers["location"] == "/"

    def test_a_sign_in_held_back_until_after_a_reconnect_is_refused(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()
        start = client.post(LOGIN)
        flow = start.cookies[FLOW_COOKIE]
        held = _visit_provider(start)
        _plex_session(client)
        client.delete(CONNECT)
        assert _connect(client, provider).headers["location"] == CONNECTED
        client.cookies.clear()
        client.cookies.set(FLOW_COOKIE, flow)

        response = _follow(client, held)

        assert response.headers["location"] == FAILED
        assert SESSION_COOKIE not in response.cookies

    def test_restoring_a_backup_does_not_bring_a_connection_back(self, client: TestClient, provider: FakeOidc):
        lost = _sso_session(client, provider)
        _plex_session(client)
        name = client.post("/api/system/backups", json={}).json()["name"]
        client.delete(CONNECT)
        assert client.post("/api/system/backups/restore", json={"name": name}).status_code == 200

        with TestClient(app_for(client.app.state.config_dir), headers={CSRF_HEADER: "1"}) as restarted:
            assert restarted.app.state.sso_connection() is None
            _hold(restarted, lost)
            assert restarted.get("/api/settings").status_code == 401
            _plex_session(restarted)
            saved = restarted.get(SETTINGS).json()
        assert (saved["issuer"], saved["connected_as"]) == (provider.issuer, None)

    @pytest.mark.parametrize("changed", ["issuer", "client_id"])
    def test_changing_the_provider_ends_them_too(self, client: TestClient, provider: FakeOidc, changed: str):
        cookie = _sso_session(client, provider)
        _plex_session(client)
        with FakeOidc() as other:
            new = {"issuer": other.issuer} if changed == "issuer" else {"client_id": "another-app"}

            assert _configure(client, provider, **new)["connected_as"] is None

        _hold(client, cookie)
        assert client.get("/api/settings").status_code == 401

    def test_a_new_plex_owner_does_not_inherit_the_connection(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()
        callback = _visit_provider(client.post(LOGIN))
        with client.app.state.sessions() as session:
            session.query(Server).one().owner_account_id = OWNER_ID + 1
            session.commit()

        response = _follow(client, callback)

        assert response.headers["location"] == FAILED
        assert SESSION_COOKIE not in response.cookies
        assert client.post(LOGIN).status_code == 404
        assert client.get("/api/auth/session").json()["sso_name"] is None
        _hold(
            client,
            session_serializer(client.app.state.session_secret).dumps({"account_id": OWNER_ID + 1, "username": "new"}),
        )
        assert client.get(SETTINGS).json()["connected_as"] is None

    def test_a_disconnect_between_the_flow_starting_and_finishing_refuses_it(
        self, client: TestClient, provider: FakeOidc
    ):
        _connected(client, provider)
        client.cookies.clear()
        start = client.post(LOGIN)
        flow = start.cookies[FLOW_COOKIE]
        callback = _visit_provider(start)
        _plex_session(client)
        client.delete(CONNECT)
        client.cookies.clear()
        client.cookies.set(FLOW_COOKIE, flow)

        assert _follow(client, callback).headers["location"] == FAILED


class TestNothingSecretGetsOut:
    def test_no_secret_code_token_or_subject_is_logged_or_answered(self, client: TestClient, provider: FakeOidc):
        answers: list[str] = []
        with captured_messages("TRACE", format="{level} {message} {exception}") as lines:
            answers.append(str(_configure(client, provider)))
            _connected(client, provider)
            answers.append(client.get(SETTINGS).text)
            answers.append(client.get("/api/auth/session").text)
            for knob in ("another nonce", "signed with the client secret", "no id token"):
                _tampered(provider, knob)
                answers.append(str(_login(client).headers))
                provider.claims, provider.alg, provider.send_id_token = {}, "RS256", True
            provider.subject = "another-person"
            answers.append(str(_login(client).headers))

        # The test client logs its own requests; the app's uvicorn access log is covered below.
        logged = "".join(line for line in lines if "http://testserver/" not in line)
        assert logged.count("WARNING single sign-on") >= 4
        for secret in (CLIENT_SECRET, "provider-subject-owner", "another-person", *provider.issued):
            assert secret not in logged
            assert secret not in "".join(answers)

    @pytest.mark.parametrize(
        ("claim", "offset"), [("iat", 3600), ("nbf", 3600), ("exp", -3600)], ids=["iat", "nbf", "exp"]
    )
    def test_a_token_whose_times_do_not_fit_points_at_the_clock(
        self, client: TestClient, provider: FakeOidc, claim: str, offset: int
    ):
        _connected(client, provider)
        provider.claims = {claim: int(time.time()) + offset}

        with captured_messages() as lines:
            assert _login(client).headers["location"] == FAILED

        assert any(f"({claim}), check the clock on this server" in line for line in lines), lines

    def test_another_bad_claim_does_not_blame_the_clock(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        provider.claims = {"aud": "another-app"}

        with captured_messages() as lines:
            assert _login(client).headers["location"] == FAILED

        assert not any("clock" in line for line in lines), lines

    def test_the_log_says_why_a_provider_was_refused(self, client: TestClient, provider: FakeOidc):
        _connected(client, provider)
        client.cookies.clear()
        provider.metadata = {"issuer": "https://someone-else.example.com"}
        with captured_messages() as lines:
            assert client.post(LOGIN).status_code == 502

        assert "Your provider names a different address" in "".join(lines)

    def test_the_access_log_drops_the_callbacks_query(self, client: TestClient):
        def logged(path: str) -> str:
            record = logging.LogRecord(
                "uvicorn.access",
                logging.INFO,
                "",
                0,
                '%s - "%s %s HTTP/%s" %d',
                ("1.2.3.4:5", "GET", path, "1.1", 303),
                None,
            )
            assert logging.getLogger("uvicorn.access").filter(record)
            return record.getMessage()

        assert "secret" not in logged("/shortlist/api/auth/sso/callback?code=secret&state=secret")
        assert "/api/runs?page=2" in logged("/api/runs?page=2")


@pytest.fixture
def subpath_client(tmp_path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """APP_BASE_PATH behind a proxy that strips the prefix: requests arrive as if at the root."""
    monkeypatch.setenv("APP_BASE_PATH", "/shortlist")
    app = app_for(tmp_path)
    with TestClient(app) as test_client:
        link_server(app)
        _plex_session(test_client)
        test_client.headers[CSRF_HEADER] = "1"
        yield test_client


class TestAStrippedBasePath:
    def test_every_address_carries_the_prefix(self, subpath_client: TestClient, provider: FakeOidc):
        client = subpath_client
        provider.redirect_uri = "http://testserver/shortlist/api/auth/sso/callback"
        assert _configure(client, provider)["callback_url"] == provider.redirect_uri
        session_cookie = client.cookies[SESSION_COOKIE]

        def finish(start) -> object:
            assert "path=/shortlist/api/auth/sso" in start.headers["set-cookie"].lower()
            flow = start.cookies[FLOW_COOKIE]
            callback = _visit_provider(start).removeprefix("/shortlist")
            # The browser holds the prefixed path, so its Cookie header is what the proxy forwards.
            client.cookies.clear()
            return client.get(
                callback,
                headers={"Cookie": f"{FLOW_COOKIE}={flow}; {SESSION_COOKIE}={session_cookie}"},
                follow_redirects=False,
            )

        assert finish(client.post(CONNECT)).headers["location"] == f"/shortlist{CONNECTED}"
        client.cookies.clear()
        signed_in = finish(client.post(LOGIN))
        assert signed_in.headers["location"] == "/shortlist/"
        assert "path=/shortlist;" in signed_in.headers["set-cookie"].lower()
