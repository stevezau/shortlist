"""An agent row, a scripted provider and what making its list needs, shared by the agent row tests."""

from __future__ import annotations

from datetime import UTC, datetime

from shortlist.server.db.models import Collection, User
from shortlist.server.services.agents import lists
from tests.conftest import make_profile, make_watched
from tests.unit.engine.agent.support import SIX, ScriptedCurator, build, library_table, search

NOW = datetime.now(UTC)


class History:
    """The history source. Records who was read."""

    def __init__(self) -> None:
        self.asked: list[int] = []

    def __call__(self, session, user_id: int):
        self.asked.append(user_id)
        return make_profile("Zelda Quint", nickname="Zed", history=[make_watched("Heat", tmdb_id=900)])


class Secrets:
    def encrypt(self, value):
        return value

    def decrypt(self, value):
        return value


def deps(sessions, tmp_path, curator, history=None) -> lists.AgentDeps:
    return lists.AgentDeps(
        sessions=sessions,
        secrets=Secrets(),
        tools=lambda: lists.AgentTools(curator=curator),
        library=library_table(tmp_path),
        profile_for=history or History(),
    )


def seed(sessions, **row) -> tuple[int, int]:
    with sessions() as s:
        user = User(plex_account_id=1, username="Zelda Quint", slug="zelda", enabled=True, user_type="shared")
        fields = {
            "slug": "agent",
            "name": "✨ {theme}",
            "theme_mode": "agent",
            "agent_prompt": "What people are talking about.",
            "build": "shared",
            "media": "movie",
            "enabled": True,
        }
        collection = Collection(**(fields | row))
        s.add_all([user, collection])
        s.commit()
        return collection.id, user.id


def good(name: str = "Right now") -> ScriptedCurator:
    return ScriptedCurator(search(), build(SIX, name=name))
