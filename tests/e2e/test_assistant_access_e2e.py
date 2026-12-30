"""Two app roles stay compact while real grants and OAuth enforce their authority."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from playwright.sync_api import Browser, Page, expect
from sqlalchemy import func, select

from shortlist.server.db.assistant_models import AssistantChange, AssistantOperation
from shortlist.server.db.models import Job, Run
from shortlist.server.db.session import make_engine, make_session_factory
from tests.assistant_oauth import pkce_challenge
from tests.db_helpers import disposing_engine
from tests.e2e.conftest import ShortlistApp

pytestmark = pytest.mark.e2e


@pytest.fixture(autouse=True)
def _enable_assistant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SHORTLIST_MCP_URL", "http://127.0.0.1/mcp")


def _grant_payload(name: str) -> dict:
    return {
        "client_id": f"e2e-{name.lower().replace(' ', '-')}",
        "name": name,
        "access_role": "view",
        "expires_in_days": None,
    }


def _create_grant(app: ShortlistApp, name: str, **overrides) -> dict:
    response = app.api("POST", "/assistant/grants", json={**_grant_payload(name), **overrides})
    assert response.status_code == 201, response.text
    return _saved(app, response.json()["id"])


def _saved(app: ShortlistApp, grant_id: str) -> dict:
    return next(grant for grant in app.api("GET", "/assistant/grants").json() if grant["id"] == grant_id)


def _assert_preserved(actual: dict, original: dict) -> None:
    for key in (
        "id",
        "client_id",
        "owner_account_id",
        "capabilities",
        "revision",
        "access_role",
    ):
        assert actual[key] == original[key], key
    for key in ("expires_at",):
        assert (datetime.fromisoformat(actual[key]) if actual[key] else None) == (
            datetime.fromisoformat(original[key]) if original[key] else None
        )


def _screen(width: int) -> dict:
    """The browser-context options for a screen this wide: a phone below 500px."""
    return {"viewport": {"width": width, "height": 900}, "is_mobile": width < 500, "has_touch": width < 500}


def _open_assistant_access(page: Page) -> None:
    page.goto("/settings/system")
    page.get_by_role("link", name="AI assistants").click()
    expect(page).to_have_url(re.compile(r"/assistant-access$"))
    expect(page.get_by_role("heading", name="AI assistants", level=1)).to_be_visible()


VIEW_CAPABILITIES = {
    "instance.read",
    "config.read",
    "catalog.read",
    "people.read",
    "activity.read",
    "history.use",
    "history.export",
    "requests.read",
}


def _assert_compact_approval(page: Page, width: int) -> None:
    expect(page.get_by_role("checkbox")).to_have_count(0)
    expect(page.get_by_role("radio", name=re.compile(r"^View only(?:\s|$)"))).to_be_visible()
    expect(page.get_by_role("radio", name=re.compile(r"^Manage Shortlist(?:\s|$)"))).to_be_visible()
    expect(page.get_by_role("button", name=re.compile("Advanced|Select all|Paid access"))).to_have_count(0)
    expect(page.locator("textarea")).to_have_count(0)
    expect(page.get_by_role("spinbutton")).to_have_count(0)
    expect(
        page.get_by_label(re.compile("Max batch|Max work|Connection expires|Lifetime call allowance"))
    ).to_have_count(0)
    expect(page.locator("body")).to_have_js_property("scrollWidth", width)


def _mcp_request(app: ShortlistApp, token: str, method: str, params: dict) -> dict:
    """Use only the issued bearer, with the fixture's canonical MCP Host."""
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "Host": "127.0.0.1",
    }
    with httpx.Client(base_url=app.url, headers=headers, timeout=30) as client:
        initialized = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "browser-proof", "version": "1"},
                },
            },
        )
        assert initialized.status_code == 200
        response = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": method, "params": params},
        )
        assert response.status_code == 200
        return response.json()


def _mcp_call(app: ShortlistApp, token: str, name: str, arguments: dict) -> dict:
    response = _mcp_request(app, token, "tools/call", {"name": name, "arguments": arguments})
    assert "error" not in response, response
    return response["result"]


def _mcp_capabilities(app: ShortlistApp, token: str) -> set[str]:
    result = _mcp_call(app, token, "shortlist_get_instance", {})
    assert result.get("isError") is not True
    return set(result["structuredContent"]["data"]["capabilities"])


