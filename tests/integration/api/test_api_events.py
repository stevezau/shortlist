"""API contract tests: the audit feed at `GET /api/events/log` — its shape, its filters, its paging.

`/api/events` (no `/log`) is the endless SSE stream and is not exercised here.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
from shortlist.server.services.audit import PLEX_WRITE_SCOPES, add_audit
from shortlist.server.settings_store import SettingsStore


def _seed(client: TestClient, *scopes: str) -> None:
    """One audit row per scope, in the order given — so the LAST scope is the newest."""
    with client.app.state.sessions() as session:
        for scope in scopes:
            add_audit(session, scope, "info", slug="default")
        session.commit()


def _scopes(client: TestClient, **params) -> list[str]:
    resp = client.get("/api/events/log", params=params)
    assert resp.status_code == 200, resp.text
    return [entry["scope"] for entry in resp.json()]


class TestAuditLogShape:
    def test_each_entry_carries_exactly_id_ts_level_scope_and_message(self, client: TestClient):
        with client.app.state.sessions() as session:
            add_audit(session, "run.user", "warning", run_id=7, user="sarah", dry_run=False)
            session.commit()

        (entry,) = client.get("/api/events/log").json()

        assert set(entry) == {"id", "ts", "level", "scope", "message"}
        assert isinstance(entry["id"], int)
        assert entry["ts"].endswith("+00:00")  # UTC with an explicit offset, or browsers read it as local
        assert entry["level"] == "warning"
        assert entry["scope"] == "run.user"
        assert entry["message"] == {"run_id": 7, "user": "sarah", "dry_run": False}

    def test_the_openapi_schema_publishes_the_entry_model_and_both_new_params(self, client: TestClient):
        """The SPA generates its types from this; an untyped `list[dict]` left it hand-writing them."""
        schema = client.app.openapi()
        op = schema["paths"]["/api/events/log"]["get"]

        items = op["responses"]["200"]["content"]["application/json"]["schema"]["items"]
        assert items == {"$ref": "#/components/schemas/EventOut"}
        fields = schema["components"]["schemas"]["EventOut"]["properties"]
        assert set(fields) == {"id", "ts", "level", "scope", "message"}
        params = {p["name"] for p in op["parameters"]}
        assert params == {"scope", "scope_prefix", "plex_writes", "errors", "include_cleared", "limit", "before_id"}


class TestErrors:
    def test_errors_lists_what_the_bell_counts(self, client: TestClient):
        """Run errors are on the Runs page, a job that gave up has its own alert, and a warning is not an error."""
        with client.app.state.sessions() as session:
            for scope, level in (
                ("user.departed.refused", "error"),
                ("run.user", "error"),
                ("job.failed", "error"),
                ("theme.rotate", "info"),
                ("theme.rotate", "error"),
                ("backup.restore_failed", "error"),
            ):
                add_audit(session, scope, level)
            session.commit()

        assert _scopes(client, errors=True) == ["backup.restore_failed", "theme.rotate", "user.departed.refused"]


def _errors(client: TestClient, count: int) -> list[int]:
    """`count` service errors, returning their ids oldest first."""
    with client.app.state.sessions() as session:
        events = [add_audit(session, "requests.failed", "error") for _ in range(count)]
        session.commit()
        return [event.id for event in events]


def _listed(client: TestClient) -> list[int]:
    return [entry["id"] for entry in client.get("/api/events/log", params={"errors": True}).json()]


def _clear(client: TestClient, through_id: int):
    return client.post("/api/events/errors/clear", json={"through_id": through_id})


def _bell_error_titles(client: TestClient) -> list[str]:
    items = client.get("/api/notifications").json()["notifications"]
    return [n["title"] for n in items if n["id"].startswith("recent-errors-")]


class TestClearErrors:
    def test_clearing_hides_what_was_on_screen_and_deletes_nothing(self, client: TestClient):
        ids = _errors(client, 2)

        resp = _clear(client, ids[-1])

        assert resp.json() == {"cleared_through_id": ids[-1]}
        assert _listed(client) == []
        assert _bell_error_titles(client) == []
        assert [e["id"] for e in client.get("/api/events/log").json()] == ids[::-1]

    def test_an_error_newer_than_the_screen_survives_in_the_list_and_the_bell(self, client: TestClient):
        seen, unseen = _errors(client, 2)

        _clear(client, seen)

        assert _listed(client) == [unseen]
        assert _bell_error_titles(client) == ["1 error in the last day"]

    def test_the_mark_never_moves_down(self, client: TestClient):
        ids = _errors(client, 2)
        _clear(client, ids[-1])

        assert _clear(client, ids[0]).json() == {"cleared_through_id": ids[-1]}
        assert _listed(client) == []

    def test_an_id_past_the_newest_event_cannot_hide_a_later_error(self, client: TestClient):
        _errors(client, 1)
        _clear(client, 10**9)

        (later,) = _errors(client, 1)

        assert _listed(client) == [later]

    def test_it_needs_the_owner_and_the_csrf_header(self, client: TestClient):
        (error,) = _errors(client, 1)
        del client.headers[CSRF_HEADER]
        assert _clear(client, error).status_code == 403

        client.headers[CSRF_HEADER] = "1"
        client.cookies.clear()
        assert _clear(client, error).status_code == 401
        client.cookies.set(SESSION_COOKIE, session_serializer(client.app.state.session_secret).dumps({"account_id": 1}))
        assert _clear(client, error).status_code == 403
        with client.app.state.sessions() as session:
            assert SettingsStore(session).get("errors.cleared_through_id") == 0


class TestShowClearedErrors:
    def test_cleared_errors_can_be_listed_again_and_the_bell_still_ignores_them(self, client: TestClient):
        ids = _errors(client, 2)
        assert client.get("/api/events/errors/cleared").json() == {"cleared_through_id": 0, "hidden": False}

        _clear(client, ids[-1])

        assert client.get("/api/events/errors/cleared").json() == {"cleared_through_id": ids[-1], "hidden": True}
        listed = client.get("/api/events/log", params={"errors": True, "include_cleared": True}).json()
        assert [e["id"] for e in listed] == ids[::-1]
        assert _listed(client) == []
        assert _bell_error_titles(client) == []

    def test_a_mark_with_no_error_left_under_it_hides_nothing(self, client: TestClient):
        _clear(client, 10**9)
        with client.app.state.sessions() as session:
            SettingsStore(session).set("errors.cleared_through_id", 10**6)
            session.commit()

        assert client.get("/api/events/errors/cleared").json()["hidden"] is False

    def test_the_settings_api_cannot_move_the_mark(self, client: TestClient):
        ids = _errors(client, 1)

        client.put("/api/settings", json={"values": {"errors.cleared_through_id": ids[-1]}})

        assert _listed(client) == ids
        assert "errors.cleared_through_id" not in client.get("/api/settings").json()


class TestScopePrefix:
    def test_scope_prefix_returns_only_scopes_that_start_with_it(self, client: TestClient):
        _seed(client, "run.user", "settings.change", "prerun.user", "run.shared")

        assert _scopes(client, scope_prefix="run.") == ["run.shared", "run.user"]

    def test_an_underscore_in_the_prefix_is_a_literal_not_a_wildcard(self, client: TestClient):
        # SQL LIKE reads `_` as "any one character", so an unescaped `run.hub_` also matches `run.hubs`.
        _seed(client, "run.hub_order", "run.hubs", "run.hub_unplaced")

        assert _scopes(client, scope_prefix="run.hub_") == ["run.hub_unplaced", "run.hub_order"]

    def test_scope_prefix_and_an_exact_scope_both_apply(self, client: TestClient):
        _seed(client, "run.user", "run.shared", "settings.change")

        assert _scopes(client, scope_prefix="run.", scope="run.user") == ["run.user"]
        assert _scopes(client, scope_prefix="run.", scope="settings.change") == []


class TestPlexWrites:
    NOT_PLEX_WRITES = ("settings.change", "support.read", "run.started", "run.finished", "api_token.create")

    def test_plex_writes_returns_every_plex_write_scope_and_nothing_else(self, client: TestClient):
        _seed(client, *self.NOT_PLEX_WRITES, *sorted(PLEX_WRITE_SCOPES))

        returned = _scopes(client, plex_writes=True, limit=1000)

        assert set(returned) == PLEX_WRITE_SCOPES
        assert len(returned) == len(PLEX_WRITE_SCOPES)
        # Pinned by name too, so emptying the constant cannot pass this test on its own.
        assert {"run.user", "run.privacy_sync", "privacy.restriction_restored", "system.uninstall"} <= set(returned)

    def test_plex_writes_off_is_the_default_and_filters_nothing(self, client: TestClient):
        _seed(client, "settings.change", "run.user", "support.read")

        assert _scopes(client) == ["support.read", "run.user", "settings.change"]
        assert _scopes(client, plex_writes=False) == ["support.read", "run.user", "settings.change"]

    def test_plex_writes_and_scope_prefix_both_apply(self, client: TestClient):
        _seed(client, "run.user", "run.started", "user.pause.hide", "run.sweep")

        assert _scopes(client, plex_writes=True, scope_prefix="run.") == ["run.sweep", "run.user"]


class TestPaging:
    def test_before_id_pages_backwards_through_a_filtered_feed_without_gaps_or_repeats(self, client: TestClient):
        _seed(
            client,
            "run.user",
            "settings.change",
            "run.shared",
            "run.sweep",
            "support.read",
            "run.demote",
            "run.requests",
        )
        everything = client.get("/api/events/log", params={"plex_writes": True}).json()

        pages: list[dict] = []
        before_id = None
        while True:
            params = {"plex_writes": True, "limit": 2}
            if before_id is not None:
                params["before_id"] = before_id
            page = client.get("/api/events/log", params=params).json()
            if not page:
                break
            assert len(page) <= 2
            pages.extend(page)
            before_id = page[-1]["id"]

        assert pages == everything
        assert [e["scope"] for e in pages] == ["run.requests", "run.demote", "run.sweep", "run.shared", "run.user"]

    def test_limit_outside_1_to_1000_is_refused(self, client: TestClient):
        assert client.get("/api/events/log", params={"limit": 0}).status_code == 422
        assert client.get("/api/events/log", params={"limit": 1001}).status_code == 422
