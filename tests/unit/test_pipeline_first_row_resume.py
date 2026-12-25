"""A labelled row with no exclude (a killed run) is hidden before the next run builds anything."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from unittest.mock import MagicMock

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import OwnedRow
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401


def _record(ctx: EngineContext, mock_plextv) -> list[tuple]:
    events: list[tuple] = []

    def create(section, title, items):
        events.append(("create", title))
        return MagicMock()

    def put(account_id, fields):
        events.append(("filter", account_id, dict(fields)))
        for user in mock_plextv.users:
            if user.id == account_id:
                user.filters.update(fields)

    ctx.plex.create_collection.side_effect = create
    mock_plextv.update_user_filters.side_effect = put
    return events


def test_a_row_left_unexcluded_is_hidden_before_the_first_create(ctx: EngineContext, mock_plextv):
    ctx.plex.owned_collections.return_value = {"sarah": OwnedRow(label="Shortlist_sarah", rating_keys=[501])}
    mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
    events = _record(ctx, mock_plextv)

    pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)])

    hidden = next(i for i, e in enumerate(events) if e[0] == "filter" and "Shortlist_sarah" in e[2]["filterMovies"])
    assert events[hidden][1] == 200
    assert hidden < next(i for i, e in enumerate(events) if e[0] == "create"), events
