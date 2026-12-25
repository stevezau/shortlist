"""A run sweeps before any set-up read that can fail; the caller's report keeps what the sweep deleted."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from tests.conftest import make_profile
from tests.unit.pipeline_support import ctx  # noqa: F401


def _sweep_that_deletes(monkeypatch) -> MagicMock:
    def sweep(plex, config, *, markers, dry_run, deleted):
        deleted["gone"] = ["An unhideable row"]

    spy = MagicMock(side_effect=sweep)
    monkeypatch.setattr(pipeline_mod, "sweep_broken_rows", spy)
    return spy


@pytest.mark.parametrize("failing_read", ["build_library_index", "owned_collections"])
def test_a_failed_set_up_read_comes_after_the_sweep(ctx: EngineContext, mock_plextv, monkeypatch, failing_read):
    sweep = _sweep_that_deletes(monkeypatch)
    getattr(ctx.plex, failing_read).side_effect = TimeoutError("read timed out")

    report = pipeline_mod.RunReport(started_at=datetime.now(UTC))

    with pytest.raises(TimeoutError):
        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)], report=report)

    sweep.assert_called_once()
    assert report.swept_rows == {"gone": ["An unhideable row"]}
    ctx.plex.create_collection.assert_not_called()
