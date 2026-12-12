"""The Discover read happens once per run, and only when the owner is among the people it serves."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from unittest.mock import MagicMock

import pytest

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.discover_watched import DiscoverWatched
from shortlist.engine.models import UserType
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401


@pytest.fixture
def read(monkeypatch) -> MagicMock:
    spy = MagicMock(return_value=DiscoverWatched(movies=frozenset({10}), checked=1))
    monkeypatch.setattr(pipeline_mod, "read_discover_watched", spy)
    return spy


def _people(mock_plextv, *profiles):
    mock_plextv.users = [plextv_user(p.plex_account_id, p.username) for p in profiles]
    return list(profiles)


class TestDiscoverRead:
    def test_one_read_serves_the_whole_run_and_lands_on_the_context(self, ctx, mock_plextv, read):
        owner = make_profile("olive", user_type=UserType.OWNER, account_id=1)
        shared = make_profile("sarah", account_id=100)

        pipeline_mod.run(ctx, _people(mock_plextv, owner, shared))

        read.assert_called_once()
        assert read.call_args.args[0] is ctx
        assert ctx.discover_watched == read.return_value

    def test_a_run_without_the_owner_never_asks_plex_tv(self, ctx, mock_plextv, read):
        ctx.discover_watched = DiscoverWatched(movies=frozenset({10}), checked=1)
        pipeline_mod.run(ctx, _people(mock_plextv, make_profile("sarah", account_id=100)))
        read.assert_not_called()
        assert ctx.discover_watched == DiscoverWatched()
