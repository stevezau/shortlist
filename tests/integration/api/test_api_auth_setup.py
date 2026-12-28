"""API contract tests: auth boundary, the owner API token, the setup wizard state, and uninstall."""

from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from plexapi.exceptions import Unauthorized

from shortlist.server.auth import (
    CSRF_HEADER,
    PIN_COOKIE,
    PIN_MAX_AGE_S,
    SESSION_COOKIE,
    pin_serializer,
    session_serializer,
)
from shortlist.server.catalogs.templates import get_template_definition
from shortlist.server.db.models import Job, Server, Setting, User
from shortlist.server.services.setup.workflow import setup_readiness_in_session
from shortlist.server.settings_store import SettingsStore
from tests.integration.api.api_plex_support import stand_in_plex_client
from tests.integration.conftest import OWNER_ID, OWNER_JSON
from tests.log_support import captured_messages


def _start_sign_in(browser: TestClient, pin_id: int = 42) -> httpx.Response:
    """Create a PIN from this browser, which is what lets it poll that PIN."""
    with respx.mock:
        respx.post("https://plex.tv/api/v2/pins").mock(
            return_value=httpx.Response(201, json={"id": pin_id, "code": "ABCD"})
        )
        return browser.post("/api/auth/pin")


def _approve_sign_in(browser: TestClient, pin_id: int = 42) -> httpx.Response:
    """Poll the PIN this browser started, with plex.tv saying the owner approved it."""
    with respx.mock:
        respx.get(f"https://plex.tv/api/v2/pins/{pin_id}").mock(
            return_value=httpx.Response(200, json={"authToken": "plex-auth-token"})
        )
        respx.get("https://plex.tv/api/v2/user").mock(return_value=httpx.Response(200, json=dict(OWNER_JSON)))
        return browser.get(f"/api/auth/pin/{pin_id}")


def _endpoints(routes, prefix: str = ""):
    """(path, route) for every endpoint, walking through deferred `include_router` wrappers."""
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is None:
            yield prefix + getattr(route, "path", ""), route
            continue
        context = getattr(route, "include_context", None)
        yield from _endpoints(inner.routes, prefix + (getattr(context, "prefix", "") or ""))


def _dependency_calls(dependant):
    for dependency in dependant.dependencies:
        yield dependency.call
        yield from _dependency_calls(dependency)


#: Routes anyone may call: the sign-in itself, Docker's health check, and the OAuth endpoints a client uses
#: before it holds a token.
PUBLIC_ROUTES = {
    "POST /api/auth/pin",
    "GET /api/auth/pin/{pin_id}",
    "GET /api/auth/session",
    "POST /api/auth/logout",
    "POST /api/auth/sso/login",
    "GET /api/auth/sso/callback",
    "GET /api/system/health",
    "GET /api/email/stop",
    "POST /api/email/stop",
    "GET /assistant/oauth/authorize",
    "POST /assistant/oauth/token",
    "POST /assistant/oauth/revoke",
    "POST /assistant/oauth/register",
    "GET /.well-known/oauth-authorization-server",
    "GET /.well-known/oauth-authorization-server/{issuer_path:path}",
    "GET /.well-known/oauth-protected-resource/mcp",
    "GET /.well-known/oauth-protected-resource/{resource_path:path}",
}


