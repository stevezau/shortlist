"""The plan as the one AI: everything that asks an AI asks it, and nothing asks the provider it replaced."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select

from shortlist.engine.breaker import TRIP_AFTER, Breaker
from shortlist.engine.curator.base import PlanError, PlanStopped
from shortlist.engine.curator.chatgpt import ChatGPTCurator
from shortlist.engine.picking.candidates import WebSearchRequest, gather_candidates
from shortlist.server import notifications
from shortlist.server.db.models import AgentRun, Run
from shortlist.server.services.agents import lists, rotation
from shortlist.server.services.chatgpt import tokens
from shortlist.server.services.plans import connection, conversation, sign_in
from shortlist.server.services.plans import plan as plan_module
from shortlist.server.services.plans.connection import Connection
from shortlist.server.services.plans.conversation import NoTurn, take_turn
from shortlist.server.services.plans.curator import ProgramCurator
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.services.runs import context_builder
from shortlist.server.services.sse import EventBus
from shortlist.server.services.themes.theme_rotation import authoring_tools
from shortlist.server.settings_store import SettingsStore
from tests.unit.engine.picking.candidates_support import FakeExtractingSearch, extracted, seed, web_profile
from tests.unit.server.services import chatgpt_support
from tests.unit.server.services.agents import lists_support
from tests.unit.server.services.plans.plans_support import app_state

#: ChatGPT's answer as its client gathers it.
REPLY = SimpleNamespace(output=[], status="completed", incomplete_details=None)


@pytest.fixture
def state(threaded_sessions, tmp_path):
    state = app_state(threaded_sessions, tmp_path)
    state.run_service = MagicMock()
    return state


def _old_provider(state) -> None:
    chatgpt_support.put(state, "curator.provider", "anthropic")
    chatgpt_support.put(state, "curator.api_key", "made-up-key")


def _switched(state, monkeypatch) -> None:
    """From a provider with a key to the plan, with any client for a provider an error."""
    _old_provider(state)
    chatgpt_support.connect(state)
    monkeypatch.setattr(context_builder, "make_curator", lambda *a, **k: pytest.fail(f"asked {a[0]}"))


def test_after_a_switch_nothing_builds_a_client_for_the_old_provider(state, monkeypatch):
    _switched(state, monkeypatch)

    clients = [
        context_builder.saved_curator(state),
        lists.agent_tools(state).curator,
        authoring_tools(state).curator,
    ]

    assert all(isinstance(client, ChatGPTCurator) for client in clients)


@pytest.mark.parametrize("cause", ["schedule", "event"])
def test_a_plan_makes_one_persons_list_without_being_asked(state, monkeypatch, tmp_path, cause):
    _switched(state, monkeypatch)
    scripted = lists_support.good()
    monkeypatch.setattr(plan_module, "ChatGPTCurator", lambda *_args: scripted)
    row_id, user_id = lists_support.seed(state.sessions, agent_scope="person", build="per_person")
    deps = replace(
        lists_support.deps(state.sessions, tmp_path, None),
        secrets=state.secrets,
        tools=lambda: lists.agent_tools(state),
    )

    rotation.attempt_list(deps, Breaker(), row_id, user_id, cause=cause)

    with state.sessions() as session:
        [run] = session.scalars(select(AgentRun)).all()
    assert (run.status, run.cause, run.user_id) == ("ok", cause, user_id)
    assert scripted.seen


def _build(state, monkeypatch) -> SimpleNamespace:
    """What a dry run is given, with no Plex behind it."""
    for key, value in {
        "plex.url": "http://plex.invalid",
        "plex.token": "tok",
        "llm_web.search_provider": "exa",
        "exa.apikey": "made-up-exa-key",
    }.items():
        chatgpt_support.put(state, key, value)
    fake = SimpleNamespace(machine_id="m", server_token_for=lambda _profile: None)
    for name in ("PlexClient", "PlexTvClient", "TmdbClient", "ShareTokenWatchSource"):
        monkeypatch.setattr(context_builder, name, lambda *a, **k: fake)
    monkeypatch.setattr(context_builder, "_refuse_a_different_server", lambda session, machine_id: None)
    monkeypatch.setattr(context_builder, "EngineContext", lambda **kw: SimpleNamespace(**kw))
    builder = context_builder.ContextBuilder(state.sessions, state.secrets, EventBus(), app_state=lambda: state)
    return builder.build(dry_run=True)


def test_a_run_with_a_plan_and_exa_asks_the_plan(state, monkeypatch, mock_tmdb):
    _switched(state, monkeypatch)
    ctx = _build(state, monkeypatch)
    asked: list[str] = []
    monkeypatch.setattr(ChatGPTCurator, "complete", lambda _self, system, user, **_: asked.append(user) or "[]")

    gather_candidates(
        mock_tmdb,
        [seed(1)],
        sources=["llm_web"],
        curator=ctx.curator,
        profile=web_profile(),
        search=FakeExtractingSearch(titles=extracted("Exa Pick")),
        web=WebSearchRequest(mode="exa"),
    )

    assert ctx.search.name == "exa"
    assert asked


@pytest.mark.parametrize("plan", ["chatgpt", "claude"])
def test_a_run_stops_asking_a_plan_that_takes_too_long_since_it_holds_up_every_plex_write(
    state, monkeypatch, fake, plan
):
    if plan == "chatgpt":
        chatgpt_support.connect(state)
        monkeypatch.setattr(ChatGPTCurator, "_request", lambda self, *_args, **_kwargs: self._token(False) and REPLY)
    else:
        fake.install(connection.place_of(state, PROGRAMS["claude"]))
        connection.save(state, Connection("claude", "o@example.com"))
        chatgpt_support.put(state, "curator.provider", "plan")
    now = [1000.0]
    monkeypatch.setattr(plan_module, "time", SimpleNamespace(monotonic=lambda: now[0]))
    ctx = _build(state, monkeypatch)
    ctx.cancelled = lambda: False

    # The hour starts with the first question, not when the run does.
    for later in (7200, 3599):
        now[0] += later
        ctx.curator.complete("s", "u")
    now[0] += 1
    with pytest.raises(PlanStopped, match="took too long, so the rest was done without it"):
        ctx.curator.complete("s", "u")

    assert "took too long" in ctx.curator.stopped


def test_a_program_plan_at_its_limit_is_not_started_again_in_the_same_run(state, fake):
    program = PROGRAMS["claude"]
    place = connection.place_of(state, program)
    fake.install(place)
    client = ProgramCurator(program, place, "")
    fake.steer(run="FAIL limit")

    for _ in range(3):
        with pytest.raises(PlanStopped, match="reached a limit"):
            client.complete("s", "u")

    assert len(fake.runs()) == 1
    assert "reached a limit" in client.stopped


def test_a_program_plan_that_keeps_failing_is_given_up_on(state, fake):
    program = PROGRAMS["claude"]
    place = connection.place_of(state, program)
    fake.install(place)
    client = ProgramCurator(program, place, "")

    refused = "FAIL refused"
    # The answer in between starts the count again.
    for how in (refused, refused, "", refused, refused, refused):
        assert not client.stopped
        fake.steer(run=how)
        with pytest.raises(PlanError) if how else nullcontext():
            client.complete("s", "u")
    with pytest.raises(PlanStopped, match="refused the request"):
        client.complete("s", "u")

    assert len(fake.runs()) == 6


def test_waiting_in_vain_for_a_busy_program_is_not_held_against_the_plan(state, fake, monkeypatch):
    program = PROGRAMS["claude"]
    place = connection.place_of(state, program)
    fake.install(place)
    client = ProgramCurator(program, place, "")
    monkeypatch.setattr(conversation, "_QUEUED_S", 0.01)
    held = take_turn(program)
    # Another thread's, or this one would be told at once that it has the program already.
    held.disown()

    for _ in range(4):
        with pytest.raises(NoTurn):
            client.complete("s", "u")
    held.release()

    assert client.complete("s", "u")


@pytest.mark.parametrize("change", ["another AI", "signed out"])
def test_a_run_stops_sending_to_chatgpt_once_the_owner_changes_the_ai(state, monkeypatch, change):
    chatgpt_support.connect(state)
    forced: list[bool] = []
    monkeypatch.setattr(tokens, "access_token", lambda _state, force: forced.append(force) or "made-up-token")
    client = context_builder.saved_curator(state)
    before = client._token(True)

    if change == "another AI":
        _old_provider(state)
    else:
        chatgpt_support.put(state, tokens.CONNECTION_KEY, "")

    assert before == "made-up-token"
    with pytest.raises(PlanStopped, match="You changed the AI"):
        client._token(False)
    assert forced == [True]


def test_a_list_a_plan_limit_stopped_says_so_and_is_not_an_outage(state, tmp_path):
    row_id, _ = lists_support.seed(state.sessions)
    limited = lists_support.good()
    limited.script = [PlanStopped("You've reached a limit of your plan.")]
    breaker = Breaker()
    for _ in range(TRIP_AFTER - 1):
        breaker.failed()

    outcome = rotation.attempt_list(
        lists_support.deps(state.sessions, tmp_path, limited), breaker, row_id, None, cause="event"
    )

    assert outcome == ("failed", "You've reached a limit of your plan.")
    assert breaker.open is False
    with state.sessions() as session:
        [run] = session.scalars(select(AgentRun)).all()
    assert (run.status, run.error) == ("failed", "You've reached a limit of your plan.")


def test_an_ended_sign_in_makes_every_call_of_a_run_fail_with_the_reason():
    unusable = plan_module.UnusablePlan(PlanError("Sign in again, please."))

    with pytest.raises(PlanStopped, match="Sign in again"):
        unusable.complete("s", "u")

    assert unusable.stopped == "Sign in again, please."


def test_a_run_reports_a_stopped_plan_once_among_its_failed_sources(state):
    with state.sessions() as session:
        stats = {"failed_sources": {"llm_web": 3}, "ai_stopped": "You've reached a limit of your plan."}
        session.add(Run(trigger="manual", status="ok", finished_at=datetime.now(UTC), stats=stats))
        session.commit()
        alert = notifications._sources_failed(session)

    assert alert["body"].count("You've reached a limit of your plan.") == 1


def _alerts(state) -> list[dict]:
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        return [
            alert
            for alert in notifications.build_notifications(session, store, "1.0.0", secrets=state.secrets)
            if alert["id"] == "plan-signed-out"
        ]


@pytest.mark.parametrize("cleared_by", ["signing-in", "another-ai"])
def test_one_alert_while_the_plan_in_use_is_signed_out(state, monkeypatch, cleared_by):
    monkeypatch.setattr(notifications, "check_for_update", lambda _version: None)
    connection.save(state, Connection("claude", ended=True))
    assert _alerts(state) == []  # Not the AI in use.
    chatgpt_support.put(state, "curator.provider", "plan")

    [alert] = _alerts(state)

    assert alert["title"] == "Claude signed you out, so AI features have stopped."
    assert (alert["action_url"], alert["dismissable"]) == ("/settings#connection-llm", False)
    if cleared_by == "signing-in":
        connection.save(state, Connection("claude"))
    else:
        chatgpt_support.put(state, "curator.provider", "anthropic")
    assert _alerts(state) == []


def test_an_ended_chatgpt_sign_in_raises_the_alert_too(state, monkeypatch):
    monkeypatch.setattr(notifications, "check_for_update", lambda _version: None)
    chatgpt_support.connect(state)
    chatgpt_support.put(state, tokens.CONNECTION_KEY, "{}")

    [alert] = _alerts(state)

    assert alert["title"] == "ChatGPT signed you out, so AI features have stopped."


@pytest.mark.parametrize("name", ["google", "grok"])
def test_startup_deletes_the_folders_of_plans_no_longer_offered(state, tmp_path, name):
    folder = state.config_dir / "plans" / name / "home"
    folder.mkdir(parents=True)
    (folder / "sign-in").write_text("made-up")
    other = state.config_dir / "plans" / "kept"
    other.mkdir()

    sign_in.clear_leftovers(state)

    assert not folder.parent.exists()
    assert other.exists()


def test_startup_does_not_follow_a_link_in_place_of_a_folder(state, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "precious").write_text("x")
    (state.config_dir / "plans").mkdir()
    (state.config_dir / "plans" / "grok").symlink_to(elsewhere)

    sign_in.clear_leftovers(state)

    assert (elsewhere / "precious").read_text() == "x"
