"""Regressions for the inbox routes and the router error helper."""

# ruff: noqa: F811 -- a test requests the imported `client` fixture by name, which reads as a redefinition
from __future__ import annotations

import asyncio

import pytest
from fastapi import HTTPException
from loguru import logger
from sqlalchemy import select

from shortlist.engine.models import RequestConfig
from shortlist.server.api.offload import off_loop
from shortlist.server.assistant.operation_models import AssistantRequestDispatch
from shortlist.server.db.models import Event, RequestCandidate
from shortlist.server.services import request_actions
from tests.integration import test_api_privacy_status as privacy
from tests.integration.test_requests_api import _RADARR, FakeArr, _fake_requests_ctx, client  # noqa: F401

pytestmark = pytest.mark.integration


@pytest.fixture
def logs():
    lines: list[str] = []
    sink = logger.add(lines.append, format="{level} {message}")
    yield lines
    logger.remove(sink)


def _connect(monkeypatch, client, arr) -> None:
    cfg = RequestConfig(enabled=True, radarr=_RADARR)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
    monkeypatch.setattr("shortlist.engine.requests.RadarrClient", lambda *a, **k: arr)


def _state(client) -> dict[int, tuple[str, str, bool]]:
    with client.app.state.sessions() as session:
        return {r.id: (r.status, r.detail, r.hidden) for r in session.query(RequestCandidate).all()}


@pytest.mark.parametrize(
    ("action", "ids", "key"),
    [("reject", [1], "rejected"), ("restore", [2], "restored"), ("delete", [1], "deleted"), ("clear", [3], "cleared")],
)
def test_a_dry_run_inbox_action_counts_and_changes_nothing(client, action, ids, key):
    with client.app.state.sessions() as session:
        session.get(RequestCandidate, 2).status = "rejected"
        session.commit()
    before = _state(client)

    response = client.post(f"/api/requests/{action}", json={"ids": ids, "dry_run": True})

    assert response.json() == {key: 1}
    assert _state(client) == before


def test_a_dry_run_send_keeps_the_rows_reason_and_link(client, monkeypatch):
    with client.app.state.sessions() as session:
        session.get(RequestCandidate, 1).detail = "demand below 2"
        session.commit()
    _connect(monkeypatch, client, FakeArr())

    client.post("/api/requests/send", json={"ids": [1], "dry_run": True})

    with client.app.state.sessions() as session:
        row = session.get(RequestCandidate, 1)
        assert (row.detail, row.arr_slug) == ("demand below 2", None)


@pytest.mark.parametrize(("dry_run", "wording"), [(False, "uncertain"), (True, "The preview failed")])
def test_an_unexpected_send_error_is_logged_and_worded(client, monkeypatch, logs, dry_run, wording):
    _connect(monkeypatch, client, FakeArr())

    def boom(*args, **kwargs):
        raise TypeError("bad thing apikey=SECRETKEY")

    monkeypatch.setattr("shortlist.server.api.requests.request_titles_by_row", boom)

    body = client.post("/api/requests/send", json={"ids": [1], "dry_run": dry_run}).json()

    assert wording in body["outcomes"][0]["detail"]
    line = next(line for line in logs if line.startswith("WARNING request send"))
    assert "TypeError" in line and "SECRETKEY" not in line
    with client.app.state.sessions() as session:
        event = session.scalars(select(Event).where(Event.scope == "requests.send")).one()
        assert event.level == "warning"


def test_a_batch_that_dies_partway_leaves_no_claim_in_flight(client, monkeypatch):
    with client.app.state.sessions() as session:
        session.add(RequestCandidate(id=4, tmdb_id=40, media_type="movie", title="Other Film", rating=7.0))
        session.add(RequestCandidate(id=5, tmdb_id=50, media_type="movie", title="Third Film", rating=7.0))
        session.commit()
    _connect(monkeypatch, client, FakeArr())
    real = request_actions.finish_request_dispatch
    calls = []

    def second_fails(session, dispatch_id, outcome):
        calls.append(dispatch_id)
        if len(calls) == 2:
            raise RuntimeError("database is locked")
        real(session, dispatch_id, outcome)

    monkeypatch.setattr(request_actions, "finish_request_dispatch", second_fails)

    with pytest.raises(RuntimeError, match="database is locked"):
        client.post("/api/requests/send", json={"ids": [1, 4, 5]})

    with client.app.state.sessions() as session:
        claims = {c.candidate_id: c.status for c in session.scalars(select(AssistantRequestDispatch))}
        assert claims == {1: "succeeded", 4: "outcome_unknown", 5: "refused"}
        event = session.scalars(select(Event).where(Event.scope == "requests.send")).one()
        assert [o["id"] for o in event.message["outcomes"]] == [1, 4]


@pytest.mark.parametrize(("error", "status"), [(KeyError("api_key=SECRETKEY"), 500), (ValueError("not JSON"), 502)])
def test_off_loop_tells_our_own_bugs_from_an_outage(logs, error, status):
    def read():
        raise error

    with pytest.raises(HTTPException) as raised:
        asyncio.run(off_loop(read, "library search"))

    assert raised.value.status_code == status
    assert "SECRETKEY" not in str(raised.value.detail) + "".join(logs)
    if status == 500:
        assert any(line.startswith("ERROR library search failed (KeyError) at ") for line in logs)


@pytest.mark.parametrize("unhideable_is_older", [True, False])
def test_each_privacy_measurement_comes_from_its_own_newest_run(client, monkeypatch, unhideable_is_older):
    old, new = 20, 10
    unhideable = {"unhideable_rows": {"kid": [31]} if unhideable_is_older else {}}
    enforcement = {"filters_not_enforced": {} if unhideable_is_older else {"sarah": [21]}}
    u_run = privacy.TestEnforcement._run(client, stats=unhideable, minutes_ago=old if unhideable_is_older else new)
    e_run = privacy.TestEnforcement._run(client, stats=enforcement, minutes_ago=new if unhideable_is_older else old)
    privacy._rows_on_plex(monkeypatch, [])
    privacy._roster(monkeypatch, {})

    body = client.get("/api/privacy/status").json()

    assert body["summary"] == ("unhideable" if unhideable_is_older else "not_enforced")
    assert (body["enforcement"]["unhideable_run_id"], body["enforcement"]["run_id"]) == (u_run, e_run)
