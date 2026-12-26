"""A change that erases a saved key is approved and audited as cleared, never as one hidden value for another."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from shortlist.server.assistant.review_wording import review_lines
from shortlist.server.services.settings.mutations import plan_settings_in_session
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.settings.validation import audit_change
from shortlist.server.settings_store import SettingsStore


def test_moving_the_ai_provider_shows_and_audits_the_key_as_cleared(seeded_session: Session, tmp_path: Path):
    secrets = SecretBox(tmp_path)
    store = SettingsStore(seeded_session, secrets)
    store.set("curator.provider", "anthropic")
    store.set("curator.api_key", "sk-ant-synthetic")

    changed = plan_settings_in_session(seeded_session, secrets, {"curator.provider": "openai"}).changed
    lines = review_lines(seeded_session, {"configuration_diff": changed}, {}, [])["change"]

    assert changed["curator.api_key"] == {"from": "<redacted>", "to": "cleared"}
    key_lines = [line for line in lines if "redacted" in line or "cleared" in line]
    assert len(key_lines) == 1
    assert key_lines[0].endswith(": cleared.")


def test_a_replaced_key_stays_hidden_on_both_sides():
    assert audit_change("curator.api_key", "sk-old", "sk-new") == {"from": "<redacted>", "to": "<redacted>"}


def test_a_key_reset_to_nothing_is_audited_as_cleared():
    assert audit_change("curator.api_key", "sk-old", None) == {"from": "<redacted>", "to": "cleared"}
