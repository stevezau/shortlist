"""The plan routes: the owner's browser only, and no answer carries a token or what was pasted."""

from __future__ import annotations

import threading

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from shortlist.server.auth import SESSION_COOKIE
from shortlist.server.services.chatgpt import oauth
from shortlist.server.services.plans import connection, conversation, install, process
from shortlist.server.services.plans.connection import Connection
from tests.unit.server.services import chatgpt_support
from tests.unit.server.services.plans.plans_support import PROGRAM_IDS, Fake, wait_until

ROUTES = [
    ("GET", "/api/plans", None),
    ("POST", "/api/plans/claude/sign-in", None),
    ("GET", "/api/plans/sign-in", None),
    ("POST", "/api/plans/sign-in/code", {"code": "a#b"}),
    ("DELETE", "/api/plans/sign-in", None),
    ("PUT", "/api/plans/current", {"model": "opus"}),
    ("GET", "/api/plans/current/models", None),
    ("POST", "/api/plans/current/test", None),
    ("POST", "/api/plans/current/sign-out", None),
]
PASTED = "the-pasted-code#made-up"


@pytest.fixture
def fake(tmp_path, monkeypatch) -> Fake:
    fake = Fake(tmp_path)

    def put_in_place(_program, place, on_percent=lambda _percent: None):
        on_percent(50)
        return install.installed(place) or fake.install(place)

    monkeypatch.setattr(install, "install", put_in_place)
    monkeypatch.setattr(install, "arch", lambda: "x64")
    monkeypatch.setattr(process, "confined", lambda command, _folder: command)
    monkeypatch.setattr(conversation, "_queues", {})
    return fake


@pytest.fixture(autouse=True)
def _no_sign_in_left_running(client: TestClient):
    yield
    client.delete("/api/plans/sign-in")
    for thread in threading.enumerate():
        if thread.name.startswith("plan-sign-in-"):
            thread.join(timeout=20)


def _connect(client: TestClient, fake: Fake, program_id: str = "claude", **fields) -> None:
    state = client.app.state
    program = connection.PROGRAMS[program_id]
    place = connection.place_of(state, program)
    process.make_folders(program, place)
    fake.install(place)
    (place.home / "signed-in").write_text("yes")
    connection.save(state, Connection(program_id, "owner@example.com", **fields))


def _phase(client: TestClient, phase: str) -> dict:
    wait_until(lambda: client.get("/api/plans/sign-in").json()["phase"] in (phase, "failed", "done"))
    said = client.get("/api/plans/sign-in").json()
    assert said["phase"] == phase, said
    return said


@pytest.mark.parametrize(("method", "path", "body"), ROUTES)
def test_only_the_owners_browser_may_use_a_route(client: TestClient, fake, method, path, body):
    token = client.post("/api/system/api-token").json()["token"]
    client.cookies.delete(SESSION_COOKIE)

    signed_out = client.request(method, path, json=body)
    script = client.request(method, path, json=body, headers={"Authorization": f"Bearer {token}"})

    assert (signed_out.status_code, script.status_code) == (401, 403)
    assert fake.seen() == []


def test_every_route_is_in_the_list(client: TestClient):
    paths = client.app.openapi()["paths"]
    listed = {(method, path.replace("claude", "{plan_id}")) for method, path, _ in ROUTES}

    assert listed == {(m.upper(), path) for path, ms in paths.items() if path.startswith("/api/plans") for m in ms}


def test_the_choices_and_nothing_signed_in(client: TestClient, fake):
    said = client.get("/api/plans").json()

    assert [(c["id"], c["available"], c["pastes_code"]) for c in said["choices"]] == [
        ("chatgpt", True, True),
        ("codex", True, False),
        ("claude", True, True),
        ("copilot", True, False),
    ]
    assert said["choices"][0]["download_mb"] == 0
    assert all(c["download_mb"] > 100 for c in said["choices"][1:])
    assert {c["id"]: c["other_way_to"] for c in said["choices"] if c["other_way_to"]} == {"chatgpt": "codex"}
    assert (said["plan"], said["sign_in"]) == (None, None)
    assert client.get("/api/plans/sign-in").json() is None


