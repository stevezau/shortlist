"""The watchlist row in the pipeline: built from the ledger, removed only on a complete read, private."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine import run_inputs
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    MediaType,
    Pick,
    RequestSources,
    RowOverride,
    RowSpec,
    SeerrTarget,
    UserRunReport,
)
from shortlist.engine.plex.delivery import row_marker
from shortlist.engine.rows import delivery as row_delivery
from shortlist.engine.rows import pools as row_pools
from shortlist.engine.rows.watchlist import WatchlistLedger, WatchlistTitle
from tests.conftest import NOW, fake_media_item, make_profile, make_watched, plextv_user
from tests.unit.engine.pipeline_support import label_collections

SEERR = RequestSources(overseerr=SeerrTarget(url="http://s", api_key="k"))


def _run_one(ctx: EngineContext, mock_plextv, profile) -> UserRunReport:
    mock_plextv.users = [plextv_user(profile.plex_account_id, profile.username)]
    return pipeline_mod.run(ctx, [profile]).users[0]


def _spec(slug: str = "saved", **kw) -> RowSpec:
    return RowSpec(slug=slug, name_template="From your watchlist", size=5, watchlist_row=True, **kw)


def _ledger(*tmdb_ids: int, person: int = 100, complete: bool = True) -> WatchlistLedger:
    titles = [WatchlistTitle(tmdb_id=t, media_type=MediaType.MOVIE, title=f"t{t}") for t in tmdb_ids]
    return WatchlistLedger(titles={person: titles}, read={person} if complete else set())


def _prior_pick(tmdb_id: int, *, built_at=None) -> Pick:
    return Pick(
        tmdb_id=tmdb_id,
        rating_key=0,
        title=f"t{tmdb_id}",
        rank=1,
        reason="On your watchlist",
        media_type=MediaType.MOVIE,
        collection_slug="saved",
        section_key="1",
        built_at=built_at,
    )


def _seed_server(ctx: EngineContext) -> object:
    """Their watchlist row already on Plex, beside a sibling row under the same label."""
    ctx.plex.sections.return_value[0].key = "1"
    existing = fake_media_item(4242, "From your watchlist" + row_marker(100))
    sibling = fake_media_item(4343, "✨ Movies Picked for You" + row_marker(100))
    ctx.plex.find_owned_collections.return_value = [existing, sibling]
    return existing


class TestWatchlistRow:
    def test_the_row_delivers_the_ledger_and_never_gathers(self, ctx: EngineContext, mock_plextv, mock_tmdb):
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True)
        ctx.watchlist_ledger = _ledger(10, 20, 30)  # 30 is not in the library

        report = _run_one(ctx, mock_plextv, make_profile("sarah", account_id=100))

        assert [p.tmdb_id for p in report.picks] == [10, 20]
        assert all(p.sources == ["watchlist"] and p.collection_slug == "saved" for p in report.picks)
        mock_tmdb.suggestions.assert_not_called()
        assert {entry["decision"] for entry in report.trace["selection"]} == {"watchlist"}

    def test_plex_can_sort_the_row(self, ctx: EngineContext, mock_plextv):
        ctx.config = replace(ctx.config, rows=[_spec(sorted_by="plex", pick_order="shuffle")], rows_defined=True)
        ctx.watchlist_ledger = _ledger(10, 20)

        report = _run_one(ctx, mock_plextv, make_profile("sarah", account_id=100))

        ctx.plex.create_collection.assert_not_called()
        _section, _title, keys, sort = ctx.plex.create_smart_collection.call_args.args
        assert (keys, sort) == ([p.rating_key for p in report.picks], "random")

    def test_an_empty_row_is_removed_when_the_read_was_complete(self, ctx: EngineContext, mock_plextv):
        existing = _seed_server(ctx)
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True)
        ctx.watchlist_ledger = _ledger(complete=True)

        report = _run_one(ctx, mock_plextv, make_profile("sarah", account_id=100))

        ctx.plex.delete_owned_collection.assert_called_once()
        assert ctx.plex.delete_owned_collection.call_args.args[0] is existing
        assert report.removed_deliveries == [{"row_slug": "saved", "library_key": "1"}]
        assert report.picks == []

    def test_a_row_whose_titles_are_all_watched_is_removed(self, ctx: EngineContext, mock_plextv, monkeypatch):
        existing = _seed_server(ctx)
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True)
        ctx.watchlist_ledger = _ledger(10, 20)
        original = row_pools.RowPolicy.load_watched_breakdown

        def watched(self):
            original(self)
            self.watched_movies |= {10, 20}

        monkeypatch.setattr(row_pools.RowPolicy, "load_watched_breakdown", watched)

        report = _run_one(ctx, mock_plextv, make_profile("sarah", account_id=100))

        assert ctx.plex.delete_owned_collection.call_args.args[0] is existing
        assert report.picks == []

    def test_an_empty_row_is_left_alone_when_that_persons_read_was_incomplete(self, ctx: EngineContext, mock_plextv):
        _seed_server(ctx)
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True)
        ctx.watchlist_ledger = _ledger(complete=False)

        report = _run_one(ctx, mock_plextv, make_profile("sarah", account_id=100))

        ctx.plex.delete_owned_collection.assert_not_called()
        assert report.removed_deliveries == []

    def test_one_persons_failed_read_does_not_spare_anothers_empty_row(self, ctx: EngineContext, mock_plextv):
        _seed_server(ctx)
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True)
        ctx.watchlist_ledger = WatchlistLedger(titles={100: [], 200: []}, read={100})

        _run_one(ctx, mock_plextv, make_profile("sarah", account_id=100))

        ctx.plex.delete_owned_collection.assert_called_once()

    def test_a_dry_run_reports_the_removal_and_deletes_nothing(self, ctx: EngineContext, mock_plextv):
        _seed_server(ctx)
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True, dry_run=True)
        ctx.watchlist_ledger = _ledger(complete=True)

        report = _run_one(ctx, mock_plextv, make_profile("sarah", account_id=100))

        ctx.plex.delete_owned_collection.assert_not_called()
        assert report.diff.deleted == ["From your watchlist"]

    def test_an_idle_person_still_gets_tonights_watchlist(self, ctx: EngineContext, mock_plextv):
        # Every condition the idle hold needs on a pooled row: a hold ceiling, a refresh night, a row built 5
        # days ago and nothing watched for 30. A held row would redeliver last night's pick.
        ctx.config = replace(
            ctx.config, rows=[_spec(refresh_days=1)], rows_defined=True, idle_hold_days=28, min_history=1
        )
        ctx.run_day = date(2026, 6, 15).toordinal()
        ctx.run_at = NOW
        ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=30, rating_key=999)]
        ctx.previous_picks = {("sarah", "saved", "1"): [_prior_pick(20, built_at=NOW - timedelta(days=5))]}
        ctx.previous_recipes = {}
        ctx.watchlist_ledger = _ledger(10)

        report = _run_one(ctx, mock_plextv, make_profile("sarah", account_id=100))

        assert [p.tmdb_id for p in report.picks] == [10]

    def test_a_cold_person_still_gets_their_row(self, ctx: EngineContext, mock_plextv, mock_tmdb):
        ctx.history_source.fetch.return_value = []
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True, cold_start="skip")
        ctx.watchlist_ledger = _ledger(10)

        report = _run_one(ctx, mock_plextv, make_profile("sarah", account_id=100))

        assert [p.tmdb_id for p in report.picks] == [10]
        mock_tmdb.suggestions.assert_not_called()

    def test_each_row_is_labelled_for_its_owner_and_hidden_from_the_other(self, ctx: EngineContext, mock_plextv):
        """Privacy: one person's watchlist lands only in their own labelled collection, and the other
        person's share filter excludes that label, exactly as for every per-person row."""
        sarah, mike = make_profile("sarah", account_id=100), make_profile("mike", account_id=200)
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(200, "mike")]
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True)
        ctx.watchlist_ledger = WatchlistLedger(
            titles={
                100: [WatchlistTitle(10, MediaType.MOVIE, "t10")],
                200: [WatchlistTitle(20, MediaType.MOVIE, "t20")],
            },
            read={100, 200},
        )
        label_collections(ctx)

        report = pipeline_mod.run(ctx, [sarah, mike])

        assert report.ok
        delivered = {
            call.args[1]: [int(i.ratingKey) for i in call.args[2]] for call in ctx.plex.create_collection.call_args_list
        }
        assert delivered[next(t for t in delivered if row_marker(100) in t)] == [1010]
        assert delivered[next(t for t in delivered if row_marker(200) in t)] == [1020]
        sarah_filters = next(u for u in mock_plextv.users if u.id == 100).filters
        mike_filters = next(u for u in mock_plextv.users if u.id == 200).filters
        assert sarah_filters["filterMovies"] == "label!=Shortlist_mike"
        assert mike_filters["filterMovies"] == "label!=Shortlist_sarah"


