"""A discovery service over two rows and people, and a grant limited to one of them."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from shortlist.server.assistant.discovery import DiscoveryService
from shortlist.server.assistant_auth import Capability, GrantConstraints, GrantContext, GrantPreset
from shortlist.server.db.models import Collection, CollectionAudience, Setting, User


@pytest.fixture
def service(app_sessions):
    with app_sessions() as session:
        session.add_all(
            [
                User(id=1, plex_account_id=11, username="Allowed", slug="allowed"),
                User(id=2, plex_account_id=22, username="Private", slug="private"),
                Collection(id=1, slug="allowed", name="Allowed row", audience="subset", library_keys=["1"]),
                Collection(id=2, slug="private", name="Private row", audience="subset", library_keys=["2"]),
                Setting(key="tmdb.apikey", value={"v": "never-export-this-secret"}),
                Setting(key="api.token", value={"v": "never-export-owner-token"}),
            ]
        )
        session.flush()
        session.add_all(
            [CollectionAudience(collection_id=1, user_id=1), CollectionAudience(collection_id=2, user_id=2)]
        )
        session.commit()
    return DiscoveryService(SimpleNamespace(sessions=app_sessions, secrets=None))


@pytest.fixture
def principal():
    return GrantContext(
        grant_id="grant",
        owner_account_id=11,
        client_id="client",
        name="Assistant",
        preset=GrantPreset.MANAGE_SELECTED_ROWS,
        capabilities=frozenset(
            {Capability.INSTANCE_READ, Capability.CONFIG_READ, Capability.CATALOG_READ, Capability.PEOPLE_READ}
        ),
        constraints=GrantConstraints(
            row_ids=frozenset({1}),
            person_ids=frozenset({1}),
            library_keys=frozenset({"1"}),
            setting_groups=frozenset({"metadata"}),
        ),
        revision=1,
    )
