"""A service address with a login is never published, and a stored unusable one is skipped with a reason."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from shortlist.engine.clients.http_retry import redact
from shortlist.server.services.requests.actions import app_destination
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore


@pytest.fixture
def store(seeded_session: Session, tmp_path: Path) -> SettingsStore:
    return SettingsStore(seeded_session, SecretBox(tmp_path))


def test_a_destination_never_carries_the_password():
    assert app_destination("http://someone:secret@radarr:7878/radarr/") == "http://radarr:7878/radarr"


def test_a_password_with_no_username_is_redacted_from_a_log_line():
    assert "secret" not in redact("GET http://:secret@radarr:7878/api/v3/movie failed")


@pytest.mark.parametrize(("app", "target"), [("radarr", "arr"), ("overseerr", "overseerr")])
def test_a_stored_address_with_a_query_is_skipped_with_a_warning(store: SettingsStore, app: str, target: str):
    store.set("requests.enabled", True)
    store.set("requests.target", target)
    store.set(f"requests.{app}.url", "http://app:7878/?x=1")
    store.set(f"requests.{app}.apikey", "made-up-key")
    store.set("requests.radarr.quality_profile_id", 1)
    store.set("requests.radarr.root_folder", "/movies")

    cfg = ContextBuilder.build_requests(store)

    assert getattr(cfg, app) is None
    assert any("? or #" in warning for warning in cfg.incomplete_targets)