class TestTheLedgerLoad:
    @staticmethod
    def _spy(monkeypatch, rosters: list[list[int]] | None = None) -> list[list[int]]:
        """Record who each read was for, and with ``rosters`` who the accounts were matched against."""
        calls: list[list[int]] = []

        def collect(target, roster, viewers, **kw):
            calls.append([v.plex_account_id for v in viewers])
            if rosters is not None:
                rosters.append([p.plex_account_id for p in roster])
            return _ledger(10)

        monkeypatch.setattr(run_inputs, "collect_watchlists", collect)
        return calls

    def test_it_is_read_once_for_the_people_in_the_run(self, ctx: EngineContext, mock_plextv, monkeypatch):
        calls = self._spy(monkeypatch)
        ctx.config = replace(ctx.config, rows=[_spec(), _spec("saved-2")], rows_defined=True, request_sources=SEERR)
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(101, "mike")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=101)])

        assert calls == [[100, 101]]
        assert ctx.watchlist_ledger is not None

    def test_only_people_in_the_rows_audience_are_read(self, ctx: EngineContext, mock_plextv, monkeypatch):
        calls = self._spy(monkeypatch)
        ctx.config = replace(
            ctx.config, rows=[_spec(audience=frozenset({101}))], rows_defined=True, request_sources=SEERR
        )
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(101, "mike")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=101)])

        assert calls == [[101]]

    def test_a_scoped_run_matches_accounts_against_the_whole_roster(self, ctx: EngineContext, mock_plextv, monkeypatch):
        """An account two people could claim belongs to neither, which only the whole roster can show."""
        rosters: list[list[int]] = []
        calls = self._spy(monkeypatch, rosters)
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True, request_sources=SEERR)
        sarah, mike = make_profile("sarah", account_id=100), make_profile("mike", account_id=101)
        ctx.roster = [sarah, mike]
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(101, "mike")]

        pipeline_mod.run(ctx, [sarah])

        assert calls == [[100]]
        assert rosters == [[100, 101]]

    def test_a_person_who_muted_the_row_is_not_read(self, ctx: EngineContext, mock_plextv, monkeypatch):
        calls = self._spy(monkeypatch)
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True, request_sources=SEERR)
        muted = make_profile("sarah", account_id=100, row_overrides={"saved": RowOverride(muted=True)})
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(101, "mike")]

        pipeline_mod.run(ctx, [muted, make_profile("mike", account_id=101)])

        assert calls == [[101]]

    def test_no_seerr_means_no_read_and_no_removal(self, ctx: EngineContext, mock_plextv, monkeypatch):
        monkeypatch.setattr(run_inputs, "collect_watchlists", lambda *a, **kw: pytest.fail("read with no Seerr"))
        monkeypatch.setattr(row_delivery, "remove_row", lambda *a, **kw: pytest.fail("removed with no Seerr"))
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True, request_sources=None)
        mock_plextv.users = [plextv_user(100, "sarah")]

        report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        assert ctx.watchlist_ledger is None
        assert report.users[0].picks == []

    def test_a_run_scoped_to_another_row_reads_nothing_and_removes_nothing(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        monkeypatch.setattr(run_inputs, "collect_watchlists", lambda *a, **kw: pytest.fail("read for a row not due"))
        _seed_server(ctx)
        ctx.config = replace(
            ctx.config,
            rows=[_spec(), RowSpec(slug="picked", name_template="Picked for You", size=5)],
            rows_defined=True,
            request_sources=SEERR,
            build_only=frozenset({"picked"}),
        )
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

        ctx.plex.delete_owned_collection.assert_not_called()

    def _blank_night(self, ctx: EngineContext, mock_plextv, monkeypatch, *, holders: list[str]) -> None:
        """Sarah and Mike both read empty and complete; ``holders`` had a watchlist row on the last run."""
        _seed_server(ctx)
        monkeypatch.setattr(
            run_inputs,
            "collect_watchlists",
            lambda *a, **kw: WatchlistLedger(titles={100: [], 101: []}, read={100, 101}),
        )
        ctx.config = replace(ctx.config, rows=[_spec()], rows_defined=True, request_sources=SEERR)
        ctx.previous_picks = {(slug, "saved", "1"): [_prior_pick(10)] for slug in holders}
        mock_plextv.users = [plextv_user(100, "sarah"), plextv_user(101, "mike")]
        pipeline_mod.run(ctx, [make_profile("sarah", account_id=100), make_profile("mike", account_id=101)])

    def test_everyone_reading_empty_removes_no_row(self, ctx: EngineContext, mock_plextv, monkeypatch):
        self._blank_night(ctx, mock_plextv, monkeypatch, holders=["sarah", "mike"])

        ctx.plex.delete_owned_collection.assert_not_called()
        assert ctx.watchlist_ledger is not None
        assert ctx.watchlist_ledger.read == set()

    def test_a_list_known_to_hold_a_title_that_reads_empty_removes_no_row(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        """A run made because a title arrived: only one person had a row, so the two-people guard says nothing."""
        ctx.watchlists_listed = True
        self._blank_night(ctx, mock_plextv, monkeypatch, holders=["sarah"])

        ctx.plex.delete_owned_collection.assert_not_called()

    def test_one_person_emptying_their_watchlist_still_loses_their_row(
        self, ctx: EngineContext, mock_plextv, monkeypatch
    ):
        self._blank_night(ctx, mock_plextv, monkeypatch, holders=["sarah"])

        ctx.plex.delete_owned_collection.assert_called_once()
