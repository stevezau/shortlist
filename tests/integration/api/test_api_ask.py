"""The Ask Shortlist routes: owner browser only, and only the "Do it" click applies."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.curator.base import AgentTurn
from shortlist.engine.curator.chatgpt import SIGN_IN_AGAIN
from shortlist.server.assistant import ask_routes
from shortlist.server.assistant_auth.credentials import CredentialHasher
from shortlist.server.assistant_auth.policy import AuthorizationDenied
from shortlist.server.assistant_auth.repository import AssistantAuthRepository, ensure_ask_grant
from shortlist.server.assistant_auth.types import ASK_CLIENT_ID
from shortlist.server.auth import CSRF_HEADER
from shortlist.server.db.assistant_models import AssistantChange
from shortlist.server.services.agents import owner_ai
from shortlist.server.services.chatgpt import tokens
from shortlist.server.services.runs import context_builder
from shortlist.server.settings_store import SettingsStore
from tests.integration.conftest import OWNER_ID
from tests.unit.engine.agent.support import ScriptedCurator, calls
from tests.unit.server.services.chatgpt_support import connect, put

DONE = AgentTurn(text="Have a look.", calls=(), stop="done", raw=None)
PLAN = calls(("shortlist_plan_configuration", {"request": {"values": {"runs.retention": 17}}}))
QUESTION = {"messages": [{"role": "owner", "text": "Keep 17 runs."}], "page": "/settings/general"}


def _provide(client: TestClient, monkeypatch, curator) -> None:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set_in_transaction("curator.provider", "anthropic")
        session.commit()
    monkeypatch.setattr(owner_ai, "saved_curator", lambda *_args, **_kwargs: curator)


def _events(response) -> list[dict]:
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def _retention(client: TestClient):
    with client.app.state.sessions() as session:
        return SettingsStore(session, client.app.state.secrets).get("runs.retention")


def _propose(client: TestClient, monkeypatch) -> tuple[str, str]:
    _provide(client, monkeypatch, ScriptedCurator(PLAN, DONE))
    done = _events(client.post("/api/assistant/ask", json=QUESTION))[-1]
    change_id = done["change_ids"][0]
    return change_id, client.get(f"/api/assistant/changes/{change_id}").json()["content_hash"]


@pytest.mark.parametrize("on", [True, False])
def test_the_card_is_told_when_a_new_row_has_yet_to_reach_plex(client, monkeypatch, on):
    row = {"action": "create", "template_id": "popular-here", "values": {"enabled": on}}
    plan = calls(("shortlist_plan_row", {"request": row}))
    _provide(client, monkeypatch, ScriptedCurator(plan, DONE))
    done = _events(client.post("/api/assistant/ask", json=QUESTION))[-1]

    assert client.get(f"/api/assistant/changes/{done['change_ids'][0]}").json()["first_delivery"] is on


def _apply(client: TestClient, change_id: str, content_hash: str):
    return client.post(f"/api/assistant/ask/changes/{change_id}/apply", json={"content_hash": content_hash})


def test_status_follows_the_provider(client, monkeypatch):
    assert client.get("/api/assistant/ask").json() == {"available": False, "provider": "none"}
    assert client.post("/api/assistant/ask", json=QUESTION).status_code == 409

    _provide(client, monkeypatch, ScriptedCurator())

    assert client.get("/api/assistant/ask").json() == {"available": True, "provider": "anthropic"}


def test_an_ended_chatgpt_sign_in_is_not_replaced_by_the_api_key(client, monkeypatch):
    """The owner agreed to send people's viewing to ChatGPT, so it must not go to the other provider instead."""
    state = client.app.state
    curator = ScriptedCurator(DONE)
    _provide(client, monkeypatch, curator)
    # The real choice of client, so that the ended sign-in is what refuses it.
    monkeypatch.setattr(owner_ai, "saved_curator", context_builder.saved_curator)
    monkeypatch.setattr(context_builder, "make_curator", lambda *_args, **_kwargs: curator)
    connect(state)
    put(state, tokens.CONNECTION_KEY, json.dumps({"id_token": "x"}))

    refused = client.post("/api/assistant/ask", json=QUESTION)

    assert client.get("/api/assistant/ask").json() == {"available": True, "provider": "plan:chatgpt"}
    assert (refused.status_code, refused.json()["detail"]) == (409, SIGN_IN_AGAIN)
    assert curator.seen == []


def test_do_it_applies_without_mcp_url(client, monkeypatch):
    assert client.app.state.assistant_auth is None
    before = _retention(client)
    change_id, content_hash = _propose(client, monkeypatch)
    assert _retention(client) == before

    response = _apply(client, change_id, content_hash)

    assert response.status_code == 200, response.text
    assert response.json()["operation_id"] and response.json()["status"]
    assert _retention(client) == 17


