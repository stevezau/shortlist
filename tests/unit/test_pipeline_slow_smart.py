"""The end-of-run slow-smart-collection check: recorded on the report, never fatal, skipped for a privacy sync."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import SlowSmartCollection
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401

FLAGGED = SlowSmartCollection(section_key="2", section_title="TV Shows", rating_key="577250", title="New Shows")


class TestSlowSmartCollectionPhase:
    def test_a_run_records_slow_smart_collections(self, ctx: EngineContext, mock_plextv):
        ctx.plex.slow_smart_collections.return_value = [FLAGGED]
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert report.slow_smart_collections == [FLAGGED]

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
