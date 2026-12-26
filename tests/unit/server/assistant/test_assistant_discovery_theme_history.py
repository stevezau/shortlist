"""A theme that belongs to a person's history is shown only to a connection that may export history."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from dataclasses import replace

import pytest

from shortlist.server.assistant_auth import Capability
from shortlist.server.db.models import Theme, ThemeHistory, utcnow
from tests.unit.server.assistant.assistant_discovery_support import principal, service  # noqa: F401


def test_a_theme_in_someones_history_is_listed_only_with_history_export(service, principal):
    with service.state.sessions() as session:
        session.add_all([Theme(id=1, slug="now", name="Now"), Theme(id=2, slug="past", name="Past")])
        session.flush()
        session.add_all(
            [
                ThemeHistory(collection_id=1, user_id=1, theme_id=1, state="current", started_at=utcnow()),
                ThemeHistory(collection_id=2, user_id=2, theme_id=2, state="past", started_at=utcnow()),
            ]
        )
        session.commit()
    exporter = replace(principal, capabilities=principal.capabilities | {Capability.HISTORY_EXPORT})
    without = replace(principal, capabilities=principal.capabilities - {Capability.HISTORY_EXPORT})

    assert service.themes(without).data["items"] == []
    assert [item["id"] for item in service.themes(exporter).data["items"]] == [1]
    with pytest.raises(PermissionError):
        service.theme(exporter, 2)
