"""What a failed row saves and logs, and which clock a run's rows read."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from loguru import logger

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine import rows as rows_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import RowSpec, UserRunReport
from shortlist.engine.requests_row import RequestLedger
from tests.conftest import make_profile, make_watched, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401

LEAKY = "GET http://plex.example:32400/library?X-Plex-Token=SECRETTOKEN failed"


@pytest.fixture
def logged():
    lines: list[str] = []
    sink = logger.add(lines.append, format="{message}", level="DEBUG", backtrace=False, diagnose=False)
    yield lines
    logger.remove(sink)


def _run_sarah(ctx: EngineContext, mock_plextv) -> UserRunReport:
    mock_plextv.users = [plextv_user(100, "sarah")]
    return pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)]).users[0]


def _boom(*_args, **_kwargs):
    raise ConnectionError(LEAKY)


class TestSavedErrorsCarryNoCredential:
    def test_every_source_failing_saves_each_real_error_type_once_and_no_token(
        self, ctx: EngineContext, mock_plextv, monkeypatch, logged
    ):
        monkeypatch.setattr(rows_mod, "_gather_pool", _boom)

        user = _run_sarah(ctx, mock_plextv)

        assert user.status == "error"
        assert user.error.startswith("ConnectionError: GET ")
        assert "SECRETTOKEN" not in user.error
        warnings = [line for line in logged if "no working candidate source" in line]
        assert warnings and not any("SECRETTOKEN" in line for line in warnings)

    def test_nothing_to_build_from_is_saved_with_no_type_name_in_front(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=1, rating_key=999)]
        ctx.config = replace(ctx.config, min_history=5)

        def nothing(*_args):
            raise rows_mod.NothingToBuildFrom("the Christmas list could not be read (TMDB 503)")

        monkeypatch.setattr(rows_mod, "_cold_start", nothing)

        user = _run_sarah(ctx, mock_plextv)

        assert user.error == "the Christmas list could not be read (TMDB 503)"

    def test_a_shared_row_that_fails_saves_no_token(self, ctx: EngineContext, monkeypatch):
        monkeypatch.setattr(rows_mod, "_shared_row", _boom)
        report = SimpleNamespace(users=[])
        spec = RowSpec(slug="popular", name_template="Popular", size=5, shared=True)

        user, agg = rows_mod._run_shared(ctx, spec, [], {}, {}, {}, report)

        assert agg is None
        assert user.error.startswith("ConnectionError: GET ")
        assert "SECRETTOKEN" not in user.error


class TestRowsReadTheRunsClock:
    @pytest.mark.parametrize("run_at", [datetime(2026, 3, 1, 23, 59, tzinfo=UTC), datetime(2026, 3, 1, 23, 59)])
    def test_the_requests_row_judges_age_from_the_runs_start(
        self, ctx: EngineContext, mock_plextv, monkeypatch, run_at: datetime
    ):
        seen: list[datetime] = []

        def build(*_args, now: datetime):
            seen.append(now)
            return {}

        monkeypatch.setattr(rows_mod, "build_requests_picks", build)
        spec = RowSpec(slug="asked", name_template="Asked", size=5, requests_row=True)
        ctx.config = replace(ctx.config, rows=[spec], rows_defined=True)
        ctx.request_ledger = RequestLedger(titles=[], complete=False)
        ctx.run_at = run_at

        _run_sarah(ctx, mock_plextv)

        assert seen == [datetime(2026, 3, 1, 23, 59, tzinfo=UTC)]
