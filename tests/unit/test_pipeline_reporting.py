"""What a run reports and logs about itself: its audit when it fails, its counts, and its error text."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from loguru import logger

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine import seasons
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    EngineConfig,
    HubAnchor,
    MediaType,
    RowOverride,
    RowSeason,
    RowSpec,
    RunReport,
)
from shortlist.engine.themes import ThemeSpec
from tests.conftest import make_profile, plextv_user
from tests.unit import test_privacy_hub_enforcement as hub_checks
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


class TestErrorTextIsRedacted:
    """Anything taken from an exception is masked before it is stored or logged (plex-safety rule 9)."""

    def test_the_token_shape_used_here_is_one_the_redactor_knows(self):
        assert TOKEN not in pipeline_mod.describe_error(RuntimeError(LEAKY))

    def test_a_persons_failure(self, ctx: EngineContext, mock_plextv, monkeypatch):
        mock_plextv.users = [plextv_user(100, "sarah")]
        monkeypatch.setattr(pipeline_mod.rows, "_run_user", _boom)

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert report.users[0].error.startswith("RuntimeError: HTTP 500")
        assert TOKEN not in report.users[0].error

    def test_a_failed_sweep(self, ctx: EngineContext, monkeypatch):
        monkeypatch.setattr(pipeline_mod, "sweep_broken_rows", _boom)

        report = pipeline_mod.run(ctx, [])

        assert "sweep failed" in report.error
        assert TOKEN not in report.error

    def test_a_failed_collections_read_before_the_privacy_sync(self, ctx: EngineContext, mock_plextv):
        ctx.plex.owned_collections.side_effect = [{}, RuntimeError(LEAKY)]

        report = pipeline_mod.run(ctx, [])

        assert "could not re-read collections" in report.error
        assert TOKEN not in report.error

    def test_a_failed_filter_write(self, ctx: EngineContext, mock_plextv, monkeypatch):
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        monkeypatch.setattr(pipeline_mod, "sync_user_restrictions", _boom)

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert report.promotion_blockers, "the failure path was not reached"
        stored = [*report.promotion_blockers, report.error or "", *(u.error or "" for u in report.users)]
        assert not any(TOKEN in text for text in stored)

    def test_a_failed_promotion_is_redacted_and_reads_as_the_first_error(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        mock_plextv.users = [plextv_user(100, "sarah")]
        monkeypatch.setattr(pipeline_mod, "promote_user_rows", _boom)

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert report.users[0].error.startswith("promote: RuntimeError: HTTP 500")
        assert TOKEN not in report.users[0].error

    def test_a_failed_slow_smart_collection_check(self, ctx: EngineContext):
        ctx.plex.slow_smart_collections.side_effect = RuntimeError(LEAKY)

        lines = _logged(lambda: pipeline_mod._slow_smart_collection_phase(ctx, RunReport(started_at=datetime.now(UTC))))

        assert any("smart collection check skipped" in line for line in lines), "the failure path was not reached"
        assert not any(TOKEN in line for line in lines)

    def test_a_failed_theme_read(self, ctx: EngineContext, monkeypatch):
        theme = ThemeSpec(
            slug="twists",
            name="Twist endings",
            emoji="🌀",
            media=(MediaType.MOVIE,),
            tags=(1,),
            genres=(),
            excluded_genres=(),
            collections=(),
            picks=(),
            rules=None,
            min_votes=None,
        )
        ctx.config.rows = [RowSpec(slug="ai", name_template="AI", size=5, theme=theme)]
        monkeypatch.setattr(pipeline_mod, "load_theme", _boom)

        lines = _logged(lambda: pipeline_mod._load_theme_titles(ctx, [make_profile("sarah")], {}))

        assert ctx.theme_failures["twists"].startswith("RuntimeError: ")
        assert TOKEN not in ctx.theme_failures["twists"]
        assert any("Twist endings theme could not be read" in line for line in lines)
        assert not any(TOKEN in line for line in lines)

    def test_a_failed_season_read(self, ctx: EngineContext, monkeypatch):
        halloween = RowSeason("halloween", "Halloween", "🎃", date(2026, 10, 31))
        ctx.config.rows = [RowSpec(slug="s", name_template="S", size=5, season=halloween)]
        ctx.config.seasons = dict(seasons.BUILTIN_SEASONS)
        monkeypatch.setattr(pipeline_mod.seasons_mod, "load_titles", _boom)

        lines = _logged(lambda: pipeline_mod._load_season_titles(ctx, [make_profile("sarah")], {}))

        assert ctx.season_failures["halloween"].startswith("RuntimeError: ")
        assert TOKEN not in ctx.season_failures["halloween"]
        assert any("Halloween list could not be read" in line for line in lines)
        assert not any(TOKEN in line for line in lines)


class TestAThemeNobodyWantsIsNotRead:
    def _spec(self) -> RowSpec:
        return RowSpec(slug="ai", name_template="AI", size=5, person_themes=(("sarah", None),))

    def test_the_only_person_without_their_own_theme_has_muted_the_row(self):
        mike = make_profile("mike", account_id=200, row_overrides={"ai": RowOverride(muted=True)})

        assert not pipeline_mod._someone_uses_row_theme(self._spec(), [mike])

    def test_someone_without_their_own_theme_still_wants_the_row(self):
        assert pipeline_mod._someone_uses_row_theme(self._spec(), [make_profile("mike", account_id=200)])


class TestAHubAnchorFollowsItsPrecedence:
    """`HubAnchor`: `to_top` ignores both anchors, and `anchor_row` wins over `anchor_title`."""

    def _sequence(self, anchor: HubAnchor) -> list[tuple[str, object]]:
        specs = [
            RowSpec(slug="head", name_template="head", size=5),
            RowSpec(slug="tail", name_template="tail", size=5, hub_anchors={"1": anchor}),
        ]
        report = RunReport(started_at=datetime.now(UTC))
        return pipeline_mod._shelf_sequence(specs, "1", {"head": {1}, "tail": {2}}, "Movies", {}, report)

    def test_a_row_anchor_beats_a_title_anchor(self):
        sequence = self._sequence(HubAnchor(anchor_title="Gems", anchor_row="head"))

        assert sequence == [("top", ""), ("rows", {1}), ("top", ""), ("rows", {2})]

    def test_top_beats_a_title_anchor(self):
        sequence = self._sequence(HubAnchor(anchor_title="Gems", to_top=True))

        assert sequence == [("top", ""), ("rows", {1}), ("top", ""), ("rows", {2})]


class TestAnEnforcementCheckThatCouldNotLookSaysSo:
    def _drive(self, accts) -> list[str]:
        return _logged(lambda: hub_checks.TestTheSpotCheckGivesUp()._drive(accts), level="WARNING")

    def test_every_read_failing_warns_once_per_account_type(self):
        accts = [hub_checks._Acct(f"user{i}", outcome="raise") for i in range(5)]
        accts += [hub_checks._Acct(f"kid{i}", kind="managed", outcome="no_token") for i in range(2)]

        lines = [line for line in self._drive(accts) if "enforces" in line]

        assert len(lines) == 2
        assert any("shared" in line and "3 account(s)" in line and "ConnectionError" in line for line in lines)
        assert any("managed" in line and "2 account(s)" in line and "no token" in line for line in lines)

    def test_a_type_with_one_good_read_does_not_warn(self):
        accts = [hub_checks._Acct("user0", outcome="raise"), hub_checks._Acct("user1")]

        assert not [line for line in self._drive(accts) if "enforces" in line]


class TestOrderingLogsNameTheRowLegibly:
    def test_a_failed_ordering_names_the_account_instead_of_the_invisible_marker(self):
        from shortlist.engine.delivery import row_marker

        plex = MagicMock()
        plex.order_collection.side_effect = RuntimeError("timed out")
        ctx = SimpleNamespace(plex=plex, config=EngineConfig(dry_run=False), progress=None)
        collection = MagicMock(ratingKey=1)
        collection.title = "Picked for You" + row_marker(100)

        lines = _logged(lambda: pipeline_mod._collection_order_phase(ctx, [(collection, [1, 2])]), level="WARNING")

        assert any("Picked for You [acct 100]" in line for line in lines)

    def test_a_dry_run_promotion_names_the_account(self, ctx: EngineContext):
        from shortlist.engine.delivery import row_marker

        ctx.config.dry_run = True
        collection = MagicMock(ratingKey=1)
        collection.title = "Picked for You" + row_marker(100)
        ctx.plex.find_owned_collections.return_value = [collection]
        ctx.write_lock = threading.Lock()

        lines = _logged(
            lambda: pipeline_mod.promote_user_rows(ctx, make_profile("sarah", account_id=100), built_for={}),
            level="INFO",
        )

        assert any("Picked for You [acct 100]: would promote" in line for line in lines)
