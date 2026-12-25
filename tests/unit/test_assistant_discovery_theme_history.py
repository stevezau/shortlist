"""Theme history of a row the connection does not hold never makes its theme visible."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from dataclasses import replace

import pytest

from shortlist.server.assistant_auth import Capability
from shortlist.server.db.models import Theme, ThemeHistory, utcnow
from tests.unit.assistant_discovery_support import principal, service  # noqa: F401


def test_history_export_covers_only_the_rows_the_connection_holds(service, principal):
    with service.state.sessions() as session:
        session.add_all([Theme(id=1, slug="mine", name="Mine"), Theme(id=2, slug="theirs", name="Theirs")])
        session.flush()
        session.add_all(
            [
                ThemeHistory(collection_id=1, user_id=1, theme_id=1, state="current", started_at=utcnow()),
                ThemeHistory(collection_id=2, user_id=2, theme_id=2, state="current", started_at=utcnow()),
            ]
        )
        session.commit()
    exporter = replace(principal, capabilities=principal.capabilities | {Capability.HISTORY_EXPORT})

    assert [item["id"] for item in service.themes(exporter).data["items"]] == [1]
    with pytest.raises(PermissionError):
        service.theme(exporter, 2)
