"""An out-of-season row is not reported as unplaced, and a stopped run sends no requests."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.models import RowSpec
from shortlist.engine.plex import shelf_order


@pytest.mark.parametrize(("seasons", "reported"), [((MagicMock(),), 0), ((), 1)])
def test_only_a_row_that_could_have_been_built_is_reported_as_unplaced(seasons, reported):
    spec = RowSpec(slug="picked", name_template="picked", size=10, seasons=seasons)
    report = pipeline_mod.RunReport(started_at=datetime.now(UTC))

    sequence = shelf_order._shelf_sequence([spec], "1", {}, "Movies", {"picked": "picked"}, report)

    assert sequence == []
    assert len(report.hub_orderings) == reported


@pytest.mark.parametrize(("stopped", "calls"), [(True, 0), (False, 1)])
def test_a_stopped_run_sends_no_requests(monkeypatch, stopped, calls):
    send = MagicMock()
    monkeypatch.setattr(pipeline_mod.requests_mod, "request_missing", send)
    monkeypatch.setattr(pipeline_mod, "_rows_to_request", lambda ctx, demand: [])
    ctx = MagicMock()
    ctx.cancelled.return_value = stopped
    report = pipeline_mod.RunReport(started_at=datetime.now(UTC))

    pipeline_mod._request_phase(ctx, True, {"picked": {}}, report)

    assert send.call_count == calls
    assert (report.requests is None) is stopped
    if not stopped:
        assert send.call_args.kwargs["cancelled"] is ctx.cancelled
