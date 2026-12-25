"""A share-filter write plex.tv never answered may have been stored: it is audited and flushed as an attempt."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pytest

from shortlist.engine import pipeline as pipeline_mod
from shortlist.engine import privacy
from shortlist.engine.context import EngineContext
from shortlist.engine.models import OwnedRow, RunReport
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401


def _times_out_for(mock_plextv, account_id: int, *, read_back: bool) -> None:
    """Every PUT for this account goes unanswered and stores nothing."""
    keep = mock_plextv.update_user_filters.side_effect

    def write(target, fields):
        if target == account_id:
            raise httpx.ReadTimeout("plex.tv did not answer")
        keep(target, fields)

    mock_plextv.update_user_filters.side_effect = write
    if not read_back:
        mock_plextv.get_user.side_effect = RuntimeError("plex.tv down")


def _server(ctx: EngineContext, mock_plextv, **mike_filters) -> None:
    ctx.plex.owned_collections.return_value = {"sarah": OwnedRow(label="Shortlist_sarah", rating_keys=[501])}
    mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike", filters=mike_filters)]


def _assert_recorded(report: RunReport) -> None:
    write = report.filter_writes[200]
    assert write["unconfirmed"] is True
    assert "Shortlist_sarah" in write["fields"]["filterMovies"][1]
    assert 200 in report.unflushed_filter_writes


@pytest.mark.parametrize("read_back", [True, False], ids=["read-back-lacks-it", "read-back-fails"])
def test_the_end_of_run_merge_records_the_attempt_and_blocks_promotion(ctx: EngineContext, mock_plextv, read_back):
    _server(ctx, mock_plextv)
    _times_out_for(mock_plextv, 200, read_back=read_back)

    report = pipeline_mod.run(ctx, [])

    _assert_recorded(report)
    assert any("mike" in blocker for blocker in report.promotion_blockers)


def test_the_early_merge_records_the_attempt(ctx: EngineContext, mock_plextv):
    _server(ctx, mock_plextv)
    _times_out_for(mock_plextv, 200, read_back=False)
    report = RunReport(started_at=datetime.now(UTC))

    merged = pipeline_mod._exclude_first_rows(
        ctx,
        [make_profile("sarah", account_id=100)],
        {"sarah": "Shortlist_sarah"},
        report,
        who="sarah",
        start_rows={},
        start_marked=None,
    )

    assert merged is False
    _assert_recorded(report)


def test_leaving_an_account_alone_records_the_attempted_removal(ctx: EngineContext, mock_plextv):
    _server(ctx, mock_plextv, filterMovies="label!=Shortlist_sarah")
    _times_out_for(mock_plextv, 200, read_back=False)
    ctx.unmanaged_account_ids = {200}

    report = pipeline_mod.run(ctx, [])

    write = report.filter_writes[200]
    assert write["unconfirmed"] is True
    assert write["fields"]["filterMovies"] == ("label!=Shortlist_sarah", "")


def test_a_timeout_plex_tv_stored_is_an_ordinary_write(mock_plextv):
    mock_plextv.users = [plextv_user(200, "mike", filters={"filterMovies": "label!=Shortlist_sarah"})]
    mock_plextv.update_user_filters.side_effect = httpx.ReadTimeout("slow")

    privacy.put_filters(mock_plextv, 200, {"filterMovies": ("", "label!=Shortlist_sarah")})
