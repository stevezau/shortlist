"""A connections service and a grant holder, for the assistant connection tests."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from shortlist.server.assistant.connections import ConnectionService
from shortlist.server.assistant_auth import Capability, GrantConstraints, GrantContext, GrantPreset
from shortlist.server.assistant_auth.models import AssistantGrant
from shortlist.server.db.models import Server, Setting
from tests.db_helpers import create_schema, disposing_engine


@pytest.fixture
def connections(principal):
    with disposing_engine(create_engine("sqlite://")) as engine:
        create_schema(engine)
        state = SimpleNamespace(
            sessions=sessionmaker(engine),
            secrets=None,
            assistant_auth=SimpleNamespace(oauth=SimpleNamespace(resource="https://example.test/shortlist/mcp")),
        )
        with state.sessions() as session:
            # These cases exercise connection cards after setup; fresh-wizard routing is covered separately.
            session.add(Setting(key="setup.completed", value={"v": True}))
            session.add(Server(machine_id="connection-test", url="http://unused.invalid", owner_account_id=1))
            session.add(
                AssistantGrant(
                    id=principal.grant_id,
                    owner_account_id=principal.owner_account_id,
                    client_id=principal.client_id,
                    name=principal.name,
                    preset=principal.preset.value,
                    capabilities=[cap.value for cap in principal.capabilities],
                    constraints=principal.constraints.as_dict(),
                    revision=1,
                )
            )
            session.commit()
        yield ConnectionService(state)


@pytest.fixture
def principal():
    return GrantContext(
        grant_id="grant",
        owner_account_id=1,
        client_id="client",
        name="Assistant",
        preset=GrantPreset.OWNER_AUTOMATION,
        capabilities=frozenset({Capability.CONNECTIONS_MANAGE}),
        constraints=GrantConstraints(),
        revision=1,
    )
