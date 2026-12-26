"""A Popular row's window: only watches newer than `popular_days` count towards it."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from shortlist.engine.clients.plex_pms import UNDATED
from shortlist.engine.context import EngineContext
from shortlist.engine.models import RowSpec
from shortlist.engine.rows import shared as shared_rows
from tests.conftest import make_profile, make_watched
from tests.log_support import captured_messages

NOW = datetime(2026, 12, 26, 12, tzinfo=UTC)


def _watched(title: str, days_ago: float | None, key: int):
    watch = make_watched(title, days_ago=1, rating_key=key, tmdb_id=key)
    return replace(watch, watched_at=UNDATED if days_ago is None else NOW - timedelta(days=days_ago))


def _counted(ctx: EngineContext, popular_days: int | None, histories: list[list]) -> list[str]:
    """The titles the row counted as popular, as its trace lists them."""
    ctx.run_at = NOW
    users = [make_profile(f"person{n}", account_id=100 + n, history=items) for n, items in enumerate(histories)]
    spec = RowSpec(slug="popular", name_template="Popular", size=5, shared=True, popular_days=popular_days)
    report = SimpleNamespace(users=[])
    user_report, _ = shared_rows.run_shared(ctx, spec, users, {}, {}, report)
    assert user_report.status != "error", user_report.error
    return [entry["title"].split(":")[0] for entry in user_report.trace.get("history", {}).get("recent", [])]


class TestPopularWindow:
    def test_only_watches_inside_the_window_count(self, ctx: EngineContext):
        histories = [[_watched("New", 5, 1), _watched("Old", 45, 2)], [_watched("New", 29, 1), _watched("Old", 45, 2)]]

        assert _counted(ctx, 30, histories) == ["New"]

    def test_no_window_counts_all_time(self, ctx: EngineContext):
        histories = [[_watched("New", 5, 1), _watched("Old", 400, 2)], [_watched("New", 5, 1), _watched("Old", 400, 2)]]

        assert sorted(_counted(ctx, None, histories)) == ["New", "Old"]

    def test_two_people_are_still_needed_inside_the_window(self, ctx: EngineContext):
        histories = [[_watched("Once lately", 5, 1)], [_watched("Once lately", 90, 1)]]

        assert _counted(ctx, 30, histories) == []

    def test_a_watch_with_no_date_is_left_out_and_logged(self, ctx: EngineContext):
        histories = [[_watched("Undated", None, 1)], [_watched("Undated", None, 1)]]

        with captured_messages("INFO") as lines:
            assert _counted(ctx, 30, histories) == []

        assert any("2 watch(es) with no date" in line for line in lines), lines

    def test_a_watch_with_no_date_still_counts_for_all_time(self, ctx: EngineContext):
        histories = [[_watched("Undated", None, 1)], [_watched("Undated", None, 1)]]

        assert _counted(ctx, None, histories) == ["Undated"]