class TestAuthBoundary:
    def test_health_needs_no_auth(self, client: TestClient):
        r = TestClient(client.app).get("/api/system/health")

        assert r.status_code == 200
        # Docker's HEALTHCHECK is the consumer, so the body stays exactly this — and the version stays OFF it:
        # an unauthenticated caller doesn't need to know which build to look up advisories for.
        assert r.json() == {"status": "ok"}

    def test_users_requires_session(self, client: TestClient):
        client.cookies.delete(SESSION_COOKIE)
        assert client.get("/api/users").status_code == 401

    def test_non_owner_session_rejected_everywhere(self, client: TestClient):
        """A session issued during the pre-link window must lose access once an owner exists."""
        cookie = session_serializer(client.app.state.session_secret).dumps({"account_id": 999, "username": "intruder"})
        client.cookies.set(SESSION_COOKIE, cookie)
        assert client.get("/api/users").status_code == 403
        assert client.get("/api/runs").status_code == 403
        assert client.get("/api/settings").status_code == 403
        assert client.post("/api/system/uninstall", json={"confirm": "UNINSTALL"}).status_code == 403
        assert client.get("/api/setup/state").status_code == 403

    def test_mutations_require_csrf_header(self, client: TestClient):
        del client.headers[CSRF_HEADER]
        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
        r = client.patch(f"/api/users/{user_id}", json={"enabled": True})
        assert r.status_code == 403
        assert CSRF_HEADER in r.json()["detail"]

    def test_a_delete_requires_the_csrf_header_too(self, client: TestClient):
        del client.headers[CSRF_HEADER]

        r = client.delete("/api/system/api-token")

        assert r.status_code == 403
        assert CSRF_HEADER in r.json()["detail"]

    def test_health_is_the_only_unauthenticated_system_route(self, client: TestClient):
        """`/api/system` is the router with uninstall, the debug bundle and the API token on it.

        It used to be the ONE router that opted INTO auth per endpoint — seventeen individual
        `dependencies=[Depends(require_owner)]` arguments, where every sibling declares it once at
        construction. All of them were correct, so this was never a live hole; it was a structural
        trap on the worst possible router, where one forgotten argument ships unauthenticated with
        nothing to catch it.

        Asserted against the ROUTE TABLE rather than by calling each endpoint, so a route added
        tomorrow is covered by this test the day it is written, not the day someone remembers to
        exercise it.
        """
        from shortlist.server.api import system
        from shortlist.server.auth import require_owner

        gates = {
            f"{method} {path}": require_owner in [d.call for d in route.dependant.dependencies]
            for path, route in _endpoints(system.router.routes)
            for method in sorted(route.methods)
        }
        assert sorted(name for name, gated in gates.items() if not gated) == ["GET /system/health"], gates
        # …and the set is non-trivial, so a walk that found nothing can't pass vacuously.
        assert len(gates) > 15
        for worst in ("POST /system/uninstall", "GET /system/version", "GET /system/api-token"):
            assert gates[worst] is True

        # The same three, behaviourally, so the assertion above can never be true of a route table
        # that the app does not actually serve.
        anonymous = TestClient(client.app)
        assert anonymous.get("/api/system/health").status_code == 200
        assert anonymous.get("/api/system/version").status_code == 401
        assert anonymous.get("/api/system/api-token").status_code == 401
        # 403, not 401: a mutation without a session fails the CSRF check first. Either way it
        # is refused before the handler — which is the whole point of this endpoint being gated.
        assert anonymous.post("/api/system/uninstall", json={"confirm": "UNINSTALL"}).status_code == 403

    def test_every_route_has_an_auth_gate_or_is_listed_as_public(self, client: TestClient):
        """A router or route added without its check fails here the day it is written."""
        from fastapi.routing import APIRoute

        from shortlist.server.auth import (
            require_browser_owner,
            require_owner,
            require_plex_sign_in,
            require_setup_access,
        )

        gates = {require_owner, require_browser_owner, require_plex_sign_in, require_setup_access}
        routes = {
            f"{method} {path}": set(_dependency_calls(route.dependant))
            for path, route in _endpoints(client.app.routes)
            if isinstance(route, APIRoute)
            for method in route.methods
        }

        assert {name for name, calls in routes.items() if not gates & calls} == PUBLIC_ROUTES
        # The setup gate lets anyone in before a server is linked, so it must never guard anything but the wizard.
        setup_gated = {name for name, calls in routes.items() if require_setup_access in calls}
        assert setup_gated == {name for name in routes if name.split(" ")[1].startswith("/api/setup/")}
        assert len(setup_gated) >= 5
        # A walk that found almost nothing would leave nothing to be open.
        assert len(routes) > 100

    @pytest.mark.parametrize(
        "route",
        [
            "GET /api/setup/servers",
            "POST /api/setup/probe",
            "POST /api/setup/link",
            "GET /api/setup/state",
            "PUT /api/setup/state",
        ],
    )
    def test_a_setup_route_refuses_an_anonymous_caller(self, client: TestClient, route: str):
        method, path = route.split(" ")
        anonymous = TestClient(client.app, headers={CSRF_HEADER: "1"})

        assert anonymous.request(method, path, json={}).status_code == 403


