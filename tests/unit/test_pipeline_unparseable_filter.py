"""One account's unreadable share filter is that account's problem, never the whole run's."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from datetime import UTC, datetime

from shortlist.engine import pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import OwnedRow, RunReport
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401

#: The raw `|` inside a label leaves a part with no operator, which nothing can parse.
UNPARSEABLE = "label!=Kids|Family"


def test_a_run_with_one_unparseable_account_keeps_its_report_and_writes_the_others(ctx: EngineContext, mock_plextv):
    ctx.token_for_user = lambda user: "token"
    ctx.plex.user_hubs.return_value = []
    ctx.plex.owned_collections.return_value = {"sarah": OwnedRow(label="Shortlist_sarah", rating_keys=[501])}
    broken = plextv_user(200, "mike", filters={"filterMovies": UNPARSEABLE})
    mock_plextv.users = [plextv_user(100, "sarah"), broken, plextv_user(300, "alex")]

    report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

    assert report.finished_at is not None
    assert 300 in report.filter_writes
    assert "Shortlist_sarah" in mock_plextv.users[2].filters["filterMovies"]
    assert broken.filters["filterMovies"] == UNPARSEABLE
    assert any("mike" in blocker for blocker in report.promotion_blockers)
    # No reading was taken (mike's is unreadable, alex was written seconds ago), so nothing is claimed.
    assert report.filters_enforcement_measured is False


def test_an_unreadable_filter_on_the_fresh_read_withdraws_the_restoration(ctx: EngineContext, mock_plextv):
    ctx.plex.owned_collections.return_value = {"sarah": OwnedRow(label="Shortlist_sarah", rating_keys=[501])}
    mock_plextv.users = [plextv_user(200, "mike", filters={"filterMovies": UNPARSEABLE})]
    report = RunReport(started_at=datetime.now(UTC))
    report.restrictions_restored[200] = "mike"

    pipeline_mod.run(ctx, [], report=report)

    assert report.restrictions_restored == {}
    assert report.finished_at is not None
