"""Which plan the owner has, what it may make, and forgetting it."""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import replace

import pytest
import respx

from shortlist.engine.curator.base import PlanError, UserText
from shortlist.engine.curator.chatgpt import ChatGPTCurator
from shortlist.server.services.chatgpt import oauth, tokens
from shortlist.server.services.plans import connection, conversation, curator, plan
from shortlist.server.services.plans.connection import Connection
from shortlist.server.services.plans.conversation import SignedOut, take_turn
from shortlist.server.services.plans.curator import ProgramCurator
from shortlist.server.services.plans.plan import Plan
from shortlist.server.services.plans.process import NotInstalled
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.settings_store import PLAN_CONNECTION_KEY, SettingsStore
from tests.log_support import captured_messages
from tests.unit.server.services import chatgpt_support
from tests.unit.server.services.plans.plans_support import TOOLS, alive, app_state, wait_until


@pytest.fixture
def state(sessions, tmp_path):
    return app_state(sessions, tmp_path)


def _store_says(state, question):
    with state.sessions() as session:
        return question(SettingsStore(session, state.secrets))


def _given(state, kind: str, in_use: bool) -> None:
    if kind == "chatgpt":
        chatgpt_support.connect(state, in_use=in_use)
        return
    if kind in ("claude", "ended"):
        connection.save(state, Connection("claude", "a@example.com", "opus", ended=kind == "ended"))
    if in_use:
        chatgpt_support.put(state, "curator.provider", "plan")


@pytest.mark.parametrize("in_use", [False, True])
@pytest.mark.parametrize("kind", ["none", "chatgpt", "claude", "ended"])
def test_what_each_kind_of_sign_in_is(state, kind, in_use):
    _given(state, kind, in_use)

    saved = _store_says(state, plan.saved_plan)

    expected = {
        "none": None,
        "chatgpt": Plan("chatgpt", "ChatGPT", True, "o@example.com", "", in_use),
        "claude": Plan("claude", "Claude", True, "a@example.com", "opus", in_use),
        "ended": Plan("claude", "Claude", False, "a@example.com", "opus", in_use),
    }[kind]
    assert saved == expected
    assert plan.plan_of(state) == expected
    assert plan.ai_ready(state) is (in_use and kind in ("chatgpt", "claude"))
    with state.sessions() as session:
        # The assistant asks with a store that reads no secrets.
        assert plan.chosen_id(SettingsStore(session)) == ("" if expected is None else expected.id)

    if kind == "ended":
        with pytest.raises(SignedOut):
            plan.plan_curator(state)
        return
    client = plan.plan_curator(state)
    kinds = {"chatgpt": ChatGPTCurator, "claude": ProgramCurator}
    assert client is None if kind == "none" else isinstance(client, kinds[kind])


def test_an_id_the_app_does_not_know_is_no_plan(state):
    with state.sessions() as session:
        SettingsStore(session, state.secrets).set(PLAN_CONNECTION_KEY, {"id": "made-up"})

    assert _store_says(state, plan.saved_plan) is None
    assert _store_says(state, plan.chosen_id) == ""
    assert plan.plan_curator(state) is None


def test_a_choice_another_version_saved_is_still_read(state):
    with state.sessions() as session:
        saved = {"id": "claude", "account": "owner@example.com", "made_up": 1}
        SettingsStore(session, state.secrets).set(PLAN_CONNECTION_KEY, saved)

    assert connection.load(state) == Connection("claude", "owner@example.com")


def test_a_plan_signed_out_of_a_moment_ago_says_so(state):
    connection.save(state, Connection("claude"))
    mine = plan.plan_of(state)
    connection.sign_out(state)

    for asks in (plan.test, lambda state: plan.models(state, mine)):
        with pytest.raises(PlanError, match="Sign in to a plan first"):
            asks(state)


def test_a_programs_client_remembers_that_its_company_ended_the_sign_in(state):
    connection.save(state, Connection("claude"))
    chatgpt_support.put(state, "curator.provider", "plan")
    # Nothing is installed, which the program's client takes as signed out.
    client = plan.plan_curator(state)

    with pytest.raises(SignedOut):
        client.complete("s", "u")

    assert plan.plan_of(state).connected is False


def test_an_old_clients_news_does_not_end_the_plan_signed_in_since(state):
    connection.save(state, Connection("codex"))

    connection.mark_ended(state, PROGRAMS["claude"])

    assert plan.plan_of(state).connected is True


def test_an_ended_sign_in_is_logged_once(state):
    connection.save(state, Connection("claude"))

    with captured_messages() as logged:
        connection.mark_ended(state, PROGRAMS["claude"])
        connection.mark_ended(state, PROGRAMS["claude"])

    assert plan.plan_of(state).connected is False
    assert sum("ended the sign-in" in line for line in logged) == 1


@pytest.mark.parametrize("kind", ["chatgpt", "claude"])
def test_choosing_a_model_and_putting_the_plan_in_use(state, kind):
    _given(state, kind, False)

    plan.choose(state, plan.plan_of(state), model="made-up-model")
    assert (plan.plan_of(state).model, plan.plan_of(state).in_use) == ("made-up-model", False)

    plan.choose(state, plan.plan_of(state), model=None, use=True)
    assert (plan.plan_of(state).model, plan.plan_of(state).in_use) == ("made-up-model", True)


def test_a_choice_for_a_plan_replaced_meanwhile_is_dropped(state):
    _given(state, "claude", False)
    before = plan.plan_of(state)
    connection.save(state, Connection("codex"))

    plan.choose(state, before, model="opus")

    assert _store_says(state, connection.read) == Connection("codex")