def test_a_machine_without_programs_offers_only_chatgpt(client: TestClient, monkeypatch):
    monkeypatch.setattr(install, "arch", lambda: None)

    choices = client.get("/api/plans").json()["choices"]
    assert [(c["id"], c["available"]) for c in choices] == [
        ("chatgpt", True),
        ("claude", False),
        ("copilot", False),
    ]
    assert choices[0]["other_way_to"] == ""
    refused = client.post("/api/plans/claude/sign-in")
    assert (refused.status_code, refused.json()["detail"]) == (409, "Claude has no program for this kind of server.")
    assert client.post("/api/plans/chatgpt/sign-in").status_code == 202


def test_a_plan_shortlist_does_not_know_is_404(client: TestClient):
    assert client.post("/api/plans/made-up/sign-in").status_code == 404


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [route for route in ROUTES if route[1].startswith("/api/plans/current") and "sign-out" not in route[1]],
)
def test_there_is_nothing_to_change_before_signing_in(client: TestClient, method, path, body):
    answer = client.request(method, path, json=body)

    assert (answer.status_code, answer.json()["detail"]) == (409, "Sign in to a plan first.")


def test_signing_in_from_start_to_end_answers_with_no_secret(client: TestClient, fake):
    started = client.post("/api/plans/claude/sign-in")
    assert (started.status_code, started.json()["id"]) == (202, "claude")
    waiting = _phase(client, "waiting")
    assert waiting["url"].startswith("https://claude.com/")

    half = client.post("/api/plans/sign-in/code", json={"code": "half-a-made-up-code"})
    assert half.status_code == 422
    assert "half-a-made-up-code" not in half.text

    pasted = client.post("/api/plans/sign-in/code", json={"code": PASTED})
    assert pasted.status_code == 200
    _phase(client, "done")

    everything = [pasted.text, client.get("/api/plans").text, client.get("/api/plans/sign-in").text]
    assert PASTED not in "".join(everything)
    assert client.get("/api/plans").json()["plan"] == {
        "id": "claude",
        "title": "Claude",
        "connected": True,
        "account": "owner@example.com",
        "model": "",
        "in_use": True,
    }
    again = client.post("/api/plans/sign-in/code", json={"code": PASTED})
    assert again.status_code == 422
    assert PASTED not in again.text


@pytest.mark.parametrize("body", [{}, {"code": ""}, {"code": "   "}, {"code": "x" * 4001}, {"code": "a", "more": 1}])
def test_a_badly_formed_paste_is_refused_without_being_repeated(client: TestClient, body):
    answer = client.post("/api/plans/sign-in/code", json=body)

    assert answer.status_code == 422
    assert "x" * 100 not in answer.text


def test_cancelling_forgets_the_sign_in(client: TestClient, fake):
    client.post("/api/plans/claude/sign-in")
    _phase(client, "waiting")

    assert client.delete("/api/plans/sign-in").status_code == 204

    assert client.get("/api/plans/sign-in").json() is None


@pytest.mark.parametrize("program_id", PROGRAM_IDS)
def test_the_model_use_models_and_test_of_a_program_plan(client: TestClient, fake, program_id):
    _connect(client, fake, program_id)
    assert client.get("/api/plans").json()["plan"]["in_use"] is False
    assert client.put("/api/settings", json={"values": {"curator.provider": "openai"}}).status_code == 200

    changed = client.put("/api/plans/current", json={"model": "made-up-model", "use": True}).json()
    assert (changed["plan"]["model"], changed["plan"]["in_use"]) == ("made-up-model", True)
    assert client.get("/api/settings").json()["curator.provider"] == "plan"

    models = client.get("/api/plans/current/models")
    assert models.status_code == 200
    assert models.json() and all(m["id"] == m["name"] for m in models.json())

    title = changed["plan"]["title"]
    assert client.post("/api/plans/current/test").json() == {"ok": True, "message": f"{title} answered."}
    fake.steer(run="FAIL limit")
    said = client.post("/api/plans/current/test").json()
    assert said["ok"] is False
    assert "PROGRAM-WORDS" not in said["message"]


