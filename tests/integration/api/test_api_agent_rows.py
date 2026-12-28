"""AI agent rows through the API: creating one, trying it, making a list and asking for changes."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from shortlist.server.api import agent_rows
from shortlist.server.db.models import AgentRun, Collection, Theme, ThemeHistory, User
from shortlist.server.services import jobs
from shortlist.server.services.agents import lists
from shortlist.server.settings_store import SettingsStore
from tests.integration.api.api_runs_support import wait_for_run
from tests.unit.engine.agent.support import SIX, ScriptedCurator, build, library_table, search
from tests.unit.server.services.chatgpt_support import connect

ROW = {
    "name": "✨ {theme}",
    "build": "shared",
    "theme_mode": "agent",
    "agent_prompt": "What people are talking about.",
    "agent_tools": ["trending"],
}


@pytest.fixture
def agent(monkeypatch, tmp_path) -> ScriptedCurator:
    """A scripted model and an indexed library in place of the real ones."""
    curator = ScriptedCurator(search(), build(SIX))
    table = library_table(tmp_path)

    def deps(state, **_):
        return lists.AgentDeps(
            state.sessions, state.secrets, lambda: lists.AgentTools(curator=curator), table, lambda s, u: None
        )

    monkeypatch.setattr(lists, "deps_from", deps)
    return curator


@pytest.fixture
def builds(client: TestClient, monkeypatch) -> AsyncMock:
    """Stands in for the run that builds a row once its new list is made."""
    start = AsyncMock(return_value=1)
    monkeypatch.setattr(client.app.state.run_service, "start_run", start)
    return start


def create(client: TestClient, **values) -> dict:
    response = client.post("/api/collections", json=ROW | values)
    assert response.status_code == 201, response.text
    return response.json()


def test_an_agent_row_is_created_and_read_back(client: TestClient):
    row = create(client)

    assert (row["theme_mode"], row["agent_scope"], row["agent_max_steps"], row["theme_id"]) == (
        "agent",
        "everyone",
        10,
        None,
    )


@pytest.mark.parametrize(
    "values",
    [
        {"agent_prompt": "short"},
        {"build": "per_person"},
        {"agent_scope": "person"},
        {"agent_max_steps": 3},
        {"agent_max_tokens": 10},
        {"agent_max_steps": 31},
        {"agent_max_searches": 21},
        {"agent_history": 9},
        {"agent_history": 201},
        {"agent_tools": ["watchlist"]},
        {"agent_tools": ["everything"]},
        {"seasons": ["christmas"]},
    ],
)
def test_an_agent_row_that_cannot_work_is_refused(client: TestClient, values):
    assert client.post("/api/collections", json=ROW | values).status_code == 422


def test_changing_who_it_is_for_drops_the_list(client: TestClient, agent, builds):
    row = create(client)
    client.post(f"/api/collections/{row['id']}/agent-runs")

    saved = client.patch(f"/api/collections/{row['id']}", json={"name": row["name"], "theme_id": None}).json()
    moved = client.patch(
        f"/api/collections/{row['id']}", json={"name": row["name"], "agent_scope": "person", "build": "per_person"}
    )

    assert saved["theme_id"] is not None and saved["theme_mode"] == "agent"
    assert moved.status_code == 200, moved.text
    assert moved.json()["theme_id"] is None


def test_changing_what_the_row_does_ends_the_lists_people_had(client: TestClient, agent):
    row = create(client, agent_scope="person", build="per_person")
    with client.app.state.sessions() as session:
        user = User(plex_account_id=901, username="sam", slug="sam", enabled=True)
        theme = Theme(slug="space-shows", name="Space shows", brief="", origin="ai")
        session.add_all([user, theme])
        session.flush()
        for state in ("current", "next"):
            session.add(
                ThemeHistory(
                    collection_id=row["id"],
                    user_id=user.id,
                    theme_id=theme.id,
                    theme_name=theme.name,
                    state=state,
                    started_at=datetime(2026, 12, 20, tzinfo=UTC),
                )
            )
        session.commit()

    kept = client.patch(f"/api/collections/{row['id']}", json={"name": row["name"], "size": 12})
    with client.app.state.sessions() as session:
        before = sorted(session.scalars(select(ThemeHistory.state)))
    moved = client.patch(
        f"/api/collections/{row['id']}", json={"name": row["name"], "agent_scope": "everyone", "build": "shared"}
    )

    assert (kept.status_code, moved.status_code) == (200, 200), moved.text
    assert before == ["current", "next"]
    with client.app.state.sessions() as session:
        assert list(session.scalars(select(ThemeHistory.state))) == ["past"]


def test_make_a_list_now_then_read_what_was_looked_up(client: TestClient, agent, builds):
    row = create(client)

    started = client.post(f"/api/collections/{row['id']}/agent-runs")

    assert started.status_code == 202, started.text
    (run,) = client.get(f"/api/collections/{row['id']}/agent-runs").json()["runs"]
    assert (run["id"], run["status"], run["cause"]) == (started.json()["run_ids"][0], "ok", "owner")
    assert [step["tool"] for step in run["steps"]] == ["search_library", "build_row"]
    assert [len(step["names"]) for step in run["steps"]] == [12, 0]
    assert run["steps"][0]["names"][0] == "Film 1 (2001)"
    assert len(run["picks"]) == 6
    builds.assert_awaited_once_with(
        trigger="manual", dry_run=False, user_ids=None, collection_ids=[row["id"]], by_api_token=False
    )


def test_a_list_that_could_not_be_made_builds_nothing(client: TestClient, agent, builds):
    agent.script.clear()
    agent.script.append(build(["m1"]))
    agent.script.append(build(["m1"]))

    client.post(f"/api/collections/{create(client)['id']}/agent-runs")

    builds.assert_not_awaited()


@pytest.mark.parametrize(("dry_run", "made"), [(False, ["owner"]), (True, [])])
def test_run_now_on_a_row_with_no_list_makes_one_first(client: TestClient, agent, dry_run, made):
    row = create(client)

    started = client.post("/api/runs", json={"collection_ids": [row["id"]], "dry_run": dry_run})
    wait_for_run(client, started.json()["run_id"])

    with client.app.state.sessions() as session:
        assert list(session.scalars(select(AgentRun.cause))) == made


def test_try_it_saves_no_row(client: TestClient, agent):
    with client.app.state.sessions() as session:
        before = session.query(Collection).count()

    started = client.post("/api/agent-rows/try", json={"prompt": "What people are talking about."})

    assert started.status_code == 202, started.text
    run = client.get(f"/api/agent-rows/runs/{started.json()['run_id']}").json()
    assert (run["status"], run["collection_id"], run["cause"]) == ("ok", None, "try")
    with client.app.state.sessions() as session:
        assert session.query(Collection).count() == before


def test_a_paused_row_cannot_be_tried(client: TestClient, agent):
    row = create(client)
    with client.app.state.sessions() as session:
        session.get(Collection, row["id"]).ai_paused = True
        session.commit()

    refused = client.post("/api/agent-rows/try", json={"collection_id": row["id"], "prompt": "What people talk about."})

    assert refused.status_code == 409 and "paused" in refused.json()["detail"]
    assert agent.seen == []


def test_trying_a_persons_row_needs_a_person(client: TestClient, agent):
    body = {"prompt": "What people are talking about.", "scope": "person"}

    assert client.post("/api/agent-rows/try", json=body).status_code == 422


def test_changes_are_added_and_removed(client: TestClient):
    url = f"/api/collections/{create(client)['id']}/agent-changes"

    added = client.post(url, json={"text": "  Shorter   films  "}).json()["changes"]
    left = client.delete(url, params={"added_at": added[0]["added_at"]}).json()["changes"]

    assert [c["text"] for c in added] == ["Shorter films"]
    assert left == []


def test_the_status_says_what_is_missing(client: TestClient):
    status = client.get("/api/agent-rows/status").json()

    assert status == {
        "ai_ready": False,
        "plan_ready": False,
        "plan_scheduled": False,
        "web_search_available": False,
        "trending_available": False,
        "library_indexed": False,
        "popular_available": False,
        "requests_on": False,
    }


def test_try_it_uses_the_rows_size_and_limits(client: TestClient, agent):
    body = {"prompt": "What people are talking about.", "size": 8, "min_year": 2007}

    started = client.post("/api/agent-rows/try", json=body)

    run = client.get(f"/api/agent-rows/runs/{started.json()['run_id']}").json()
    assert run["status"] == "failed", "the script's ids are all from before 2007, so none was handed out"
    assert "8" in agent.seen[0][0]


def test_try_it_refuses_reversed_years(client: TestClient, agent):
    body = {"prompt": "What people are talking about.", "min_year": 2010, "max_year": 2000}

    assert client.post("/api/agent-rows/try", json=body).status_code == 422


def test_the_new_fields_are_saved_and_read_back(client: TestClient):
    values = {
        "agent_history": 200,
        "agent_max_searches": 20,
        "agent_max_steps": 30,
        "agent_ask_missing": True,
        "agent_tools": ["popular", "similar"],
    }

    row = create(client, **values)

    assert {key: row[key] for key in values} == values


@pytest.mark.parametrize(
    "values",
    [{"history": 9}, {"history": 201}, {"max_searches": 0}, {"max_steps": 31}, {"watched_pct": 2}, {"tools": ["x"]}],
)
def test_a_try_refuses_values_out_of_range(client: TestClient, agent, values):
    body = {"prompt": "What people are talking about."} | values

    assert client.post("/api/agent-rows/try", json=body).status_code == 422


def _stop(client: TestClient, row: dict, stop: str) -> None:
    with client.app.state.sessions() as session:
        if stop == "paused":
            SettingsStore(session, client.app.state.secrets).set("paused_all", True)
        else:
            session.get(Collection, row["id"]).enabled = False
            session.commit()


def test_no_list_is_made_while_everyone_is_paused(client: TestClient, agent, builds):
    row = create(client)
    _stop(client, row, "paused")

    refused = client.post(f"/api/collections/{row['id']}/agent-runs")

    assert refused.status_code == 409
    assert "Everyone is paused" in refused.json()["detail"]
    assert client.get(f"/api/collections/{row['id']}/agent-runs").json()["runs"] == []
    builds.assert_not_awaited()


@pytest.mark.parametrize("stop", ["paused", "row off"])
def test_a_new_list_is_not_built_once_runs_are_paused_or_the_row_is_off(
    client: TestClient, agent, builds, stop, monkeypatch
):
    row = create(client)
    make = agent_rows._make_locked

    def make_then_stop(*args):
        made = make(*args)
        _stop(client, row, stop)
        return made

    monkeypatch.setattr(agent_rows, "_make_locked", make_then_stop)

    assert client.post(f"/api/collections/{row['id']}/agent-runs").status_code == 202

    (run,) = client.get(f"/api/collections/{row['id']}/agent-runs").json()["runs"]
    assert run["status"] == "ok"
    builds.assert_not_awaited()


def test_plex_jobs_go_on_while_a_run_only_asks_the_ai_for_lists(client: TestClient, agent, monkeypatch):
    service = client.app.state.run_service
    busy = []
    real = service._make_missing_lists

    def watched(*args, **kwargs):
        busy.append((service.is_running(), jobs._plex_busy(client.app.state)))
        return real(*args, **kwargs)

    monkeypatch.setattr(service, "_make_missing_lists", watched)
    row = create(client)

    run_id = client.post("/api/runs", json={"dry_run": False, "collection_ids": [row["id"]]}).json()["run_id"]
    wait_for_run(client, run_id)

    assert busy == [(True, False)]
    assert service.making_lists is False


@pytest.mark.parametrize("by_script", [True, False])
def test_a_scripts_run_does_not_use_the_chatgpt_plan_for_a_first_list_without_consent(client: TestClient, by_script):
    """The owner pressing Run now may use their plan. A script with the API token needs what a schedule does."""
    state = client.app.state
    connect(state, background=False)
    row = create(client)
    token = client.post("/api/system/api-token").json()["token"]

    answer = client.post(
        "/api/runs",
        json={"dry_run": False, "collection_ids": [row["id"]]},
        headers={"Authorization": f"Bearer {token}"} if by_script else {},
    )
    wait_for_run(client, answer.json()["run_id"])

    with state.sessions() as session:
        tried = session.scalars(select(AgentRun)).all()
    assert len(tried) == (0 if by_script else 1)
    log = client.get(f"/api/runs/{answer.json()['run_id']}/log").text
    assert (lists.NEEDS_CONSENT in log) is by_script


def test_the_instructions_shown_say_the_language_rows_are_named_in(client: TestClient):
    assert "Write the name in" not in client.get("/api/agent-rows/instructions").json()["text"]

    assert client.put("/api/settings", json={"values": {"row.language": "da"}}).status_code == 200

    assert "Write the name in Danish." in client.get("/api/agent-rows/instructions").json()["text"]