def _work_counts(app: ShortlistApp) -> tuple[int, ...]:
    with disposing_engine(make_engine(Path(app.config_dir))) as engine, make_session_factory(engine)() as session:
        return tuple(
            session.scalar(select(func.count()).select_from(model))
            for model in (
                AssistantChange,
                AssistantOperation,
                Job,
                Run,
            )
        )


def _assert_read_only_bearer(app: ShortlistApp, token: str) -> None:
    before = _work_counts(app)
    read = _mcp_call(app, token, "shortlist_list_rows", {"request": {}})
    assert read.get("isError") is not True
    for name, request in (
        ("shortlist_plan_row", {"action": "update", "row_id": 1, "values": {"enabled": False}}),
        ("shortlist_plan_run", {"row_ids": [1], "person_ids": [1], "dry_run": False}),
        ("shortlist_preview_row", {"row_id": 1, "person_ids": [1]}),
    ):
        result = _mcp_call(app, token, name, {"request": request})
        assert result.get("isError") is True, (name, result)
        # A real role rejection must not be mistaken for a malformed-input pass.
        text = str(result).lower()
        assert any(word in text for word in ("permission", "access role", "read-only", "view only")), result
    assert _work_counts(app) == before


def _change_role(page: Page, app: ShortlistApp, original: dict, role: str) -> dict:
    card = page.get_by_role("article").filter(has_text=original["name"])
    card.get_by_role("button", name="Change access", exact=True).click()
    form = page.locator("form").filter(
        has=page.get_by_role("heading", name=f"Change access for {original['name']}", exact=True)
    )
    form.get_by_role(
        "radio", name=re.compile(r"^View only(?:\s|$)" if role == "view" else r"^Manage Shortlist(?:\s|$)")
    ).check()
    with page.expect_request(
        lambda request: request.method == "PATCH" and request.url.endswith(f"/assistant/grants/{original['id']}")
    ) as update:
        form.get_by_role("button", name="Save access", exact=True).click()
    assert update.value.post_data_json == {"expected_revision": original["revision"], "access_role": role}
    expect(page.get_by_role("status")).to_contain_text("Saved. Connected assistants must reconnect")
    return _saved(app, original["id"])


def test_owner_widens_a_view_connection_and_removes_a_revoked_one(app: ShortlistApp, page: Page) -> None:
    viewer = _create_grant(app, "Viewer")
    revoked = _create_grant(app, "Disconnected owner")
    assert app.api("POST", f"/assistant/grants/{revoked['id']}/revoke").status_code == 200
    _open_assistant_access(page)
    card = page.get_by_role("article").filter(has_text=viewer["name"])
    expect(card.get_by_text("View only", exact=False)).to_be_visible()
    _assert_preserved(_saved(app, viewer["id"]), viewer)
    managed = _change_role(page, app, viewer, "manage")
    assert managed["access_role"] == "manage"
    assert "ai.generate" not in managed["capabilities"]
    page.get_by_role("article").filter(has_text=revoked["name"]).get_by_role(
        "button", name="Remove", exact=True
    ).click()
    with page.expect_response(
        lambda response: (
            response.request.method == "DELETE" and response.url.endswith(f"/assistant/grants/{revoked['id']}")
        )
    ) as removed:
        page.get_by_role("dialog").get_by_role("button", name="Remove connection", exact=True).click()
    assert removed.value.status == 204
    expect(page.get_by_role("article").filter(has_text=revoked["name"])).to_have_count(0)
    assert all(grant["id"] != revoked["id"] for grant in app.api("GET", "/assistant/grants").json())


