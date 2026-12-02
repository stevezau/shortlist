"""The end-of-run slow-smart-collection check: recorded on the report, never fatal, skipped for a privacy sync."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from unittest.mock import MagicMock

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import SlowSmartCollection
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401

FLAGGED = SlowSmartCollection(section_key="2", section_title="TV Shows", rating_key="577250", title="New Shows")
ELSEWHERE = SlowSmartCollection(section_key="7", section_title="Sports", rating_key="88", title="Unwatched Games")


def _with_tv_library(ctx: EngineContext) -> None:
    """Give the run a TV library (key "2") that the default rows target, beside the fixture's movies."""
    tv = MagicMock()
    tv.type, tv.key, tv.title = "show", "2", "TV Shows"
    tv.collections.return_value = []
    ctx.plex.sections.return_value = [*ctx.plex.sections.return_value, tv]


class TestSlowSmartCollectionPhase:
    def test_a_run_records_slow_smart_collections(self, ctx: EngineContext, mock_plextv):
        _with_tv_library(ctx)
        ctx.plex.slow_smart_collections.return_value = [FLAGGED]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert report.slow_smart_collections == [FLAGGED]

    def test_a_library_no_row_writes_to_is_not_reported(self, ctx: EngineContext, mock_plextv):
        # A smart collection only slows changes in its own library; one that Shortlist never writes to
        # costs a run nothing, so naming it would send the owner to fix the wrong thing.
        _with_tv_library(ctx)
        ctx.plex.slow_smart_collections.return_value = [FLAGGED, ELSEWHERE]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert report.slow_smart_collections == [FLAGGED]

    def test_a_non_list_answer_leaves_the_run_unmeasured(self, ctx: EngineContext, mock_plextv):
        ctx.plex.slow_smart_collections.return_value = None
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert report.slow_smart_collections is None

    def test_a_failing_check_leaves_the_run_ok(self, ctx: EngineContext, mock_plextv):
        ctx.plex.slow_smart_collections.side_effect = RuntimeError("plex went away")
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert report.slow_smart_collections is None
        assert report.ok

    def test_a_privacy_sync_does_not_check(self, ctx: EngineContext):
        report = pipeline_mod.run(ctx, [])

        ctx.plex.slow_smart_collections.assert_not_called()
        assert report.slow_smart_collections is None
