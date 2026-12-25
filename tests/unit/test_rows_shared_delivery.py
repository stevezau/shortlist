"""A shared row's collections are written the way a person's row is: under the write lock, with a retry."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

import shortlist.engine.pipeline as pipeline_mod
import shortlist.engine.rows as rows_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import RowSpec
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401


@pytest.fixture(autouse=True)
def _no_backoff_sleep(monkeypatch):
    monkeypatch.setattr("shortlist.engine.clients.plex_pms.time.sleep", lambda _seconds: None)


def _run(ctx: EngineContext, mock_plextv, *slugs: str):
    ctx.config.rows = [RowSpec(slug=s, name_template=s, size=5, shared=True, min_watchers=2) for s in slugs]
    mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
    report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=200)])
    return {u.slug.removeprefix("shared_"): u for u in report.users if u.slug.startswith("shared_")}


def _record_deliveries(monkeypatch, ctx: EngineContext, *, failures: int = 0, then=None) -> list[tuple[str, bool]]:
    """(row slug, write lock held) for each attempt at a delivery; the first ``failures`` time out."""
    attempts: list[tuple[str, bool]] = []
    real = rows_mod.deliver_rows

    def deliver(*args, **kwargs):
        attempts.append((args[4].slug, ctx.write_lock.locked()))
        if len(attempts) <= failures:
            raise requests.exceptions.ReadTimeout("PMS did not answer")
        result = real(*args, **kwargs)
        if then:
            then()
        return result

    monkeypatch.setattr(rows_mod, "deliver_rows", deliver)
    return attempts


class TestASharedRowsDelivery:
    def test_a_timeout_retries_the_write_under_the_lock(self, ctx: EngineContext, mock_plextv, monkeypatch):
        attempts = _record_deliveries(monkeypatch, ctx, failures=1)

        shared = _run(ctx, mock_plextv, "popular")

        assert attempts == [("popular", True), ("popular", True)]
        assert shared["popular"].status == "ok"
        assert [entry["row_slug"] for entry in shared["popular"].breakdown] == ["popular"]

    def test_a_row_that_never_answers_fails_without_listing_picks(self, ctx: EngineContext, mock_plextv, monkeypatch):
        attempts = _record_deliveries(monkeypatch, ctx, failures=99)

        shared = _run(ctx, mock_plextv, "popular")

        assert len(attempts) == 4
        assert shared["popular"].status == "error"
        assert shared["popular"].picks == []

    def test_a_cancel_stops_the_next_shared_row_before_it_is_written(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        cancelled = MagicMock(return_value=False)
        ctx.cancelled = cancelled
        attempts = _record_deliveries(monkeypatch, ctx, then=lambda: setattr(cancelled, "return_value", True))

        shared = _run(ctx, mock_plextv, "one", "two")

        assert [slug for slug, _ in attempts] == ["one"]
        assert shared["two"].status == "skipped"
        assert shared["two"].reason == "The run was cancelled before this row was written."
        assert shared["two"].picks == []
