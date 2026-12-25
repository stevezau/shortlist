"""The audit diff of a settings change: a reset is recorded in the same shape as any other change."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from shortlist.server.db.models import DEFAULT_SLUG, Collection
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.schedule_defaults import DEFAULT_CRONS
from shortlist.server.services.secrets import SecretBox
from shortlist.server.services.settings_mutations import prepare_settings_in_session
from shortlist.server.settings_store import DEFAULTS, SettingsStore
from tests.db_helpers import disposing_engine


@pytest.fixture
def session(tmp_path: Path) -> Iterator[tuple[Session, SecretBox]]:
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine, make_session_factory(engine)() as db:
        yield db, SecretBox(tmp_path)


def test_a_schedule_put_back_to_built_in_records_the_built_in_time(session) -> None:
    db, box = session
    SettingsStore(db, box).set("sync.check_cron", "")  # switched off

    mutation = prepare_settings_in_session(db, box, {"sync.check_cron": None})

    assert mutation.changed == {"sync.check_cron": {"from": "", "to": DEFAULT_CRONS["sync.check_cron"], "reset": True}}


def test_a_reset_summarises_long_values_and_hides_secrets(session) -> None:
    db, box = session
    store = SettingsStore(db, box)
    store.set("searxng.url", "http://search.example/" + "a" * 400)
    store.set("plex.token", "made-up-key")

    changed = prepare_settings_in_session(db, box, {}, resets=("searxng.url", "plex.token")).changed

    assert changed["searxng.url"]["from"].endswith("chars)")
    assert len(changed["searxng.url"]["from"]) < 250
    assert changed["searxng.url"]["to"] == DEFAULTS["searxng.url"]
    assert changed["plex.token"] == {"from": "<redacted>", "to": "<redacted>", "reset": True}


def test_a_rename_of_a_shared_default_row_is_queued_as_a_shared_rename(session) -> None:
    db, box = session
    db.query(Collection).filter_by(slug=DEFAULT_SLUG).one().build = "shared"
    db.commit()

    steps = prepare_settings_in_session(db, box, {"row.name_template": "Picks for the house"}).steps

    assert [step["payload"]["build"] for step in steps if step["kind"] == "row.rename"] == ["shared"]