# Width changes only the layout of the form, so each role runs at one width and both widths run.
@pytest.mark.parametrize(("role", "width"), [("view", 390), ("manage", 1280)], ids=["view-mobile", "manage-desktop"])
def test_compact_roles_create_and_change_only_the_explicitly_selected_connection(
    browser: Browser, app: ShortlistApp, width: int, role: str
) -> None:
    restricted = _create_grant(
        app, "Restricted connection", access_role="manage", capabilities=["instance.read"], expires_in_days=14
    )
    with app.owner_context(
        browser, viewport={"width": width, "height": 900}, is_mobile=width < 500, has_touch=width < 500
    ) as context:
        page = context.new_page()
        _open_assistant_access(page)
        _assert_preserved(_saved(app, restricted["id"]), restricted)
        page.get_by_role("button", name="Connect an app", exact=True).click()
        page.get_by_role("button", name="Another app", exact=True).click()
        page.get_by_role("button", name="Use a key instead", exact=True).click()
        _assert_compact_approval(page, width)
        expect(page.get_by_role("radio", name=re.compile(r"^Manage Shortlist(?:\s|$)"))).to_be_checked()
        page.get_by_role(
            "radio", name=re.compile(r"^View only(?:\s|$)" if role == "view" else r"^Manage Shortlist(?:\s|$)")
        ).check()
        if role == "manage":
            expect(
                page.get_by_text(re.compile(r"Runs may incur provider charges under your Shortlist settings\."))
            ).to_be_visible()
        page.get_by_label("App name", exact=True).fill("Simple connection")
        button = page.get_by_role("button", name="Create key", exact=True)
        if role == "manage":  # on a desktop screen, creating a key takes no scrolling
            box = button.bounding_box()
            assert box and page.evaluate("window.scrollY") + box["y"] + box["height"] <= 900
        with page.expect_request(
            lambda request: request.method == "POST" and request.url.endswith("/assistant/grants")
        ) as creation:
            button.click()
        body = creation.value.post_data_json
        assert body["access_role"] == role
        assert set(body) == {"client_id", "name", "access_role"}
        expect(page.get_by_role("article").filter(has_text="Simple connection")).to_be_visible()
        saved = next(
            grant for grant in app.api("GET", "/assistant/grants").json() if grant["name"] == "Simple connection"
        )
        assert saved["access_role"] == role
        assert {"ai.generate", "secrets.read", "grants.manage"}.isdisjoint(saved["capabilities"])
        if role == "view":
            assert set(saved["capabilities"]) == VIEW_CAPABILITIES
        else:
            assert {"history.providers", "requests.send", "maintenance.execute", "runs.execute", "rows.update"} <= set(
                saved["capabilities"]
            )
        card = page.get_by_role("article").filter(has_text=restricted["name"])
        expect(card.get_by_text("limited to what the app asked for", exact=False)).to_be_visible()
        card.get_by_role("button", name="Change access", exact=True).click()
        _assert_compact_approval(page, width)
        form = page.locator("form").filter(
            has=page.get_by_role("heading", name=f"Change access for {restricted['name']}", exact=True)
        )
        expect(form).to_have_count(1)
        other_card = page.get_by_role("article").filter(has_text="Simple connection")
        expect(other_card.locator("form")).to_have_count(0)
        expect(other_card).not_to_contain_text(restricted["name"])
        form.get_by_role("button", name="Cancel", exact=True).click()
        _assert_preserved(_saved(app, restricted["id"]), restricted)
        card.get_by_role("button", name="New key", exact=True).click()
        expect(page.get_by_role("dialog")).to_be_visible()
        page.get_by_role("button", name="I saved it", exact=True).click()
        _assert_preserved(_saved(app, restricted["id"]), restricted)
        changed = _change_role(page, app, restricted, role)
        assert changed["revision"] == restricted["revision"] + 1
        assert changed["access_role"] == role
        for key in ("id", "client_id", "owner_account_id"):
            assert changed[key] == restricted[key]
        assert datetime.fromisoformat(changed["expires_at"]) == datetime.fromisoformat(restricted["expires_at"])
        _assert_preserved(_saved(app, saved["id"]), saved)


