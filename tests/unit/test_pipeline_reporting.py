"""What a run reports and logs about itself: its audit when it fails, its counts, and its error text."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from loguru import logger

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    RowSpec,
    RunReport,
)
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401 -- a fixture

TOKEN = "tOkEn1234567890abcdXYZ"
LEAKY = f"HTTP 500 for http://pms.local:32400/library/all?X-Plex-Token={TOKEN}"


def _logged(call: Callable[[], object], level: str = "DEBUG") -> list[str]:
    lines: list[str] = []
    sink = logger.add(lines.append, level=level, format="{level} {message}")
    try:
        call()
    finally:
        logger.remove(sink)
    return lines


def _boom(*_args, **_kwargs):
    raise RuntimeError(LEAKY)


class TestTheAuditSurvivesAFailedRun:
    def test_what_the_sweep_deleted_is_on_the_callers_report_when_a_later_read_raises(
        self, ctx: EngineContext, monkeypatch
    ):
        def sweep(plex, config, *, markers, dry_run, deleted):
            deleted["sarah"] = ["Picked for You"]

        monkeypatch.setattr(pipeline_mod, "sweep_broken_rows", sweep)
        ctx.plex.owned_collections.side_effect = ConnectionError("PMS went away")
        report = RunReport(started_at=datetime.now(UTC))

        with pytest.raises(ConnectionError):
            pipeline_mod.run(ctx, [], report=report)

        assert report.swept_rows == {"sarah": ["Picked for You"]}

    def test_the_callers_report_is_the_one_returned_and_says_whether_it_was_a_dry_run(self, ctx: EngineContext):
        ctx.config.dry_run = True
        mine = RunReport(started_at=datetime.now(UTC))

        returned = pipeline_mod.run(ctx, [], report=mine)

        assert returned is mine
        assert mine.dry_run is True


class TestPeopleAreCountedApartFromSharedRows:
    def _run(self, ctx: EngineContext, mock_plextv) -> tuple[dict[str, dict], RunReport]:
        """Two people and one shared row, which needs two watchers."""
        emitted: dict[str, dict] = {}
        ctx.progress = lambda slug, stage, counts, reason=None: emitted.update({stage: counts})
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(101, "mike")]
        ctx.config.rows = [
            RowSpec(slug="picked", name_template="Picked", size=5),
            RowSpec(slug="popular", name_template="Popular here", size=5, shared=True),
        ]
        people = [make_profile("sarah", account_id=100), make_profile("mike", account_id=101)]
        return emitted, pipeline_mod.run(ctx, people)

    def test_a_shared_row_is_not_counted_as_a_person(self, ctx: EngineContext, mock_plextv):
        emitted, report = self._run(ctx, mock_plextv)

        assert [u.status for u in report.users] == ["ok", "ok", "ok"], "both people and the shared row built"
        assert emitted["users_done"] == {"done": 2, "total": 2}
        assert emitted["finished"]["ok"] == 2
        assert emitted["finished"]["failed"] == 0

    def test_a_failed_shared_row_is_still_counted_as_a_failure(self, ctx: EngineContext, mock_plextv, monkeypatch):
        monkeypatch.setattr(pipeline_mod, "promote_shared_row", _boom)

        emitted, _report = self._run(ctx, mock_plextv)

        assert emitted["finished"]["ok"] == 2
        assert emitted["finished"]["failed"] == 1
