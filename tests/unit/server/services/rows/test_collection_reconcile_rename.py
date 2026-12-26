"""A shared row's rename failure is reported as a failure, whatever the exception carries."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.plex.delivery import row_marker
from shortlist.server.services.rows import collection_reconcile as rec


def _state(app_sessions, plex: MagicMock) -> SimpleNamespace:
    ctx = SimpleNamespace(plex=plex, config=SimpleNamespace(dry_run=False))
    return SimpleNamespace(
        sessions=app_sessions, run_service=SimpleNamespace(build_context=lambda **kw: ctx), secrets=None
    )


class TestSharedRenameFailure:
    def test_an_error_with_no_message_is_not_counted_as_a_rename(self, app_sessions):
        section = MagicMock()
        section.title, section.key = "Movies", "1"
        collection = MagicMock()
        collection.title = "Old Name" + row_marker(0)
        collection.editTitle.side_effect = TimeoutError()
        plex = MagicMock(spec=PlexClient)
        plex.sections.return_value = [section]
        plex.find_owned_collections.return_value = [collection]
        plex.collections_titled.return_value = []

        events = list(
            rec.reconcile_row_rename_iter(
                _state(app_sessions, plex),
                slug="popular",
                new_template="New Name",
                old_template="Old Name",
                build="shared",
            )
        )

        collection.editTitle.assert_called_once_with("New Name" + row_marker(0))
        assert events == [
            {"user": "popular", "library": "Movies", "error": "TimeoutError: "},
            {"done": True, "total": 0, "dry_run": False},
        ]