# The token half is the same at every width: one phone run of the consent screen, the rest at desktop.
@pytest.mark.parametrize(
    ("mode", "width"),
    [("view", 390), ("manage", 1280), ("readonly-request", 1280), ("partial-manage", 1280), ("existing-custom", 1280)],
)
def test_oauth_roles_enforce_real_bearer_authority_and_keep_existing_grants(
    browser: Browser, app: ShortlistApp, width: int, mode: str
) -> None:
    callback = "http://127.0.0.1:9999/callback"
    registration = app.api(
        "POST",
        "/assistant/oauth/register",
        json={
            "client_name": "Browser consent",
            "redirect_uris": [callback],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "application_type": "native",
        },
    )
    assert registration.status_code == 201, registration.text
    client_id = registration.json()["client_id"]
    verifier = "browser-consent-proof-" + "x" * 43
    challenge = pkce_challenge(verifier)
    advertised = app.api("GET", "/.well-known/oauth-authorization-server")
    assert advertised.status_code == 200
    requested = set(advertised.json()["scopes_supported"])
    assert {"rows.update", "runs.execute", "history.export", "requests.send"} <= requested
    role = "view" if mode in {"view", "readonly-request"} else "manage"
    expected = VIEW_CAPABILITIES if role == "view" else requested - {"ai.generate", "secrets.read", "grants.manage"}
    if mode == "readonly-request":
        requested = {"instance.read", "config.read"}
        expected = requested
    if mode == "partial-manage":
        requested = {"instance.read", "config.read", "rows.update"}
        expected = requested
    original = None
    if mode == "existing-custom":
        requested = {"instance.read", "config.read", "rows.update", "history.export", "requests.send"}
        expected = {"instance.read", "config.read", "rows.update"}
        original = _create_grant(
            app,
            "Existing custom client",
            client_id=client_id,
            access_role="manage",
            capabilities=sorted(expected | {"history.providers"}),
        )
    query = urlencode(
        {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": callback,
            "resource": "http://127.0.0.1/mcp",
            "scope": " ".join(sorted(requested)),
            "state": "browser-consent-proof",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
    )
    with app.owner_context(
        browser, viewport={"width": width, "height": 900}, is_mobile=width < 500, has_touch=width < 500
    ) as context:
        page = context.new_page()
        writes = []
        page.on(
            "request",
            lambda request: (
                writes.append(request)
                if request.method in {"POST", "PATCH"}
                and ("/assistant/grants" in request.url or request.url.endswith("/assistant/oauth/consent"))
                else None
            ),
        )
        page.route(callback + "*", lambda route: route.fulfill(status=200, body="Authorization received"))
        page.goto(f"/assistant/oauth/authorize?{query}")
        expect(page.get_by_role("button", name="Allow connection", exact=True)).to_be_enabled()
        if original:
            expect(page.get_by_role("radio", name=re.compile("^Existing custom client"))).to_be_checked()
            expect(page.get_by_role("checkbox")).to_have_count(0)
        else:
            _assert_compact_approval(page, width)
            page.get_by_role(
                "radio", name=re.compile(r"^View only(?:\s|$)" if role == "view" else r"^Manage Shortlist(?:\s|$)")
            ).check()
        page.get_by_role("button", name="Allow connection", exact=True).click()
        page.wait_for_url(callback + "*")
        values = parse_qs(urlsplit(page.url).query)
        assert values["state"] == ["browser-consent-proof"]
        granted = [g for g in app.api("GET", "/assistant/grants").json() if g["client_id"] == client_id]
        assert len(granted) == 1
        saved = granted[0]
        # Consent is the page's only write: it names a saved connection, or asks the server for a new one.
        assert [urlsplit(write.url).path for write in writes] == ["/assistant/oauth/consent"]
        decision = writes[0].post_data_json
        assert decision.pop("flow_id") and decision.pop("csrf_token")
        if original:
            assert decision == {"approved": True, "grant_id": original["id"]}
            _assert_preserved(saved, original)
        else:
            # A name and a role are all the page may choose; the server takes the scopes from the sign-in.
            assert decision == {
                "approved": True,
                "grant_id": None,
                "new_connection": {"name": "Browser consent", "access_role": role},
            }
            assert saved["access_role"] == role
            assert set(saved["capabilities"]) == expected
        token = app.api(
            "POST",
            "/assistant/oauth/token",
            data={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "redirect_uri": callback,
                "resource": "http://127.0.0.1/mcp",
                "code": values["code"][0],
                "code_verifier": verifier,
            },
        )
        assert token.status_code == 200, token.text
        assert set(token.json()["scope"].split()) == expected
        credential = token.json()["access_token"]
        assert _mcp_capabilities(app, credential) == expected
        if role == "view":
            _assert_read_only_bearer(app, credential)
        if original or role == "view" or mode == "partial-manage":
            _open_assistant_access(page)
            updated = _change_role(page, app, saved, "manage")
            assert "requests.send" in updated["capabilities"]
            assert updated["expires_at"] == saved["expires_at"]
            assert _mcp_capabilities(app, credential) == expected
            if role == "view":
                _assert_read_only_bearer(app, credential)
