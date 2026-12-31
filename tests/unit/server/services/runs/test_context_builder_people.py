"""Who `ContextBuilder` builds rows for."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import sessionmaker

from shortlist.server.db.models import User
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.sse import EventBus
from shortlist.server.settings_store import SettingsStore

GONE = datetime(2026, 8, 4, 10, 0, tzinfo=UTC)


@pytest.fixture
def builder(seeded_sessions: sessionmaker, tmp_path: Path) -> ContextBuilder:
    box = SecretBox(tmp_path)
    with seeded_sessions() as session:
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
    return ContextBuilder(seeded_sessions, box, EventBus())


def test_a_departed_or_removed_person_left_switched_on_is_not_built_for(builder, seeded_sessions):
    with seeded_sessions() as session:
        profiles = builder.enabled_profiles(session)

    assert [p.username for p in profiles] == ["present"]


def test_naming_a_departed_person_does_not_bring_them_into_a_run(builder, seeded_sessions):
    with seeded_sessions() as session:
        assert builder.enabled_profiles(session, [2, 3]) == []


@pytest.mark.parametrize("who", ["enabled_profiles", "all_profiles"])
def test_rows_show_the_name_the_saved_choice_gives_and_keep_the_owners_name_for_tags(builder, seeded_sessions, who):
    with seeded_sessions() as session:
        SettingsStore(session).set("row.user_name", "username")
        session.query(User).filter_by(slug="present").one().nickname = "Sal (Eric's mate)"
        session.commit()

        (profile,) = getattr(builder, who)(session)

    assert (profile.row_user_name, profile.nickname) == ("present", "Sal (Eric's mate)")