def test_an_ended_sign_in_cannot_be_put_in_use_and_says_why_it_fails(client: TestClient, fake):
    _connect(client, fake, ended=True)

    refused = client.put("/api/plans/current", json={"use": True})
    assert (refused.status_code, refused.json()["detail"]) == (409, "Sign in to Claude again first.")
    assert client.post("/api/plans/current/test").json()["ok"] is False
    models = client.get("/api/plans/current/models")
    assert models.status_code == 409
    assert "Sign in again" in models.json()["detail"]


@pytest.mark.parametrize("body", [{"model": "x" * 201}, {"background": True}, {"account": "someone"}])
def test_a_change_that_is_not_one_is_refused(client: TestClient, fake, body):
    _connect(client, fake)

    assert client.put("/api/plans/current", json=body).status_code == 422


@respx.mock
def test_chatgpt_signs_in_and_out_without_a_token_in_any_answer(client: TestClient):
    started = client.post("/api/plans/chatgpt/sign-in").json()
    assert (started["id"], started["phase"]) == ("chatgpt", "waiting")
    query = httpx.URL(started["url"]).params
    respx.post(oauth.TOKEN_URL).respond(200, json=chatgpt_support.token_response(query["nonce"]))
    respx.get(oauth.JWKS_URL).respond(200, json=chatgpt_support.JWKS)
    respx.post(oauth.REVOKE_URL).respond(200)
    fields = {"code": "made-up-code", "state": query["state"], "client_id": chatgpt_support.CLIENT_ID}

    wrong = client.post("/api/plans/sign-in/code", json={"code": "https://example.test/?code=made-up-code"})
    assert (wrong.status_code, wrong.json()["detail"]) == (422, oauth.WRONG_ADDRESS)
    done = client.post("/api/plans/sign-in/code", json={"code": f"{oauth.REDIRECT_URI}?{httpx.QueryParams(fields)}"})
    assert done.json()["phase"] == "done"

    seen = done.text + client.get("/api/plans").text
    for secret in (chatgpt_support.ACCESS, chatgpt_support.REFRESH, "made-up-code"):
        assert secret not in seen
    assert client.get("/api/plans").json()["plan"]["account"] == "o@example.com"
    assert client.post("/api/plans/current/sign-out").json() == {"revoked": True}
    assert client.get("/api/plans").json()["plan"] is None


@pytest.mark.parametrize(("program_id", "revoked"), [("claude", True), ("copilot", False)])
def test_signing_out_says_whether_the_company_was_told(client: TestClient, fake, program_id, revoked):
    _connect(client, fake, program_id)
    client.post("/api/plans/codex/sign-in")

    assert client.post("/api/plans/current/sign-out").json() == {"revoked": revoked}

    said = client.get("/api/plans").json()
    assert (said["plan"], said["sign_in"]) == (None, None)


@pytest.mark.parametrize(
    "values",
    [{"chatgpt.consent": {"background": True}}, {"plans.program": {"id": "claude"}}],
)
def test_a_plan_cannot_be_signed_in_through_settings(client: TestClient, values):
    assert client.put("/api/settings", json={"values": values}).status_code == 422
    assert client.get("/api/plans").json()["plan"] is None


def test_the_plan_cannot_be_chosen_in_settings_before_signing_in(client: TestClient):
    answer = client.put("/api/settings", json={"values": {"curator.provider": "plan"}})

    assert (answer.status_code, answer.json()["detail"]) == (
        422,
        "Sign in to an AI plan first, under Settings, Connections.",
    )


def test_choosing_another_ai_keeps_the_plan_and_signing_out_of_the_plan_in_use_leaves_none(client: TestClient, fake):
    _connect(client, fake)

    assert client.put("/api/settings", json={"values": {"curator.provider": "openai"}}).status_code == 200
    assert client.get("/api/plans").json()["plan"]["in_use"] is False
    assert client.put("/api/settings", json={"values": {"curator.provider": "plan"}}).status_code == 200

    client.post("/api/plans/current/sign-out")

    assert client.get("/api/settings").json()["curator.provider"] == "none"
