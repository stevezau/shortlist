"""A service address with a login is never published, and a stored unusable one is skipped with a reason."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from shortlist.engine.clients.http_retry import redact
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.context_builder import ContextBuilder
from shortlist.server.services.request_actions import service_destination
from shortlist.server.services.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import disposing_engine


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SettingsStore]:
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine, make_session_factory(engine)() as db:
        yield SettingsStore(db, SecretBox(tmp_path))


def test_a_destination_never_carries_the_password():
    assert service_destination("http://someone:secret@radarr:7878/radarr/") == "http://radarr:7878/radarr"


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