class TestAuthResponses:
    """`/api/auth` decides which screen the SPA opens, so a key the handler stops returning is a login loop
    or a wizard nobody can reach.
    """

    def test_a_signed_in_session_names_the_account(self, client: TestClient):
        body = client.get("/api/auth/session").json()

        assert set(body) == {"authenticated", "login_required", "account_id", "username", "via", "sso_name"}
        assert body["authenticated"] is True
        assert body["account_id"] == OWNER_ID
        assert body["login_required"] is True  # a linked server means this instance demands a login

    def test_an_anonymous_session_keeps_the_same_shape(self, client: TestClient):
        """The other branch: no cookie, so the identity fields are null rather than absent — the SPA
        reads `authenticated`/`login_required` on both, and they must never go missing."""
        body = TestClient(client.app).get("/api/auth/session").json()

        assert set(body) == {"authenticated", "login_required", "account_id", "username", "via", "sso_name"}
        assert body["authenticated"] is False and body["login_required"] is True
        assert body["account_id"] is None and body["username"] is None

    def test_logout_confirms_and_clears_the_cookie(self, client: TestClient):
        browser = TestClient(client.app, headers={CSRF_HEADER: "1"})
        _start_sign_in(browser)
        assert _approve_sign_in(browser).status_code == 200
        assert browser.get("/api/users").status_code == 200

        r = browser.post("/api/auth/logout")

        assert r.json() == {"ok": True}
        assert f'{SESSION_COOKIE}=""' in r.headers["set-cookie"]
        assert SESSION_COOKIE not in browser.cookies
        assert browser.get("/api/users").status_code == 401

    def test_logout_refuses_a_request_without_the_csrf_header(self, client: TestClient):
        """`POST /logout` was the one state-changing auth route with no CSRF check, so any other site
        could sign the owner out with a cross-origin form post. Not data loss, but it is the same
        class as every other guarded POST here and the guard is one line.

        The shared `client` fixture sets the header for every request, which is exactly why no
        existing test caught this — the header has to be removed explicitly.
        """
        del client.headers[CSRF_HEADER]
        r = client.post("/api/auth/logout")

        assert r.status_code == 403
        assert CSRF_HEADER in r.json()["detail"]

    def test_a_non_json_pin_body_is_a_clean_error_not_a_500(self, client: TestClient):
        """A captive portal, proxy or plex.tv incident answering `200 text/html` used to surface as an
        unhandled KeyError/ValueError — a 500 with nothing actionable in it. `owned_machine_ids` in the
        same module already documents this exact failure and guards against it; the PIN endpoints did
        not, despite calling the same host.
        """
        with respx.mock:
            respx.post("https://plex.tv/api/v2/pins").mock(
                return_value=httpx.Response(200, text="<html>captive portal</html>")
            )
            r = client.post("/api/auth/pin")

        assert r.status_code == 502
        assert "plex.tv" in r.json()["detail"]

    def test_a_plextv_outage_is_a_502_not_a_500(self, client: TestClient):
        """An error status or a refused connection from plex.tv must not surface as an unhandled 500."""
        with respx.mock:
            respx.post("https://plex.tv/api/v2/pins").mock(return_value=httpx.Response(503))
            assert client.post("/api/auth/pin").status_code == 502
        _start_sign_in(client)
        with respx.mock:
            respx.get("https://plex.tv/api/v2/pins/42").mock(side_effect=httpx.ConnectError("refused"))
            assert client.get("/api/auth/pin/42").status_code == 502

    def test_a_pin_body_missing_its_fields_is_a_clean_error(self, client: TestClient):
        with respx.mock:
            respx.post("https://plex.tv/api/v2/pins").mock(return_value=httpx.Response(201, json={"unexpected": 1}))
            r = client.post("/api/auth/pin")

        assert r.status_code == 502
        assert "plex.tv" in r.json()["detail"]

    def test_a_non_json_poll_body_is_a_clean_error(self, client: TestClient):
        _start_sign_in(client)
        with respx.mock:
            respx.get("https://plex.tv/api/v2/pins/42").mock(
                return_value=httpx.Response(200, text="<html>portal</html>")
            )
            r = client.get("/api/auth/pin/42")

        assert r.status_code == 502
        assert "plex.tv" in r.json()["detail"]

    def test_an_account_body_with_no_usable_id_is_a_clean_error(self, client: TestClient):
        """`int(info["id"])` on a body that has no id, or a non-numeric one, is the second unguarded
        parse — and it runs AFTER a token has been obtained, so failing opaquely here strands a login
        that already succeeded at plex.tv."""
        _start_sign_in(client)
        with respx.mock:
            respx.get("https://plex.tv/api/v2/pins/42").mock(
                return_value=httpx.Response(200, json={"authToken": "tok"})
            )
            respx.get("https://plex.tv/api/v2/user").mock(return_value=httpx.Response(200, json={"id": "not-a-number"}))
            r = client.get("/api/auth/pin/42")

        assert r.status_code == 502
        assert "plex.tv" in r.json()["detail"]

    def test_creating_a_pin_returns_the_code_and_the_client_id(self, client: TestClient):
        """`client_id` is on the response because plex.tv only honours the PIN for the same client —
        dropping it would make every login fail at the poll with nothing to explain why."""
        with respx.mock:
            respx.post("https://plex.tv/api/v2/pins").mock(
                return_value=httpx.Response(201, json={"id": 42, "code": "ABCD"})
            )
            body = client.post("/api/auth/pin").json()

        assert set(body) == {"id", "code", "client_id"}
        assert body["id"] == 42 and body["code"] == "ABCD"
        assert body["client_id"] == client.app.state.client_id

    def test_polling_an_unapproved_pin_reports_not_linked(self, client: TestClient):
        _start_sign_in(client)
        with respx.mock:
            respx.get("https://plex.tv/api/v2/pins/42").mock(return_value=httpx.Response(200, json={"authToken": None}))
            body = client.get("/api/auth/pin/42").json()

        # The identity fields are null until the owner approves in Plex; the token is never here.
        assert set(body) == {"linked", "account_id", "username"}
        assert body == {"linked": False, "account_id": None, "username": None}

    def test_polling_an_approved_pin_signs_the_owner_in(self, client: TestClient):
        browser = TestClient(client.app, headers={CSRF_HEADER: "1"})
        _start_sign_in(browser)

        r = _approve_sign_in(browser)

        assert r.json() == {"linked": True, "account_id": OWNER_ID, "username": "steve"}
        assert browser.get("/api/users").status_code == 200
        # The Plex auth token must never reach the browser. The cookie is signed, not encrypted, so anyone
        # holding it can read what is in it.
        assert "plex-auth-token" not in r.text
        payload = session_serializer(client.app.state.session_secret).loads(browser.cookies[SESSION_COOKIE])
        assert payload == {"account_id": OWNER_ID, "username": "steve"}

    @pytest.mark.parametrize("scheme", ["http", "https"])
    def test_the_sign_in_cookies_are_secure_exactly_over_https(self, client: TestClient, scheme: str):
        browser = TestClient(client.app, base_url=f"{scheme}://testserver", headers={CSRF_HEADER: "1"})

        started = _start_sign_in(browser)
        signed_in = _approve_sign_in(browser)

        set_cookies = {
            header.split("=", 1)[0]: {part.strip().lower() for part in header.split(";")[1:]}
            for response in (started, signed_in)
            for header in response.headers.get_list("set-cookie")
            if not header.split(";")[0].endswith('=""')
        }
        assert set(set_cookies) == {PIN_COOKIE, SESSION_COOKIE}
        assert {name: "secure" in attributes for name, attributes in set_cookies.items()} == {
            PIN_COOKIE: scheme == "https",
            SESSION_COOKIE: scheme == "https",
        }

    @pytest.mark.parametrize("started", [None, 41], ids=["no sign-in started", "a different PIN"])
    def test_another_browser_cannot_finish_the_owners_sign_in(self, client: TestClient, started: int | None):
        """The PIN id alone must not be enough: whoever polls an approved PIN gets the owner's session."""
        _start_sign_in(client)
        stranger = TestClient(client.app, headers={CSRF_HEADER: "1"})
        if started is not None:
            assert _start_sign_in(stranger, started).status_code == 200
        with respx.mock:
            approved = respx.get("https://plex.tv/api/v2/pins/42").mock(
                return_value=httpx.Response(200, json={"authToken": "plex-auth-token"})
            )
            respx.get("https://plex.tv/api/v2/user").mock(return_value=httpx.Response(200, json=dict(OWNER_JSON)))
            r = stranger.get("/api/auth/pin/42")

        assert r.status_code == 403
        assert SESSION_COOKIE not in stranger.cookies
        # Refused before plex.tv is asked, so guessing also costs the owner none of the poll allowance.
        assert not approved.called

    def test_a_pin_cookie_is_scoped_to_the_poll_and_is_not_a_session(self, client: TestClient):
        cookie = _start_sign_in(client).headers["set-cookie"]

        assert cookie.startswith(f"{PIN_COOKIE}=")
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie
        assert "Path=/api/auth/pin" in cookie and f"Max-Age={PIN_MAX_AGE_S}" in cookie
        stranger = TestClient(client.app)
        stranger.cookies.set(SESSION_COOKIE, cookie.split(";")[0].split("=", 1)[1])
        assert stranger.get("/api/users").status_code == 401

    def test_the_pin_cookie_reaches_the_poll_under_a_base_path(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        """The browser matches the path against the URL it holds, so the prefix has to be on it."""
        monkeypatch.setattr(client.app.state, "base_path", "/shortlist")

        assert "Path=/shortlist/api/auth/pin;" in _start_sign_in(client).headers["set-cookie"]

    def test_another_site_cannot_replace_the_pin_cookie(self, client: TestClient):
        del client.headers[CSRF_HEADER]
        r = _start_sign_in(client)

        assert r.status_code == 403
        assert "set-cookie" not in r.headers

    def test_signing_in_clears_the_pin_cookie(self, client: TestClient):
        _start_sign_in(client)
        with respx.mock:
            respx.get("https://plex.tv/api/v2/pins/42").mock(
                return_value=httpx.Response(200, json={"authToken": "plex-auth-token"})
            )
            respx.get("https://plex.tv/api/v2/user").mock(return_value=httpx.Response(200, json=dict(OWNER_JSON)))
            assert client.get("/api/auth/pin/42").status_code == 200

        assert PIN_COOKIE not in client.cookies
        assert client.get("/api/auth/pin/42").status_code == 403

    def test_a_pin_cookie_stops_working_when_it_expires(self, client: TestClient, monkeypatch: pytest.MonkeyPatch):
        """The server refuses an old cookie itself, whatever the browser did with its Max-Age."""
        issued = time.time() - PIN_MAX_AGE_S - 5
        with monkeypatch.context() as earlier:
            earlier.setattr(time, "time", lambda: issued)
            cookie = pin_serializer(client.app.state.session_secret).dumps(42)
        client.cookies.set(PIN_COOKIE, cookie)

        assert client.get("/api/auth/pin/42").status_code == 403


class TestApiToken:
    """The owner API token: generate once, authenticate with Bearer, revoke — and the hash never
    leaks through the settings endpoint."""

    def test_generate_authenticate_and_revoke_round_trip(self, client: TestClient):
        made = client.post("/api/system/api-token")
        assert made.status_code == 200
        token = made.json()["token"]
        assert token.startswith("shl_")
        assert set(made.json()) == {"token", "created_at"}

        # The owner can read the token back (revealable, like Sonarr/Radarr) — encrypted at rest but
        # returned in plaintext to the authenticated owner on this dedicated, owner-gated endpoint.
        status = client.get("/api/system/api-token").json()
        assert status["enabled"] is True
        assert status["token"] == token
        # All three key sets spelled out: a handler that stopped returning `token` here would make the reveal
        # button show nothing while still reporting "enabled".
        assert set(status) == {"enabled", "created_at", "token", "unreadable"}

        # …but it must NEVER surface via the general settings endpoint (private + secret).
        settings = client.get("/api/settings").json()
        assert not any(key.startswith("api.token") for key in settings)

        # A cookie-less, CSRF-less client authenticates with only the Bearer token.
        bare = TestClient(client.app)
        ok = bare.get("/api/users", headers={"Authorization": f"Bearer {token}"})
        assert ok.status_code == 200
        assert [u["username"] for u in ok.json()] == ["mike", "sarah"]

        # A wrong token is rejected, never falling through to anonymous access.
        assert bare.get("/api/users", headers={"Authorization": "Bearer shl_wrong"}).status_code == 401

        # Revoke → the previously-valid token stops working immediately.
        revoked = client.delete("/api/system/api-token")
        assert revoked.status_code == 200
        assert revoked.json() == {"enabled": False}
        assert bare.get("/api/users", headers={"Authorization": f"Bearer {token}"}).status_code == 401
        # The unset branch of the status shape: same three keys, nothing to reveal.
        after = client.get("/api/system/api-token").json()
        assert after == {"enabled": False, "created_at": None, "token": None, "unreadable": False}

    def test_a_bad_bearer_fails_closed_even_with_a_valid_owner_cookie(self, client: TestClient):
        # `client` carries a valid owner cookie + CSRF. A wrong Bearer must NOT fall through to it —
        # it fails closed with the token-specific 401, proving the cookie isn't honored alongside a
        # (bad) token. Guards the exact regression the unit test's discriminating detail also covers.
        r = client.get("/api/users", headers={"Authorization": "Bearer shl_wrong"})
        assert r.status_code == 401
        assert r.json()["detail"] == "invalid or revoked API token"

    def test_the_token_is_stored_encrypted_not_plaintext(self, client: TestClient):
        token = client.post("/api/system/api-token").json()["token"]
        with client.app.state.sessions() as session:
            raw = session.get(Setting, "api.token").value["v"]
        assert raw != token  # ciphertext at rest, not the plaintext
        # …and the store decrypts it back to the original.
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            assert store.get("api.token") == token

    def test_legacy_hash_keys_never_leak_via_settings(self, client: TestClient):
        # The prior hash-only version stored these as NON-secret keys; on an upgraded DB they must not
        # surface in GET /api/settings. They're tombstoned in PRIVATE_KEYS regardless of boot purge.
        with client.app.state.sessions() as session:
            session.add(Setting(key="api.token_hash", value={"v": "deadbeef"}))
            session.add(Setting(key="api.token_hint", value={"v": "wxyz"}))
            session.commit()
        settings = client.get("/api/settings").json()
        assert "api.token_hash" not in settings
        assert "api.token_hint" not in settings

    def test_a_non_owner_cannot_mint_a_token(self, client: TestClient):
        cookie = session_serializer(client.app.state.session_secret).dumps({"account_id": 999, "username": "intruder"})
        client.cookies.set(SESSION_COOKIE, cookie)
        assert client.post("/api/system/api-token").status_code == 403


class TestSetupApi:
    """The wizard's endpoints. Every assertion below names the whole key set rather than the field it cares
    about: a handler that stopped returning `machine_id` or `owner_account_id` would leave the wizard unable
    to link a server at all, with nothing failing anywhere else.
    """

    def _sign_in_with_a_plex_token(self, client: TestClient) -> None:
        """The owner's stored token is what `_plex_token` hands the token-bearing endpoints."""
        with client.app.state.sessions() as session:
            SettingsStore(session, client.app.state.secrets).set("plex.token", "owner-token")
            session.commit()

    def test_wizard_state_round_trip(self, client: TestClient):
        r = client.get("/api/setup/state").json()
        assert r["completed"] is False
        assert set(r) == {"step", "state", "completed"}
        saved = client.put("/api/setup/state", json={"step": 3, "state": {"picked": [1, 2]}, "completed": False})
        # The PUT is an echo, not a re-read: it deliberately does not return `state`.
        assert set(saved.json()) == {"step", "completed"}
        r = client.get("/api/setup/state").json()
        assert r["step"] == 3
        assert r["state"] == {"picked": [1, 2]}

    def test_a_never_started_instance_answers_with_defaults_not_nulls(self, client: TestClient):
        """`step`/`state`/`completed` are non-optional on the model because the settings store has a
        default for each — an instance nobody has touched still answers 0/{}/False."""
        body = client.get("/api/setup/state").json()

        assert body == {"step": 0, "state": {}, "completed": False}

    def _finish(self, client: TestClient) -> None:
        saved = client.put("/api/setup/state", json={"step": 6, "state": {}, "completed": True})
        assert saved.json() == {"step": 6, "completed": True}

    @pytest.fixture
    def ready(self, monkeypatch) -> None:
        monkeypatch.setattr("shortlist.server.api.setup.read_setup_libraries", lambda *_: None)
        monkeypatch.setattr(
            "shortlist.server.services.setup.workflow.require_completion_ready_in_session", setup_readiness_in_session
        )

    def test_finishing_setup_starts_the_nightly_updates(self, client: TestClient, ready, monkeypatch):
        applied: list[dict] = []
        monkeypatch.setattr("shortlist.server.api.setup.apply_local_steps", lambda _, steps: applied.extend(steps))
        assert client.get("/api/schedule").json()["rows"] == []

        self._finish(client)

        [group] = client.get("/api/schedule").json()["rows"]
        assert group["cron"] == "30 3 * * *"
        assert [row["slug"] for row in group["rows"]] == ["picked"]
        assert [step["kind"] for step in applied] == ["schedule.rebuild"], "the running schedule must pick it up"

    def _add_starters(self, client: TestClient) -> None:
        """The rows setup's "Choose your rows" step adds, as the browser sends them."""
        for template_id in ("because-you-watched", "popular-here", "seasonal"):
            values = get_template_definition(template_id).values
            made = client.post("/api/collections", json={**values, "schedule": ""})
            assert made.status_code == 201, made.text

    def test_finishing_setup_schedules_every_starter_row(self, client: TestClient, ready):
        self._add_starters(client)

        self._finish(client)

        schedules = [row["schedule"] for row in client.get("/api/collections").json()]
        assert schedules == ["30 3 * * *"] * 4

    def test_starter_rows_created_in_setup_queue_no_job_and_no_schedule(self, client: TestClient, ready):
        """Nothing may reach Plex before the first run."""

        def jobs() -> int:
            with client.app.state.sessions() as session:
                return session.query(Job).count()

        before = jobs()
        self._add_starters(client)

        assert client.get("/api/schedule").json()["rows"] == []
        assert jobs() == before

    def test_finishing_setup_again_leaves_a_row_the_owner_switched_to_off(self, client: TestClient, ready):
        self._finish(client)
        row = client.get("/api/collections").json()[0]
        assert (
            client.patch(f"/api/collections/{row['id']}", json={"name": row["name"], "schedule": ""}).status_code == 200
        )
        # A wizard tab left open from before saves its own step. Setup stays finished.
        stale = client.put("/api/setup/state", json={"step": 3, "state": {}, "completed": False})
        assert stale.json() == {"step": 3, "completed": True}

        self._finish(client)

        assert client.get("/api/collections").json()[0]["schedule"] == ""

    def test_finishing_setup_changes_no_schedule_when_a_row_has_one(self, client: TestClient, ready):
        made = client.post("/api/collections", json={"name": "Weekly", "schedule": "0 4 * * 1"})
        assert made.status_code == 201

        self._finish(client)

        schedules = {row["slug"]: row["schedule"] for row in client.get("/api/collections").json()}
        assert schedules["picked"] == ""

    def test_plexapi_hands_a_library_section_key_back_as_an_int(self):
        """The assumption behind `LibrarySectionOut.key: int`, asserted rather than believed.

        plexapi casts a section's `key` (`utils.cast(int, …)`), and `/setup/probe` passes it through
        untouched — unlike `/system/libraries`, which stringifies it.
        """
        from xml.etree import ElementTree

        from plexapi.library import LibrarySection

        section = LibrarySection(MagicMock(), ElementTree.fromstring('<Directory key="1" type="movie" title="M"/>'))

        assert section.key == 1 and isinstance(section.key, int)

    def test_the_probe_returns_the_whole_checklist_for_a_server_with_tautulli(self, client: TestClient, monkeypatch):

        from shortlist.server.services.setup import probe as setup_probe

        self._sign_in_with_a_plex_token(client)
        monkeypatch.setattr(setup_probe, "plextv_account", lambda *a, **k: dict(OWNER_JSON))
        plex = MagicMock(
            return_value=SimpleNamespace(
                version="1.43.3.10793",
                machine_id="m1",
                server_name="Home Server",
                # `key` is an int here for the same reason it is on a real PMS — see the test above.
                sections=lambda: [SimpleNamespace(key=1, title="Movies", type="movie", totalSize=1200)],
            )
        )
        monkeypatch.setattr(setup_probe, "PlexClient", plex)
        tautulli = MagicMock(return_value=SimpleNamespace(ping=lambda: None))
        monkeypatch.setattr("shortlist.engine.clients.tautulli.TautulliClient", tautulli)

        body = client.post(
            "/api/setup/probe",
            json={"plex_url": "http://pms:32400", "tautulli_url": "http://tautulli:8181", "tautulli_apikey": "k"},
        ).json()

        assert set(body) == {"checks", "machine_id", "server_name", "owner_account_id", "libraries"}
        assert set(body["checks"]) == {"pms_version", "plex_pass", "libraries", "tautulli"}
        assert set(body["checks"]["pms_version"]) == {"ok", "message", "value"}
        # Only the version check carries a `value`; the model must not invent one on the others.
        assert set(body["checks"]["plex_pass"]) == {"ok", "message"}
        assert body["checks"]["tautulli"] == {"ok": True, "message": "Tautulli connected"}
        assert body["libraries"] == [{"key": 1, "title": "Movies", "type": "movie", "count": 1200}]
        assert body["owner_account_id"] == OWNER_ID
        # The redirect ban stops a permitted address answering 302 onto a blocked one.
        plex.assert_called_once_with("http://pms:32400", "owner-token", follow_redirects=False)
        tautulli.assert_called_once_with("http://tautulli:8181", "k")

    def test_the_probe_says_what_to_do_without_plex_pass(self, client: TestClient, monkeypatch):
        from shortlist.server.services.setup import probe as setup_probe

        self._sign_in_with_a_plex_token(client)
        no_pass = {**OWNER_JSON, "subscription": {"active": False}}
        monkeypatch.setattr(setup_probe, "plextv_account", lambda *a, **k: no_pass)
        monkeypatch.setattr(
            setup_probe,
            "PlexClient",
            MagicMock(
                return_value=SimpleNamespace(
                    version="1.43.3.10793", machine_id="m1", server_name="Home Server", sections=lambda: []
                )
            ),
        )

        checks = client.post("/api/setup/probe", json={"plex_url": "http://pms:32400"}).json()["checks"]

        assert checks["plex_pass"] == {
            "ok": False,
            "message": "Shortlist needs Plex Pass to keep rows private. Add it to your Plex account, then check again.",
        }

    def test_the_probe_still_answers_when_there_is_no_tautulli(self, client: TestClient, monkeypatch):
        """`checks.tautulli` is the one check that can be absent, which is why it carries a default —
        without one it would be REQUIRED, and every Tautulli-less server would get a 500 here instead
        of a checklist. It must still be ABSENT, not an invented `null`: the route sets
        `response_model_exclude_unset`, so the model documents the payload without adding to it."""

        from shortlist.server.services.setup import probe as setup_probe

        self._sign_in_with_a_plex_token(client)
        monkeypatch.setattr(setup_probe, "plextv_account", lambda *a, **k: dict(OWNER_JSON))
        monkeypatch.setattr(
            setup_probe,
            "PlexClient",
            lambda *a, **k: SimpleNamespace(
                version="1.43.3.10793", machine_id="m1", server_name="Home Server", sections=lambda: []
            ),
        )

        r = client.post("/api/setup/probe", json={"plex_url": "http://pms:32400"})

        assert r.status_code == 200
        assert "tautulli" not in r.json()["checks"]
        assert r.json()["checks"]["libraries"] == {"ok": False, "message": "No movie/show libraries found"}

    def test_the_probe_explains_an_address_that_does_not_answer(self, client: TestClient, monkeypatch):
        # "Shortlist can't reach my Plex URL" is the #1 first-run question, and `localhost` in a
        # container is the usual reason — the answer used to be `could not reach that server: ConnectionError`.
        import requests

        from shortlist.server.services.setup import plex_reachability
        from shortlist.server.services.setup import probe as setup_probe

        def refuse(url, *a, **k):
            raise requests.exceptions.ConnectionError(
                "HTTPConnectionPool(host='localhost', port=32400): Max retries exceeded with url: / "
                "(Caused by NewConnectionError('[Errno 111] Connection refused'))",
                request=requests.Request("GET", url).prepare(),
            )

        self._sign_in_with_a_plex_token(client)
        monkeypatch.setattr(setup_probe, "PlexClient", refuse)
        monkeypatch.setattr(plex_reachability, "in_container", lambda: True)

        r = client.post("/api/setup/probe", json={"plex_url": "http://localhost:32400"})

        assert r.status_code == 502
        assert r.json()["detail"].startswith("Shortlist could not reach Plex at http://localhost:32400.")
        assert "http://host.docker.internal:32400" in r.json()["detail"]

    def test_a_server_that_refuses_the_sign_in_asks_for_a_new_one(self, client: TestClient, monkeypatch):
        from shortlist.server.services.setup import probe as setup_probe

        def refused(*a, **k):
            raise Unauthorized("(401) unauthorized; X-Plex-Token=abcdefghij0123456789")

        self._sign_in_with_a_plex_token(client)
        monkeypatch.setattr(setup_probe, "PlexClient", refused)

        r = client.post("/api/setup/probe", json={"plex_url": "http://pms:32400"})

        assert (r.status_code, r.json()["detail"]) == (
            409,
            "Your server refused this sign-in. Sign in with Plex again.",
        )

    def test_the_probe_keeps_its_own_wording_for_any_other_failure(self, client: TestClient, monkeypatch):
        from shortlist.server.services.setup import probe as setup_probe

        def broken(*a, **k):
            raise RuntimeError("X-Plex-Token=abcdefghij0123456789")

        self._sign_in_with_a_plex_token(client)
        monkeypatch.setattr(setup_probe, "PlexClient", broken)

        r = client.post("/api/setup/probe", json={"plex_url": "http://pms:32400"})

        assert r.status_code == 502
        assert r.json()["detail"] == "could not reach that server: RuntimeError"

    def test_the_server_picker_reports_every_advertised_address_it_tried(self, client: TestClient):
        self._sign_in_with_a_plex_token(client)
        resources = [
            {
                "name": "Home Server",
                "clientIdentifier": "m1",
                "provides": "server",
                "owned": True,
                "productVersion": "1.43.3.10793",
                "connections": [{"uri": "http://10.0.0.5:32400", "local": True, "relay": False}],
            },
            {"name": "Someone's phone", "clientIdentifier": "p1", "provides": "player", "connections": []},
        ]
        with respx.mock:
            respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=resources))
            # The reachability probe is a real (unauthenticated) GET per address — refuse it, and the
            # address comes back `ok: False` rather than the request escaping the test.
            respx.get("http://10.0.0.5:32400/identity").mock(side_effect=httpx.ConnectError("refused"))

            body = client.get("/api/setup/servers").json()

        assert [set(s) for s in body] == [{"name", "machine_id", "owned", "version", "connections", "linked"}]
        assert body[0]["linked"] is True
        assert body[0]["machine_id"] == "m1"  # the player is filtered out: it doesn't "provide" a server
        assert body[0]["connections"] == [{"uri": "http://10.0.0.5:32400", "local": True, "relay": False, "ok": False}]

    def test_the_server_picker_logs_why_an_address_did_not_answer(self, client: TestClient):
        # Issue #139: a setup that landed on the internet address left nothing in the log to say why
        # the local one lost. The line names what KIND of address it was, never the address.

        self._sign_in_with_a_plex_token(client)
        resources = [
            {
                "name": "Home Server",
                "clientIdentifier": "m1",
                "provides": "server",
                "owned": True,
                "connections": [{"uri": "http://10.0.0.5:32400", "local": True, "relay": False}],
            }
        ]
        with captured_messages("INFO", format="{level}|{message}") as lines, respx.mock:
            respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=resources))
            respx.get("http://10.0.0.5:32400/identity").mock(side_effect=httpx.ConnectError("refused"))
            client.get("/api/setup/servers")

        assert "INFO|setup probe: a private IP address did not answer (ConnectError: refused)" in lines

    def test_linking_a_server_logs_what_kind_of_address_was_saved(self, client: TestClient, answering_pms):

        self._sign_in_with_a_plex_token(client)
        answering_pms("m1")
        owned = [{"clientIdentifier": "m1", "provides": "server", "owned": True}]
        with captured_messages("INFO", format="{level}|{message}") as lines, respx.mock:
            respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=owned))
            client.post(
                "/api/setup/link",
                json={
                    "plex_url": f"https://8-8-8-8.{'a' * 32}.plex.direct:32400",
                    "machine_id": "m1",
                    "server_name": "Home Server",
                    "owner_account_id": OWNER_ID,
                },
            )

        assert "INFO|setup: linked Plex at a plex.direct (internet) address (https)" in lines

    @staticmethod
    def _stored_link(client: TestClient) -> dict:
        """What a link writes: the two settings and the server row."""
        state = client.app.state
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            server = session.query(Server).filter_by(machine_id="m1").one()
            return {
                "plex.url": store.get("plex.url"),
                "plex.token": store.get("plex.token"),
                "url": server.url,
                "owner_account_id": server.owner_account_id,
            }

    def test_relinking_a_server_stores_the_new_address_and_token(self, client: TestClient, answering_pms):
        """The happy path, which only the rejection cases were covered for. plex.tv is asked whether
        the account really OWNS the machine id — a share on someone else's server is not enough."""
        self._sign_in_with_a_plex_token(client)
        answering_pms("m1")
        owned = [{"clientIdentifier": "m1", "provides": "server", "owned": True}]
        with respx.mock:
            respx.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=owned))

            body = client.post(
                "/api/setup/link",
                json={
                    "plex_url": "http://pms-moved:32400",
                    "machine_id": "m1",
                    "server_name": "Home Server",
                    "owner_account_id": OWNER_ID,
                },
            ).json()

        assert body == {"linked": True, "server_name": "Home Server"}
        stored = self._stored_link(client)
        assert stored == {
            "plex.url": "http://pms-moved:32400",
            "plex.token": "owner-token",
            "url": "http://pms-moved:32400",
            "owner_account_id": OWNER_ID,
        }

    def test_linking_refuses_a_cloud_metadata_address_before_storing_anything(self, client: TestClient):
        """`/link` writes the URL straight to the store, so it needs the same `check_url` guard as `/probe`."""
        self._sign_in_with_a_plex_token(client)
        before = self._stored_link(client)

        r = client.post(
            "/api/setup/link",
            json={"plex_url": "http://169.254.169.254/", "machine_id": "m1", "owner_account_id": OWNER_ID},
        )

        assert r.status_code == 422
        assert self._stored_link(client) == before


