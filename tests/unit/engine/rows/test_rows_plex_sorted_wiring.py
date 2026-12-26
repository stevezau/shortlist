"""rows/personal.py hands delivery what a Plex-sorted row needs: the sort, and the keys of the person's other rows."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from threading import Lock
from types import SimpleNamespace

import pytest

from shortlist.engine.models import (
    EngineConfig,
    MediaType,
    Pick,
    RowSpec,
    UserRunReport,
    WatchedItem,
    plex_sort,
)
from shortlist.engine.rows import delivery as row_delivery
from shortlist.engine.rows import picking as row_picking
from shortlist.engine.rows import shared as shared_rows
from tests.conftest import make_profile

NOW = datetime(2026, 12, 13, tzinfo=UTC)


def _spec(**kw) -> RowSpec:
    return RowSpec(slug="gems", name_template="Gems", size=5, **kw)


def _pick() -> Pick:
    return Pick(tmdb_id=550, rating_key=1550, title="A", rank=1, reason="because", media_type=MediaType.MOVIE)


def _ledger(**entries) -> dict:
    return {("sarah", row, "1"): key for row, key in entries.items()} | {("mike", "gems", "1"): 99}


@pytest.fixture
def delivered(monkeypatch) -> list[dict]:
    calls: list[dict] = []
    for module in (row_delivery, shared_rows):
        monkeypatch.setattr(module, "deliver_rows", lambda *a, **kw: calls.append(kw))
    return calls


class TestTheLedgerReaders:
    def test_other_rows_keys_are_this_persons_other_rows_only(self):
        ctx = SimpleNamespace(delivered_keys=_ledger(gems=1, other=2, third=3))

        found = row_delivery._other_rows_keys(ctx, make_profile(slug="sarah"), _spec())

        assert found == {"1": frozenset({2, 3})}

    def test_other_rows_keys_include_what_this_run_has_already_written(self):
        ctx = SimpleNamespace(delivered_keys=_ledger(gems=1, other=2))

        found = row_delivery._other_rows_keys(
            ctx, make_profile(slug="sarah"), _spec(), claimed_this_run={("1", 8), ("2", 9)}
        )

        assert found == {"1": frozenset({2, 8}), "2": frozenset({9})}

    def test_ledger_keys_are_this_row_for_this_person(self):
        ctx = SimpleNamespace(delivered_keys=_ledger(gems=1, other=2))

        assert row_delivery._ledger_keys(ctx, make_profile(slug="sarah"), _spec()) == {"1": 1}

    def test_ledger_keys_drop_what_this_run_already_delivered(self):
        ctx = SimpleNamespace(delivered_keys=_ledger(gems=1))

        found = row_delivery._ledger_keys(ctx, make_profile(slug="sarah"), _spec(), claimed_this_run={("1", 1)})

        assert found == {}


class TestDeliveringAPersonalRow:
    def _run(self, delivered_keys: dict, spec: RowSpec, report: UserRunReport):
        user = make_profile(slug="sarah")
        ctx = SimpleNamespace(
            plex=object(), write_lock=Lock(), cancelled=lambda: False, delivered_keys=delivered_keys,
            delivered_details={}, delivery_sections=[], section_index={}, poster_artist=None,
        )  # fmt: skip
        policy = SimpleNamespace(ctx=ctx, user=user, cfg=EngineConfig(), report=report)
        pick = _pick()
        assert row_delivery.deliver_row(
            policy, spec, [pick], {"1": [pick]}, sole_row=True, stored_labels={}, order_work=None
        )  # fmt: skip

    def test_delivery_is_told_the_sort_and_the_other_rows_keys(self, delivered):
        spec = _spec(sorted_by="plex", pick_order="rating")

        self._run(_ledger(gems=1, other=2), spec, UserRunReport(username="sarah", slug="sarah"))

        assert delivered[0]["plex_sort"] == "audienceRating:desc"
        assert delivered[0]["other_rows_keys"] == {"1": frozenset({2})}
        assert delivered[0]["delivered_keys"] == {"1": 1}

    def test_a_shortlist_sorted_row_is_told_no_sort(self, delivered):
        self._run({}, _spec(), UserRunReport(username="sarah", slug="sarah"))

        assert delivered[0]["plex_sort"] is None

    def test_a_key_this_run_already_wrote_is_not_offered_as_the_rows_own(self, delivered):
        report = UserRunReport(username="sarah", slug="sarah")
        report.breakdown.append({"library_key": "1", "rating_key": 1})

        self._run(_ledger(gems=1), _spec(), report)

        assert delivered[0]["delivered_keys"] == {}


class TestDeliveringASharedRow:
    def test_delivery_is_told_the_sort(self, delivered, movies):
        watcher_a = make_profile("a", account_id=1, slug="a")
        watcher_b = make_profile("b", account_id=2, slug="b")
        item = WatchedItem(title="A", media_type=MediaType.MOVIE, watched_at=NOW, tmdb_id=550)
        watcher_a.history = [item]
        watcher_b.history = [item]
        ctx = SimpleNamespace(
            config=EngineConfig(), history_source=None, season_titles={}, run_day=1, progress=None,
            delivery_sections=[movies], section_index={"1": {550: 1550}}, delivered_details={},
            plex=object(), poster_artist=None, write_lock=threading.Lock(), cancelled=lambda: False,
        )  # fmt: skip
        spec = _spec(sorted_by="plex", pick_order="newest", min_watchers=2)

        shared_rows._shared_row(
            ctx,
            spec,
            [watcher_a, watcher_b],
            {},
            {},
            UserRunReport(username="x", slug="shared_gems"),
            "shared_gems",
        )

        assert delivered[0]["plex_sort"] == "originallyAvailableAt:desc"
        assert plex_sort(spec) == "originallyAvailableAt:desc"


class TestRatingLookups:
    @pytest.fixture
    def looked_up(self, monkeypatch) -> list[int]:
        calls: list[int] = []
        monkeypatch.setattr(row_picking, "rated_by_source", lambda picks, ctx: calls.append(1) or {})
        return calls

    def test_a_row_shortlist_sorts_by_rating_looks_ratings_up(self, looked_up):
        found = row_picking._ratings_for_row([_pick()], _spec(pick_order="rating"), SimpleNamespace())

        assert found == {}
        assert looked_up == [1]

    def test_a_row_plex_sorts_by_rating_looks_nothing_up(self, looked_up):
        found = row_picking._ratings_for_row([_pick()], _spec(pick_order="rating", sorted_by="plex"), SimpleNamespace())

        assert found is None
        assert looked_up == []

    def test_another_order_looks_nothing_up(self, looked_up):
        assert row_picking._ratings_for_row([_pick()], _spec(pick_order="best"), SimpleNamespace()) is None
        assert looked_up == []