def _program_on_disk(state, monkeypatch, program_id: str, run) -> None:
    connection.save(state, Connection(program_id))
    connection.place_of(state, PROGRAMS[program_id]).home.mkdir(parents=True)
    monkeypatch.setattr(connection, "run_once", run)


@pytest.mark.parametrize(
    ("program_id", "answer", "told"),
    [
        ("claude", (0, ""), True),
        ("claude", (1, "failed"), False),
        ("claude", (-1, ""), False),
        ("claude", OSError("made up"), False),
        ("claude", NotInstalled("claude"), False),
        # Copilot has no command that signs out.
        ("copilot", None, False),
    ],
)
def test_signing_out_forgets_everything_and_says_whether_the_company_was_told(
    state, monkeypatch, program_id, answer, told
):
    asked: list = []

    def run(_program, _place, args):
        asked.append(args)
        if isinstance(answer, Exception):
            raise answer
        return answer

    _program_on_disk(state, monkeypatch, program_id, run)

    assert plan.sign_out(state) is told

    assert plan.plan_of(state) is None
    assert not (state.config_dir / "plans" / program_id).exists()
    assert asked == ([] if answer is None else [list(PROGRAMS[program_id].sign_out)])


@pytest.mark.parametrize(("status", "told"), [(200, True), (500, False)])
@respx.mock
def test_signing_out_of_chatgpt(state, status, told):
    chatgpt_support.connect(state)
    respx.post(oauth.REVOKE_URL).respond(status)

    assert plan.sign_out(state) is told

    assert plan.plan_of(state) is None


def test_signing_out_of_an_ended_chatgpt_sign_in_needs_no_telling(state):
    chatgpt_support.put(state, tokens.CONNECTION_KEY, json.dumps({"id_token": "x"}))

    assert plan.sign_out(state) is True
    assert plan.plan_of(state) is None


def test_signing_out_with_nothing_signed_in(state):
    assert plan.sign_out(state) is True


def test_removing_a_program_stops_what_it_is_working_on_first(state, fake):
    program = PROGRAMS["claude"]
    place = connection.place_of(state, program)
    fake.install(place)
    (place.root / "home").mkdir()
    turn = ProgramCurator(program, place, "").converse("s", [UserText("Build a row.")], TOOLS)
    [run] = fake.runs()

    assert connection.remove(state, program) is True

    assert not alive(run["pid"])
    assert turn.raw.waiting is False
    assert ["auth", "logout"] in fake.commands()
    assert not place.root.exists()


@pytest.mark.parametrize("meanwhile", ["signed-out", "another-account", "another-ai", "nothing"])
def test_a_request_that_waited_its_turn_looks_at_the_plan_again(
    threaded_sessions, tmp_path, fake, monkeypatch, meanwhile
):
    state = app_state(threaded_sessions, tmp_path)
    mine = Connection("claude", "a@example.com")
    connection.save(state, mine)
    chatgpt_support.put(state, "curator.provider", "plan")
    fake.install(connection.place_of(state, mine.program))
    client = plan.plan_curator(state)
    held = take_turn(mine.program)
    waiting = threading.Event()

    def wait_for_a_turn(program, **how):
        waiting.set()
        return take_turn(program, **how)

    monkeypatch.setattr(conversation, "take_turn", wait_for_a_turn)
    said: list[str] = []

    def ask() -> None:
        try:
            said.append(client.complete("You are a test.", "Hello"))
        except PlanError as error:
            said.append(str(error))

    asking = threading.Thread(target=ask)
    asking.start()
    assert waiting.wait(timeout=20)
    if meanwhile == "signed-out":
        with state.sessions() as session:
            SettingsStore(session, state.secrets).unset_in_transaction(PLAN_CONNECTION_KEY)
            session.commit()
    elif meanwhile == "another-account":
        connection.save(state, replace(mine, account="b@example.com"))
    elif meanwhile == "another-ai":
        chatgpt_support.put(state, "curator.provider", "anthropic")
    held.release()
    asking.join(timeout=20)

    if meanwhile == "nothing":
        assert said == ["ready"]
        return
    assert said == ["Your Claude plan changed while this waited. Try again."]
    assert fake.runs() == []
    take_turn(mine.program).release()


def test_a_request_stopped_by_signing_out_fetches_no_newer_program(state, fake, monkeypatch):
    program = PROGRAMS["claude"]
    place = connection.place_of(state, program)
    old = time.time() - 30 * 86400
    os.utime(fake.install(place), (old, old))
    monkeypatch.setattr(curator, "install", lambda *_args: pytest.fail("fetched again"))
    said: list[str] = []

    def ask() -> None:
        with pytest.raises(PlanError) as error:
            ProgramCurator(program, place, "").complete("You are a test.", "SILENT")
        said.append(str(error.value))

    asking = threading.Thread(target=ask)
    asking.start()
    wait_until(lambda: fake.runs())

    connection.remove(state, program)

    asking.join(timeout=10)
    assert said == ["You signed out of Claude."]
    assert not place.root.exists()


def test_a_program_that_stays_busy_still_loses_its_folder(state, fake, monkeypatch):
    monkeypatch.setattr(conversation, "_BUSY_S", 0.05)
    program = PROGRAMS["claude"]
    place = connection.place_of(state, program)
    fake.install(place)
    held = take_turn(program)

    assert connection.remove(state, program) is False

    assert not place.root.exists()
    assert fake.commands() == []
    assert conversation._queues[program.id].current is held
    held.release()