class TestUninstall:
    def test_owned_collections_audit_lists_plex_rows_and_flags_orphans(self, client: TestClient, monkeypatch):
        """The cleanup audit lists every shortlist-labelled collection ON PLEX (not from the DB) and
        flags any whose user/row no longer exists — the drift a cleanup exists to catch."""
        from shortlist.server.settings_store import SettingsStore

        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", "http://pms:32400")
            store.set("plex.token", "tok")
            session.commit()

        # Plex title-cases labels; users sarah/mike exist, 'ghost' does not.
        owned = [
            {"library": "Movies", "title": "Picked for You", "label": "Shortlist_sarah", "rating_key": 1},
            {"library": "Movies", "title": "Old Row", "label": "Shortlist_ghost", "rating_key": 2},
            {"library": "TV", "title": "Everyone", "label": "Shortlist__shared_allpicks", "rating_key": 3},
        ]
        stand_in_plex_client(monkeypatch, read=lambda: owned)

        data = client.get("/api/system/owned-collections").json()
        assert data["total"] == 3
        assert set(data) == {"collections", "total", "orphans"}
        # Nested key set too: `orphan` is the flag the cleanup page acts on, and `rating_key` is how
        # the owner finds the collection on Plex — a handler that stopped returning either would go unnoticed.
        assert [set(c) for c in data["collections"]] == [
            {"library", "title", "label", "rating_key", "kind", "slug", "orphan"}
        ] * 3
        by_slug = {c["slug"]: c for c in data["collections"]}
        assert by_slug["sarah"]["orphan"] is False and by_slug["sarah"]["kind"] == "user"
        assert by_slug["ghost"]["orphan"] is True  # no such user -> drift, safe to remove
        assert by_slug["allpicks"]["kind"] == "shared"
        # Orphans are surfaced and listed first.
        assert data["orphans"] == 2
        assert data["collections"][0]["orphan"] is True

    def test_owned_collections_audit_waits_only_as_long_as_a_screen_can(self, client: TestClient, monkeypatch):
        from shortlist.server.services.settings.connection_choices import INTERACTIVE_TIMEOUT_S
        from shortlist.server.settings_store import SettingsStore

        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", "http://pms:32400")
            store.set("plex.token", "tok")
            session.commit()
        built = stand_in_plex_client(monkeypatch)

        assert client.get("/api/system/owned-collections").status_code == 200
        assert [c.get("timeout") for c in built] == [INTERACTIVE_TIMEOUT_S]

    def test_owned_collections_audit_reports_rows_that_have_only_the_title_marker(
        self, client: TestClient, monkeypatch
    ):
        """An uninstall removes these, so the audit has to list them (plex-safety rule 4)."""
        from shortlist.engine.plex.marker import row_marker
        from shortlist.server.db.models import User
        from shortlist.server.settings_store import SettingsStore

        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", "http://pms:32400")
            store.set("plex.token", "tok")
            sarah = session.query(User).filter(User.slug == "sarah").one().plex_account_id
            session.commit()

        def row(title, account, rating_key):
            return {"library": "Movies", "title": title + row_marker(account), "label": "", "rating_key": rating_key}

        stand_in_plex_client(
            monkeypatch, read=lambda: [row("Hers", sarah, 1), row("Shared", 0, 2), row("Stranger", 987654, 3)]
        )

        data = client.get("/api/system/owned-collections").json()

        found = {c["title"]: (c["kind"], c["slug"], c["orphan"], c["label"]) for c in data["collections"]}
        assert found == {
            "Hers": ("user", "sarah", False, ""),
            "Shared": ("shared", "", False, ""),
            "Stranger": ("user", "account 987654", True, ""),
        }

    def test_owned_collections_audit_409_when_plex_not_connected(self, client: TestClient):
        # No plex.url/token configured on a fresh app -> a clear 409, not a crash.
        assert client.get("/api/system/owned-collections").status_code == 409
