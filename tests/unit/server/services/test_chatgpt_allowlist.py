"""One person's ChatGPT plan must not serve anyone else: which code may build a client for it, and when."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

import shortlist
from shortlist.engine.curator import make_curator
from shortlist.engine.curator.base import PlanError
from shortlist.server.services.chatgpt import tokens
from shortlist.server.services.chatgpt.plan import PlanUse, plan_curator, plan_use
from shortlist.server.services.runs.context_builder import saved_curator
from shortlist.server.services.settings.validation import validate_values
from shortlist.server.services.themes.theme_rotation import authoring_tools
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services.chatgpt_support import app_state, connect, put

#: A module added here can spend the owner's plan. It must only do so for the owner's own request, or for a
#: scheduled row that is the same for everyone.
MAY_NAME_THE_PLAN = {
    "engine/curator/chatgpt.py",
    "server/api/chatgpt.py",
    "server/assistant/ask_routes.py",
    "server/services/agents/lists.py",
    "server/services/chatgpt/plan.py",
    "server/services/themes/theme_rotation.py",
}


@pytest.fixture
def state(sessions, tmp_path):
    return app_state(sessions, tmp_path)


def _names(tree: ast.AST) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
        elif isinstance(node, ast.alias):
            found.add(node.name.rsplit(".", 1)[-1])
        elif isinstance(node, ast.FunctionDef | ast.ClassDef):
            found.add(node.name)
    return found


def test_only_listed_modules_name_the_plan():
    root = Path(shortlist.__file__).parent
    naming = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if _names(ast.parse(path.read_text())) & {"plan_curator", "ChatGPTCurator"}
    }

    assert naming == MAY_NAME_THE_PLAN


@pytest.mark.parametrize(
    ("scope", "cause", "use"),
    [
        ("everyone", "owner", PlanUse.OWNER_LIST),
        ("everyone", "try", PlanUse.OWNER_LIST),
        ("everyone", "schedule", PlanUse.SCHEDULED_LIST),
        ("everyone", "event", None),
        ("everyone", "", None),
        ("everyone", "something-new", None),
        ("person", "owner", None),
        ("person", "try", None),
        ("person", "schedule", None),
        ("", "owner", None),
    ],
)
def test_plan_use_refuses_person_event_and_unknown(scope, cause, use):
    assert plan_use(scope, cause) is use


@pytest.mark.parametrize("cause", ["owner", "try"])
def test_a_script_with_the_api_token_needs_the_consent_a_schedule_does(cause):
    assert plan_use("everyone", cause, by_api_token=True) is PlanUse.SCHEDULED_LIST
    assert plan_use("person", cause, by_api_token=True) is None


@pytest.mark.parametrize(
    ("use", "background", "raises"),
    [
        (PlanUse.ASK, False, True),
        (PlanUse.OWNER_LIST, False, True),
        (PlanUse.SCHEDULED_LIST, True, True),
        # Never agreed to, so the API key was already what these use.
        (PlanUse.SCHEDULED_LIST, False, False),
    ],
)
def test_an_ended_sign_in_is_an_error_and_not_a_missing_plan(state, use, background, raises):
    connect(state, background=background)
    put(state, tokens.CONNECTION_KEY, json.dumps({"id_token": "x"}))

    if raises:
        with pytest.raises(PlanError, match="Sign in again"):
            plan_curator(state, use)
    else:
        assert plan_curator(state, use) is None


def test_provider_paths_get_nothing_from_a_connected_plan(state):
    connect(state, background=True)

    with state.sessions() as session:
        assert saved_curator(SettingsStore(session, state.secrets).get) is None
    assert authoring_tools(state).curator is None


def test_scheduled_needs_consent(state):
    connect(state)

    assert plan_curator(state, PlanUse.SCHEDULED_LIST) is None
    assert plan_curator(state, PlanUse.OWNER_LIST) is not None
    connect(state, background=True)
    assert plan_curator(state, PlanUse.SCHEDULED_LIST) is not None


def test_chatgpt_is_not_a_provider():
    with pytest.raises(ValueError, match="unknown curator provider"):
        make_curator("chatgpt")
    with pytest.raises(HTTPException):
        validate_values({"curator.provider": "chatgpt"})
