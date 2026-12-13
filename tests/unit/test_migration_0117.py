"""0117 moves OpenAI installs off the retiring models, and only OpenAI installs."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

import pytest
from alembic import command

from tests.unit.test_migrations import _write_setting, alembic_config

pytestmark = pytest.mark.real_migrations


def _model_after_upgrade(tmp_path, provider: str, model: str) -> str:
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0116")
    _write_setting(tmp_path, "curator.provider", provider)
    _write_setting(tmp_path, "curator.model", model)
    command.upgrade(cfg, "0117")
    with closing(sqlite3.connect(tmp_path / "shortlist.db")) as conn:
        return json.loads(conn.execute("SELECT value FROM settings WHERE key = 'curator.model'").fetchone()[0])["v"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("gpt-4o-mini", "gpt-6-luna"),
        ("gpt-4o-mini-2024-07-18", "gpt-6-luna"),
        ("gpt-4.1-mini", "gpt-6-luna"),
        ("gpt-4.1-mini-2025-04-14", "gpt-6-luna"),
        ("gpt-5-mini", "gpt-6-luna"),
        ("gpt-5-mini-2025-08-07", "gpt-6-luna"),
    ],
)
def test_a_retiring_openai_model_is_replaced(tmp_path, old: str, new: str):
    assert _model_after_upgrade(tmp_path, "openai", old) == new


@pytest.mark.parametrize("model", ["gpt-4o", "gpt-5", "gpt-6-luna", "my-finetune"])
def test_any_other_openai_model_is_left_alone(tmp_path, model: str):
    assert _model_after_upgrade(tmp_path, "openai", model) == model


@pytest.mark.parametrize("provider", ["openai_compatible", "ollama", "anthropic"])
def test_other_providers_keep_a_model_with_the_same_name(tmp_path, provider: str):
    assert _model_after_upgrade(tmp_path, provider, "gpt-4o-mini") == "gpt-4o-mini"


def test_an_install_with_no_curator_settings_upgrades_cleanly(tmp_path):
    cfg = alembic_config(tmp_path)
    command.upgrade(cfg, "0116")
    command.upgrade(cfg, "0117")
    command.downgrade(cfg, "0116")
