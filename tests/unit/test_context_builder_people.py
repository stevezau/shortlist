"""Who `ContextBuilder` builds rows for."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from shortlist.server.db.models import User
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.context_builder import ContextBuilder
from shortlist.server.services.secrets import SecretBox
from shortlist.server.services.sse import EventBus
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import disposing_engine

GONE = datetime(2026, 8, 4, 10, 0, tzinfo=UTC)


@pytest.fixture
def sessions(tmp_path: Path) -> Iterator[sessionmaker]:
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        yield make_session_factory(engine)


@pytest.fixture
def builder(sessions: sessionmaker, tmp_path: Path) -> ContextBuilder:
    box = SecretBox(tmp_path)
    with sessions() as session:
        store = SettingsStore(session, box)
        store.set("plex.url", "http://pms:32400")
        store.set("plex.token", "tok")
        store.set("tmdb.apikey", "k")
        for number, (name, gone) in enumerate(
            [("present", {}), ("departed", {"departed_at": GONE}), ("removed", {"removed_at": GONE})], start=1
        ):
            session.add(
                User(
                    id=number,
                    plex_account_id=100 + number,
                    username=name,
                    slug=name,
                    user_type="shared",
                    enabled=True,
                    **gone,
                )
            )
        session.commit()
    return ContextBuilder(sessions, box, EventBus())


def test_a_departed_or_removed_person_left_switched_on_is_not_built_for(builder, sessions):
    with sessions() as session:
        profiles = builder.enabled_profiles(session)

    assert [p.username for p in profiles] == ["present"]


def test_naming_a_departed_person_does_not_bring_them_into_a_run(builder, sessions):
    with sessions() as session:
        assert builder.enabled_profiles(session, [2, 3]) == []
