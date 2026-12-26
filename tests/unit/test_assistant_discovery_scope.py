"""A row that builds in every library is outside a connection limited to named libraries."""

from types import SimpleNamespace

import pytest

from shortlist.server.assistant.discovery import DiscoveryService
from shortlist.server.assistant_auth import (
    AuthorizationDenied,
    Capability,
    GrantContext,
)
from shortlist.server.db.models import Collection


def test_an_all_libraries_row_is_refused_directly_and_redacted_as_a_reference(app_sessions):
    """An empty `library_keys` means every library, which naming one library does not cover."""
    with app_sessions() as session:
        session.add_all(
            [
                Collection(id=1, slug="limited", name="Limited", library_keys=["1"], avoid_rows=["everywhere"]),
                Collection(id=2, slug="everywhere", name="Everywhere", library_keys=[]),
            ]
        )
        session.commit()
    principal = GrantContext(
        grant_id="grant",
        owner_account_id=11,
        client_id="client",
        name="Assistant",
        access_role="manage",
        capabilities=frozenset({Capability.CONFIG_READ}),
        revision=1,
    )
    service = DiscoveryService(SimpleNamespace(sessions=app_sessions, secrets=None))

    with pytest.raises(AuthorizationDenied):
        service.row(principal, 2)
    referring = service.row(principal, 1)

    assert "avoid_rows" not in referring.data["fields"]
    assert referring.data["redacted_fields"]["avoid_rows"]
