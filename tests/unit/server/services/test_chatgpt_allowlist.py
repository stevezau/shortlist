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
from shortlist.server.services.plans import connection
from shortlist.server.services.plans.plan import plan_curator
from shortlist.server.services.runs.context_builder import saved_curator
from shortlist.server.services.settings.validation import validate_values
from shortlist.server.services.themes.theme_rotation import authoring_tools
from tests.unit.server.services.chatgpt_support import app_state, connect, put

#: A module added here can spend the owner's plan. It must reach it only when the plan is the saved AI, or for the
#: owner's own test and model list.
MAY_NAME_THE_PLAN = {
    "engine/curator/chatgpt.py",
    "server/services/plans/plan.py",
    "server/services/runs/context_builder.py",
}


@pytest.fixture
def state(sessions, tmp_path):
    state = app_state(sessions, tmp_path)
    state.config_dir = tmp_path
    return state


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


def _modules_naming(*names: str) -> set[str]:
    root = Path(shortlist.__file__).parent
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*.py")
        if _names(ast.parse(path.read_text())) & set(names)
    }


def test_only_listed_modules_name_the_plan():
    assert _modules_naming("plan_curator", "ChatGPTCurator") == MAY_NAME_THE_PLAN


def test_only_the_owners_own_requests_ask_the_owners_ai():
    """Each of these is a route that takes the owner's browser session and nothing else (`require_browser_owner`)."""
    assert _modules_naming("owner_curator") == {
        "server/api/email_template.py",
        "server/api/row_ideas.py",
        "server/assistant/ask_routes.py",
        "server/services/agents/owner_ai.py",
        "server/services/library/ai_read.py",
    }


def test_only_the_plan_modules_name_a_programs_client():
    """``ProgramCurator`` spends the plan with no check of its own, so nothing outside `services/plans` builds it."""
    assert _modules_naming("ProgramCurator") == {
        "server/services/plans/curator.py",
        "server/services/plans/plan.py",
        "server/services/plans/sign_in.py",
    }


def _sign_in(state, kind: str, *, ended: bool = False) -> None:
    if kind == "chatgpt":
        connect(state)
        if ended:
            put(state, tokens.CONNECTION_KEY, json.dumps({"id_token": "x"}))
        return
    connection.save(state, connection.Connection(kind, ended=ended))
    put(state, "curator.provider", "plan")


@pytest.mark.parametrize("kind", ["chatgpt", "claude"])
def test_an_ended_sign_in_is_an_error_and_never_another_ai(state, kind):
    put(state, "curator.api_key", "made-up-key")
    _sign_in(state, kind, ended=True)

    with pytest.raises(PlanError, match=r"(?i)sign in again"):
        plan_curator(state)
    with pytest.raises(PlanError, match=r"(?i)sign in again"):
        saved_curator(state)
    tools = authoring_tools(state)
    assert (tools.curator, tools.status) == (None, 409)


@pytest.mark.parametrize("provider", ["chatgpt", "claude", "copilot"])
def test_a_companys_name_is_not_a_provider(provider):
    with pytest.raises(ValueError, match="unknown curator provider"):
        make_curator(provider)
    with pytest.raises(HTTPException):
        validate_values({"curator.provider": provider})


def test_the_engine_never_makes_the_plans_client():
    """ "plan" is a setting the server resolves. The engine is handed the client."""
    with pytest.raises(ValueError, match="unknown curator provider"):
        make_curator("plan")
    validate_values({"curator.provider": "plan"})