def test_do_it_needs_csrf_and_refuses_a_bearer_token(client, monkeypatch):
    before = _retention(client)
    change_id, content_hash = _propose(client, monkeypatch)

    bearer = client.post(
        f"/api/assistant/ask/changes/{change_id}/apply",
        json={"content_hash": content_hash},
        headers={"Authorization": "Bearer anything"},
    )
    del client.headers[CSRF_HEADER]
    no_csrf = _apply(client, change_id, content_hash)

    assert (bearer.status_code, no_csrf.status_code) == (403, 403)
    assert client.post("/api/assistant/ask", json=QUESTION).status_code == 403
    assert _retention(client) == before


def test_do_it_refuses_a_stale_expired_or_foreign_change(client, monkeypatch):
    before = _retention(client)
    change_id, content_hash = _propose(client, monkeypatch)

    assert _apply(client, change_id, "not-what-was-shown").status_code == 409
    assert _apply(client, "chg_missing", content_hash).status_code == 404

    with client.app.state.sessions() as session:
        session.get(AssistantChange, change_id).expires_at = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()
    assert _apply(client, change_id, content_hash).status_code == 409

    with client.app.state.sessions() as session:
        change = session.get(AssistantChange, change_id)
        change.client_id, change.grant_id = "another-app", "grt_other"
        session.commit()
    assert _apply(client, change_id, content_hash).status_code == 404
    assert _retention(client) == before


def test_second_question_is_refused_while_one_runs(client, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    class Slow(ScriptedCurator):
        def converse(self, system, conversation, tools, *, max_tokens=8000):
            entered.set()
            release.wait(20)
            return super().converse(system, conversation, tools, max_tokens=max_tokens)

    _provide(client, monkeypatch, Slow(DONE, DONE))
    first: list = []
    thread = threading.Thread(target=lambda: first.append(client.post("/api/assistant/ask", json=QUESTION)))
    thread.start()
    try:
        assert entered.wait(20)
        second = client.post("/api/assistant/ask", json=QUESTION)
    finally:
        release.set()
        thread.join(30)

    assert second.status_code == 409 and second.json()["detail"] == ask_routes.BUSY
    assert _events(first[0])[-1]["text"] == "Have a look."
    assert client.post("/api/assistant/ask", json=QUESTION).status_code == 200


def test_ask_grant_is_hidden_and_gets_no_credential(client):
    sessions = client.app.state.sessions
    repository = AssistantAuthRepository(sessions, CredentialHasher(b"k" * 32))
    grant = ensure_ask_grant(sessions, OWNER_ID)
    client.app.state.assistant_auth = SimpleNamespace(repository=repository)

    assert client.get("/assistant/grants").json() == []
    credential = client.post(f"/assistant/grants/{grant.grant_id}/credentials", json={})
    assert credential.status_code == 404
    with pytest.raises(AuthorizationDenied):
        repository.issue_local_credential(grant.grant_id)
    created = client.post(
        "/assistant/grants", json={"client_id": ASK_CLIENT_ID, "name": "Mine", "access_role": "manage"}
    )
    assert created.status_code == 422

    repository.revoke_grant(grant.grant_id)
    again = ensure_ask_grant(sessions, OWNER_ID)
    assert again.access_role == "manage" and again.revision > grant.revision


def test_a_bug_report_reaches_the_panel_and_only_when_there_is_one(client, monkeypatch):
    report = {"title": "A row fails", "what_happened": "It fails.", "expected": "It works.", "error": ""}
    _provide(client, monkeypatch, ScriptedCurator(calls(("shortlist_report_bug", report)), DONE, DONE))

    with_one = _events(client.post("/api/assistant/ask", json=QUESTION))[-1]
    without = _events(client.post("/api/assistant/ask", json=QUESTION))[-1]

    assert (with_one["bug_report"], without["bug_report"]) == (report, None)
    assert with_one["private_report"] is False


def test_a_privacy_problem_reaches_the_panel_as_a_private_report(client, monkeypatch):
    _provide(client, monkeypatch, ScriptedCurator(calls(("shortlist_report_privately", {})), DONE))

    answer = _events(client.post("/api/assistant/ask", json=QUESTION))[-1]

    assert (answer["private_report"], answer["bug_report"]) == (True, None)


def test_the_browser_says_when_the_private_report_was_shown_before(client, monkeypatch):
    report = {"title": "A row fails", "what_happened": "It fails.", "expected": "It works.", "error": ""}
    _provide(client, monkeypatch, ScriptedCurator(calls(("shortlist_report_bug", report)), DONE))

    answer = _events(client.post("/api/assistant/ask", json={**QUESTION, "private_report": True}))[-1]

    assert answer["bug_report"] is None
