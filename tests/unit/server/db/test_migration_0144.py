"""0144 makes a signed-in plan one of the AI providers."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from alembic import command

from tests.migration_helpers import alembic_config, run_migrations, upgrade_to, write_setting

pytestmark = pytest.mark.real_migrations

CHATGPT = {"chatgpt.connection": "ciphertext", "chatgpt.consent": {"background": True}}
CLAUDE = {"plans.program": {"id": "claude", "account": "o@example.com", "background": True, "background_at": "x"}}


def _upgraded(tmp_path: Path, before: dict) -> dict:
    upgrade_to(alembic_config(tmp_path), "0143")
    with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
        con.execute("DELETE FROM settings")
        con.commit()
    for key, value in before.items():
        write_setting(tmp_path, key, value)
    run_migrations(tmp_path)
    return _settings(tmp_path)


def _settings(tmp_path: Path) -> dict:
    with closing(sqlite3.connect(tmp_path / "shortlist.db")) as con:
        return {key: json.loads(value)["v"] for key, value in con.execute("SELECT key, value FROM settings")}


@pytest.mark.parametrize("plan", [CHATGPT, CLAUDE], ids=["chatgpt", "claude"])
@pytest.mark.parametrize("provider", [{}, {"curator.provider": "none"}], ids=["unset", "none"])
def test_a_plan_with_no_provider_becomes_the_ai(tmp_path, plan, provider):
    after = _upgraded(tmp_path, plan | provider)

    assert after["curator.provider"] == "plan"
    assert "chatgpt.consent" not in after
    kept = {"id": "claude", "account": "o@example.com"} if plan is CLAUDE else None
    assert after.get("plans.program") == kept


@pytest.mark.parametrize("plan", [CHATGPT, CLAUDE], ids=["chatgpt", "claude"])
def test_a_provider_stays_and_the_plan_stays_signed_in(tmp_path, plan):
    after = _upgraded(tmp_path, plan | {"curator.provider": "openai"})

    assert after["curator.provider"] == "openai"
    assert after.keys() >= plan.keys() - {"chatgpt.consent"}


@pytest.mark.parametrize("before", [{}, {"curator.provider": "anthropic"}], ids=["nothing", "provider-only"])
def test_without_a_plan_nothing_changes(tmp_path, before):
    assert _upgraded(tmp_path, before).get("curator.provider") == before.get("curator.provider")


@pytest.mark.parametrize(
    "plan",
    [
        {"chatgpt.connection": "ciphertext", "chatgpt.consent": {"undecided": True}},
        {"plans.program": {"id": "claude", "undecided": True}},
        {"plans.program": {"id": "google", "account": "o@example.com"}},
        {"plans.program": {"id": "grok"}},
    ],
    ids=["chatgpt-undecided", "claude-undecided", "google", "grok"],
)
def test_a_sign_in_that_cannot_be_used_is_not_made_the_ai(tmp_path, plan):
    after = _upgraded(tmp_path, plan)

    assert "curator.provider" not in after
    if plan.get("plans.program", {}).get("id") in ("google", "grok"):
        assert "plans.program" not in after


def test_going_back_leaves_no_provider_in_place_of_the_plan(tmp_path):
    _upgraded(tmp_path, CHATGPT)

    command.downgrade(alembic_config(tmp_path), "0143")

    assert _settings(tmp_path)["curator.provider"] == "none"


@pytest.mark.parametrize(
    "plan",
    [
        {"chatgpt.connection": "ciphertext", "chatgpt.consent": {"undecided": True}},
        {"plans.program": {"id": "claude", "undecided": True}},
    ],
    ids=["chatgpt", "claude"],
)
def test_an_undecided_sign_in_is_not_made_the_ai_by_going_back_and_forward(tmp_path, plan):
    _upgraded(tmp_path, plan)

    command.downgrade(alembic_config(tmp_path), "0143")
    run_migrations(tmp_path)

    assert _settings(tmp_path).get("curator.provider", "none") == "none"
