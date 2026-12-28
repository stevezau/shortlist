"""Agent rows with the owner's ChatGPT plan connected: which list uses it, and which is never started."""

from __future__ import annotations

import json
from dataclasses import replace
from functools import partial

import pytest
from sqlalchemy import select

from shortlist.engine.breaker import Breaker
from shortlist.engine.curator.base import PlanError
from shortlist.engine.curator.chatgpt import SIGN_IN_AGAIN
from shortlist.server.db.models import AgentRun, Collection, Event, User
from shortlist.server.services.agents import lists, rotation
from shortlist.server.services.chatgpt import tokens
from shortlist.server.services.chatgpt.plan import PlanUse, makes_scheduled_lists, plan_curator
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services.agents.lists_support import NOW, Secrets, deps, good, seed
from tests.unit.server.services.chatgpt_support import connect, put


@pytest.fixture
def sessions(threaded_sessions):
    return threaded_sessions


class State:
    def __init__(self, sessions) -> None:
        self.sessions = sessions
        self.secrets = Secrets()


def _runs(sessions) -> list[AgentRun]:
    with sessions() as session:
        return list(session.scalars(select(AgentRun)))


def test_a_mixed_pass_uses_the_plan_only_for_the_row_for_everyone(sessions, tmp_path):
    seed(sessions)
    with sessions() as session:
        session.add(
            Collection(
                slug="each",
                name="✨ {theme}",
                theme_mode="agent",
                agent_scope="person",
                agent_prompt="Something new.",
                build="per_person",
                media="movie",
                enabled=True,
            )
        )
        session.commit()
    plan_client, keyed = good("From the plan"), good("From the key")
    uses: list[PlanUse] = []

    def plan(use: PlanUse):
        uses.append(use)
        return plan_client

    rotation.rotate_agent_rows(replace(deps(sessions, tmp_path, keyed), plan=plan), now=NOW, dry_run=False)

    assert uses == [PlanUse.SCHEDULED_LIST]
    assert len(plan_client.seen) == 2
    assert len(keyed.seen) == 2


@pytest.mark.parametrize("ended", [False, True])
@pytest.mark.parametrize("background", [None, False, True])
def test_what_an_approval_says_makes_scheduled_lists_is_what_makes_them(sessions, background, ended):
    state = State(sessions)
    if background is not None:
        connect(state, background=background)
        if ended:
            put(state, tokens.CONNECTION_KEY, json.dumps({"access_token": "old"}))

    try:
        on_plan = plan_curator(state, PlanUse.SCHEDULED_LIST) is not None
    except PlanError:
        on_plan = True  # The list stops until the owner signs in again. It never falls back to the key.

    with sessions() as session:
        assert makes_scheduled_lists(SettingsStore(session, state.secrets)) is on_plan


def test_an_event_refresh_with_only_the_plan_records_no_failed_run(sessions, tmp_path):
    row_id, _ = seed(sessions)
    state = State(sessions)
    connect(state, background=True)
    bare = replace(deps(sessions, tmp_path, None), unusable=partial(lists.unusable, state))

    outcome = rotation.attempt_list(bare, Breaker(), row_id, None, cause="event")

    assert outcome == ("no_ai", lists.NEEDS_KEY)
    assert _runs(sessions) == []


@pytest.mark.parametrize(
    ("scope", "cause", "background", "says"),
    [
        ("everyone", "owner", False, ""),
        ("everyone", "schedule", True, ""),
        ("everyone", "schedule", False, lists.NEEDS_CONSENT),
        ("person", "owner", True, lists.NEEDS_KEY_PERSON),
    ],
)
def test_what_the_plan_alone_can_make(sessions, scope, cause, background, says):
    state = State(sessions)
    connect(state, background=background)

    assert lists.unusable(state, scope, cause) == says


@pytest.mark.parametrize(
    ("scope", "cause", "says"),
    [("everyone", "owner", SIGN_IN_AGAIN), ("everyone", "schedule", SIGN_IN_AGAIN), ("person", "schedule", "")],
)
def test_an_ended_sign_in_does_not_move_the_list_to_the_api_key(sessions, tmp_path, scope, cause, says):
    row_id, _ = seed(sessions, agent_scope=scope, build="shared" if scope == "everyone" else "per_person")
    state = State(sessions)
    connect(state, background=True)
    put(state, tokens.CONNECTION_KEY, json.dumps({"id_token": "x"}))
    put(state, "curator.provider", "anthropic")
    keyed = good()

    assert lists.unusable(state, scope, cause) == says
    if says:
        with sessions() as session:
            brief = lists.brief_of(session, state.secrets, session.get(Collection, row_id))
        made = lists.ask_agent(
            replace(deps(sessions, tmp_path, keyed), plan=partial(plan_curator, state)), brief, None, cause=cause
        )
        assert (made.error, keyed.seen) == (says, [])


def test_a_script_with_the_api_token_needs_the_schedule_consent(sessions):
    state = State(sessions)
    connect(state)

    assert lists.unusable(state, "everyone", "owner", by_api_token=True) == lists.NEEDS_CONSENT
    assert lists.unusable(state, "everyone", "owner") == ""


def test_an_api_key_means_nothing_is_skipped(sessions):
    state = State(sessions)
    connect(state)
    with sessions() as session:
        SettingsStore(session, state.secrets).set("curator.provider", "anthropic")

    assert lists.unusable(state, "person", "event") == ""


def test_a_plan_limit_is_shown_and_does_not_count_as_the_provider_failing(sessions, tmp_path):
    row_id, _ = seed(sessions)
    limited = good()
    limited.script = [PlanError("You've reached a ChatGPT plan usage limit.")]
    breaker = Breaker()

    outcome = rotation.attempt_list(
        replace(deps(sessions, tmp_path, None), plan=lambda _use: limited), breaker, row_id, None, cause="owner"
    )

    assert outcome == ("failed", "You've reached a ChatGPT plan usage limit.")
    assert breaker.open is False
    run = _runs(sessions)[0]
    assert (run.status, run.error) == ("failed", "You've reached a ChatGPT plan usage limit.")


def test_a_row_nothing_can_make_is_said_once_a_pass_not_once_a_person(sessions, tmp_path):
    row_id, _ = seed(sessions, agent_scope="person", build="per_person")
    with sessions() as session:
        session.add(User(plex_account_id=2, username="Milo Vance", slug="milo", enabled=True, user_type="shared"))
        session.commit()
    nothing = replace(deps(sessions, tmp_path, None), unusable=lambda _scope, _cause: SIGN_IN_AGAIN)

    outcomes = rotation.rotate_agent_rows(nothing, now=NOW)

    assert [o.action for o in outcomes] == ["kept", "kept"]
    with sessions() as session:
        audits = list(session.scalars(select(Event).where(Event.scope == "agent.list")))
    assert [(a.message["collection_id"], a.message.get("user_id")) for a in audits] == [(row_id, None)]
