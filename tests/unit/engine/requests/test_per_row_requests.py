"""A multi-row run must behave like one sub-run per row: each row gates on its OWN floors, spends its
own share of the rating budget, files into its own Sonarr/Radarr target, and competes fairly for the
run's slots.

Before this, one flat demand-ranked list decided everything: whichever row held the highest-demand
titles took every slot and every rating lookup, every night, since that ranking barely moves.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from shortlist.engine.models import (
    MediaType,
    MissingTitle,
    RequestConfig,
    RequestOverrides,
    TitleKey,
)
from shortlist.engine.requests import missing as requests_mod
from shortlist.engine.requests.config import resolve_request_config
from shortlist.engine.requests.missing import RowRequest
from tests.unit.engine.requests.requests_support import RADARR, SONARR, FakeArr, FakeMdbList, FakeTmdb, demand_of


def _cfg(**kw) -> RequestConfig:
    defaults = dict(
        enabled=True,
        radarr=RADARR,
        sonarr=SONARR,
        min_rating=7.0,
        min_votes=100,
        min_demand=1,
        max_per_run=10,
        auto_send=True,
        auto_min_demand=1,
        auto_min_rating=0.0,
    )
    defaults.update(kw)
    return RequestConfig(**defaults)


def _title(tmdb_id: int, *, rating: float = 8.0, demand: int = 1, media=MediaType.MOVIE) -> MissingTitle:
    return MissingTitle(tmdb_id, f"t{tmdb_id}", media, 2021, rating, 500, demand=demand)


def _rows(*pairs: tuple[str, RequestConfig, dict]) -> list[RowRequest]:
    return [RowRequest(slug, cfg, demand) for slug, cfg, demand in pairs]


@pytest.fixture
def radarr(monkeypatch):
    """One FakeArr per distinct target, so a test can see WHICH target a title was filed into."""
    made: dict[tuple, FakeArr] = {}

    def factory(target, **kw):
        made.setdefault((target.root_folder, target.quality_profile_id), FakeArr())
        return made[(target.root_folder, target.quality_profile_id)]

    monkeypatch.setattr(requests_mod, "RadarrClient", factory)
    return made


def _record_clients(monkeypatch) -> list[tuple[str, list[float] | None, FakeArr]]:
    """Record every Radarr client built, as (root folder, write clock, fake)."""
    built: list[tuple[str, list[float] | None, FakeArr]] = []

    def factory(target, **kw):
        fake = FakeArr()
        built.append((target.root_folder, kw.get("write_clock"), fake))
        return fake

    monkeypatch.setattr(requests_mod, "RadarrClient", factory)
    return built


class TestWhoAskedCountsAsAPersonWhoWantsIt:
    FILM = TitleKey(1, MediaType.MOVIE)

    def _run(self, asked: set[str], **cfg):
        wanted = replace(_title(1), wanters={"alex"})
        rows = _rows(("picked", _cfg(**cfg), demand_of(wanted)))
        return requests_mod.request_missing(
            _cfg(**cfg), FakeTmdb(), rows, dry_run=False, min_write_interval=0.0, asked={self.FILM: asked}
        )

    def test_a_title_reaches_the_number_with_the_people_who_asked(self, radarr):
        report = self._run({"sam"}, min_demand=2, auto_min_demand=2)

        [sent] = report.sent
        assert (sent.demand, sent.wanters) == (2, {"alex", "sam"})

    def test_somebody_whose_row_found_it_and_who_asked_too_counts_once(self, radarr):
        report = self._run({"alex"}, auto_min_demand=2)

        assert report.sent == []
        assert [m.detail for m in report.queued] == [
            "wanted by fewer than 2 people, your minimum for automatic sending"
        ]


class TestEachRowGatesOnItsOwnFloors:
    def test_a_strict_row_rejects_what_a_lenient_row_accepts(self, radarr):
        base = _cfg()
        strict = replace(base, min_rating=9.0)
        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(
                ("strict", strict, demand_of(_title(1, rating=7.5))), ("loose", base, demand_of(_title(2, rating=7.5)))
            ),
            dry_run=False,
        )
        assert report.considered_by_row == {"strict": 0, "loose": 1}
        assert [m.title for m in report.sent] == ["t2"]

    def test_min_demand_is_counted_within_the_row_not_across_rows(self, radarr):
        """One person wanting a title in two rows is demand 1 in each. A row asking for 2 people must
        not be satisfied by one person appearing in a second row."""
        base = _cfg(min_demand=2)
        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("a", base, demand_of(_title(1, demand=1))), ("b", base, demand_of(_title(1, demand=1)))),
            dry_run=False,
        )
        assert report.sent == []

    def test_a_rows_year_window_applies_only_to_it(self, radarr):
        base = _cfg()
        modern = replace(base, min_year=2020)
        old = MissingTitle(1, "old", MediaType.MOVIE, 1999, 8.0, 500, demand=1)
        other = MissingTitle(2, "old2", MediaType.MOVIE, 1999, 8.0, 500, demand=1)
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("modern", modern, demand_of(old)), ("any", base, demand_of(other))), dry_run=False
        )
        assert [m.title for m in report.sent] == ["old2"]

    def test_auto_send_off_on_one_row_does_not_stop_another(self, radarr):
        base = _cfg()
        manual = replace(base, auto_send=False)
        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("manual", manual, demand_of(_title(1))), ("auto", base, demand_of(_title(2)))),
            dry_run=False,
        )
        assert [m.title for m in report.sent] == ["t2"]
        assert [(m.title, m.detail) for m in report.queued] == [("t1", "auto-send is off")]


class TestEachRowFilesIntoItsOwnTarget:
    def test_a_title_goes_to_the_claiming_rows_root_folder_and_profile(self, radarr):
        base = _cfg()
        kids = resolve_request_config(base, RequestOverrides(radarr_root_folder="/kids", radarr_quality_profile_id=9))
        requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("kids", kids, demand_of(_title(1))), ("main", base, demand_of(_title(2)))),
            dry_run=False,
        )
        assert [t for t, _ in radarr[("/kids", 9)].movie_calls] == [1]
        assert [t for t, _ in radarr[("/movies", 1)].movie_calls] == [2]

    def test_rows_sharing_a_target_share_one_client(self, monkeypatch):
        """One client per distinct target: a client per row would be a client per row's worth of writes."""
        built = _record_clients(monkeypatch)
        base = _cfg()
        requests_mod.request_missing(
            base, FakeTmdb(), _rows(("a", base, demand_of(_title(1))), ("b", base, demand_of(_title(2)))), dry_run=False
        )
        sending = [fake for _, clock, fake in built if clock is not None]  # the reconcile client has no clock
        assert len(sending) == 1
        assert sorted(t for t, _ in sending[0].movie_calls) == [1, 2]

    def test_targets_on_one_server_share_a_write_clock(self, monkeypatch):
        """The plex-safety write throttle is one per SERVER, however many folders the rows file into."""
        built = _record_clients(monkeypatch)
        base = _cfg()
        kids = resolve_request_config(base, RequestOverrides(radarr_root_folder="/kids"))
        requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("kids", kids, demand_of(_title(1))), ("main", base, demand_of(_title(2)))),
            dry_run=False,
        )
        sending = [(folder, clock) for folder, clock, _ in built if clock is not None]
        assert sorted(folder for folder, _ in sending) == ["/kids", "/movies"]
        assert sending[0][1] is sending[1][1]


class TestTheRunCeilingIsSharedFairly:
    def test_one_row_cannot_take_every_slot(self, radarr):
        """The starvation this feature exists to fix: row A holds the highest-demand titles, so under
        a single flat ranking it took the whole cap every night and row B never sent anything."""
        base = _cfg(max_per_run=4)
        hot = demand_of(*[_title(i, demand=50) for i in range(1, 10)])
        cold = demand_of(*[_title(i, demand=1) for i in range(100, 110)])
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("hot", base, hot), ("cold", base, cold)), dry_run=False
        )
        assert report.sent_by_row == {"hot": 2, "cold": 2}

    def test_a_rows_own_max_binds_below_the_global(self, radarr):
        """The owner's case: global 10, one row capped at 3 -> 3."""
        base = _cfg(max_per_run=10)
        capped = resolve_request_config(base, RequestOverrides(max_per_row=3))
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("only", capped, demand_of(*[_title(i) for i in range(1, 20)]))), dry_run=False
        )
        assert len(report.sent) == 3

    def test_a_row_cannot_raise_the_global_ceiling(self, radarr):
        base = _cfg(max_per_run=2)
        greedy = resolve_request_config(base, RequestOverrides(max_per_row=99))
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("greedy", greedy, demand_of(*[_title(i) for i in range(1, 20)]))), dry_run=False
        )
        assert len(report.sent) == 2

    def test_overflow_is_queued_not_lost(self, radarr):
        base = _cfg(max_per_run=1)
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("a", base, demand_of(_title(1), _title(2)))), dry_run=False
        )
        assert len(report.sent) == 1
        assert [m.detail for m in report.queued] == ["over your per-run limit of 1"]


class TestCollisionsAcrossRows:
    def test_a_title_both_rows_want_is_sent_once(self, radarr):
        base = _cfg()
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("a", base, demand_of(_title(1))), ("b", base, demand_of(_title(1)))), dry_run=False
        )
        assert [t for t, _ in radarr[("/movies", 1)].movie_calls] == [1]
        assert len(report.sent) == 1

    def test_it_is_filed_under_the_earlier_rows_target(self, radarr):
        base = _cfg()
        kids = resolve_request_config(base, RequestOverrides(radarr_root_folder="/kids"))
        requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("kids", kids, demand_of(_title(1))), ("main", base, demand_of(_title(1)))),
            dry_run=False,
        )
        assert [t for t, _ in radarr[("/kids", 1)].movie_calls] == [1]
        # The base target's client exists — `_apply_arr_state` reconciles through it — but nothing
        # was filed into it.
        assert radarr[("/movies", 1)].movie_calls == []

    def test_a_row_that_lost_the_collision_does_not_queue_it_as_overflow(self, radarr):
        """It WAS sent — just under the other row. Queueing it would show the owner a title in the
        inbox that Radarr already has."""
        base = _cfg()
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("a", base, demand_of(_title(1))), ("b", base, demand_of(_title(1)))), dry_run=False
        )
        assert report.queued == []


class TestTheLookupBudgetIsSharedToo:
    """The rating gate is where a row is really starved: with one shared budget, row A's candidates
    consume every lookup and row B reaches allocation with nothing rated to put in its slots."""

    def test_both_rows_get_titles_rated(self, radarr):
        base = _cfg(rating_source="imdb", max_per_run=10)
        big = demand_of(*[_title(i) for i in range(1, 300)])
        other = demand_of(*[_title(i) for i in range(1000, 1300)])
        mdb = FakeMdbList({})
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("a", base, big), ("b", base, other)), dry_run=True, mdblist=mdb
        )
        assert report.examined_by_row["a"] > 0
        assert report.examined_by_row["b"] > 0

    def test_an_unspent_share_passes_to_the_next_row(self, radarr):
        """Row A has two titles and cannot use its half, so row B gets the rest — the same
        redistribution the slot allocator does."""
        base = _cfg(rating_source="imdb", max_per_run=10)
        mdb = FakeMdbList({})
        requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(
                ("a", base, demand_of(_title(1), _title(2))),
                ("b", base, demand_of(*[_title(i) for i in range(10, 400)])),
            ),
            dry_run=True,
            mdblist=mdb,
        )
        assert mdb.live_lookups == requests_mod._lookup_budget(base.max_per_run)

    def test_a_title_in_two_rows_costs_one_live_lookup(self, radarr):
        """The second row's read is a cache hit, so overlap never doubles the quota spend."""
        base = _cfg(rating_source="imdb")
        mdb = FakeMdbList({})
        requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("a", base, demand_of(_title(1))), ("b", base, demand_of(_title(1)))),
            dry_run=True,
            mdblist=mdb,
        )
        assert mdb.live_lookups == 1


class TestReportingPerRow:
    def test_the_report_breaks_every_stage_down_by_row(self, radarr):
        """A run-wide total cannot answer "why did the kids row send nothing" once each row has its
        own floors and its own budget share."""
        base = _cfg(max_per_run=4)
        strict = replace(base, min_rating=9.9)
        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("strict", strict, demand_of(_title(1))), ("ok", base, demand_of(_title(2)))),
            dry_run=False,
        )
        assert report.pool_by_row == {"strict": 1, "ok": 1}
        assert report.considered_by_row == {"strict": 0, "ok": 1}
        assert report.sent_by_row == {"ok": 1}


class TestDegenerateCases:
    def test_no_rows_sends_nothing_and_does_not_raise(self, radarr):
        report = requests_mod.request_missing(_cfg(), FakeTmdb(), [], dry_run=False)
        assert (report.sent, report.queued, report.outcomes) == ([], [], [])

    def test_a_row_with_an_empty_demand_map_is_harmless(self, radarr):
        base = _cfg()
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("empty", base, {}), ("real", base, demand_of(_title(1)))), dry_run=False
        )
        assert [m.title for m in report.sent] == ["t1"]

    def test_an_unconfigured_arr_on_one_row_does_not_stop_the_other(self, radarr):
        """A row whose target is missing holds its own title with the reason; the other row still sends."""
        base = _cfg()
        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("none", replace(base, radarr=None), demand_of(_title(1))), ("ok", base, demand_of(_title(2)))),
            dry_run=False,
        )
        assert [m.title for m in report.sent] == ["t2"]
        assert [(m.title, m.detail.split(".")[0]) for m in report.queued] == [("t1", "Radarr isn't fully set up")]

    def test_a_show_and_a_movie_with_the_same_id_are_two_titles(self, radarr, monkeypatch):
        sonarr_fake = FakeArr()
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr_fake)
        base = _cfg()
        movie = _title(550)
        show = MissingTitle(550, "show", MediaType.SHOW, 2021, 8.0, 500, demand=1)
        report = requests_mod.request_missing(
            base, FakeTmdb(tvdb={550: 900}), _rows(("a", base, demand_of(movie, show))), dry_run=False
        )
        assert len(report.sent) == 2


class TestTheRateLimitStopsTheWholeRun:
    """Once MDBList's daily quota is spent, asking again can only produce another 429, so the remaining
    rows must not each fire a doomed request and log their own "daily limit reached"."""

    @staticmethod
    def _pool(n: int, start: int):
        return demand_of(*(_title(start + i) for i in range(n)))

    def test_later_rows_do_not_re_ask_a_spent_quota(self, radarr):
        base = _cfg(rating_source="imdb", max_per_run=10)
        mdb = FakeMdbList({}, rate_limit_after=2)
        rows = _rows(*[(f"r{i}", base, self._pool(20, i * 100)) for i in range(4)])

        report = requests_mod.request_missing(base, FakeTmdb(), rows, dry_run=True, mdblist=mdb)

        # 2 successful + the one that discovers the 429. Four rows must not mean four discoveries.
        assert mdb.live_lookups == 3
        assert report.ratings_rate_limited is True

    def test_the_run_still_completes_on_tmdb_ratings(self, radarr):
        """Falling back is the point — a spent quota must degrade the run, never end it."""
        base = _cfg(rating_source="imdb", max_per_run=10)
        mdb = FakeMdbList({}, rate_limit_after=2)
        rows = _rows(*[(f"r{i}", base, self._pool(20, i * 100)) for i in range(4)])

        report = requests_mod.request_missing(base, FakeTmdb(), rows, dry_run=True, mdblist=mdb)

        assert len(report.sent) == 10, "the run still fills its cap from TMDB scores"
        assert all(report.examined_by_row[f"r{i}"] > 0 for i in range(1, 4)), "no row is left unrated"


class TestOneInboxRowPerTitle:
    """Per-row demand means a title several rows want exists as several MissingTitle objects. Only one may
    reach `report.queued`: `request_candidates` is UNIQUE on (tmdb_id, media_type), so two would fail
    the WHOLE inbox write."""

    def _manual(self, **kw):
        return _cfg(auto_send=False, **kw)

    def test_a_title_two_rows_queued_yields_one_row(self, radarr):
        base = self._manual()
        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("a", base, demand_of(_title(550))), ("b", base, demand_of(_title(550)))),
            dry_run=True,
        )
        keys = [(m.tmdb_id, m.media_type) for m in report.queued]
        assert len(keys) == len(set(keys)) == 1

    def test_the_surviving_row_keeps_every_rows_evidence(self, radarr):
        """The inbox exists to say WHO wanted a title and from WHICH row — dropping a copy silently
        would drop half that answer."""
        base = self._manual()
        a, b = _title(550), _title(550)
        a.wanters, b.wanters = {"sarah"}, {"mike"}
        a.tags, b.tags = {"kids"}, {"prestige"}
        b.demand = 4

        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("a", base, demand_of(a)), ("b", base, demand_of(b))), dry_run=True
        )

        kept = report.queued[0]
        assert kept.wanters == {"sarah", "mike"}
        assert kept.tags == {"kids", "prestige"}
        # Max, never the sum: a person in two rows is one person, and summing invents a second.
        assert kept.demand == 4

    def test_a_title_sent_under_one_row_is_not_queued_by_another(self, radarr):
        """It went out; an inbox row would name a title Radarr already has."""
        auto = _cfg(max_per_run=5)
        manual = _cfg(auto_send=False)
        report = requests_mod.request_missing(
            auto,
            FakeTmdb(),
            _rows(("sender", auto, demand_of(_title(550))), ("waiter", manual, demand_of(_title(550)))),
            dry_run=False,
        )
        assert [m.tmdb_id for m in report.sent] == [550]
        assert report.queued == []


class TestTagsSurviveTheRowSplit:
    """The guide promises a requested title carries "the tags of every per-person row they're in". Per-row
    demand splits one title into one object per row and only the CLAIMING row's object is sent, so the
    tags must be merged or Radarr rules cannot tell which rows asked."""

    def test_a_sent_title_carries_every_wanting_rows_tags(self, radarr):
        base = _cfg()
        kids, prestige = _title(550), _title(550)
        kids.tags, prestige.tags = {"kids", "sarah"}, {"prestige", "mike"}

        requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("kids", base, demand_of(kids)), ("prestige", base, demand_of(prestige))),
            dry_run=False,
        )

        assert radarr[("/movies", 1)].tag_calls == [{"kids", "sarah", "prestige", "mike"}]

    def test_a_sent_title_names_everyone_who_wanted_it(self, radarr):
        base = _cfg()
        a, b = _title(550), _title(550)
        a.wanters, b.wanters = {"sarah"}, {"mike"}

        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("a", base, demand_of(a)), ("b", base, demand_of(b))), dry_run=False
        )

        assert report.sent[0].wanters == {"sarah", "mike"}

    def test_demand_is_deliberately_not_merged(self, radarr):
        """It is the floor `min_demand` is checked against, so merging would let one row's popularity
        satisfy another row's threshold — the cross-row leak this whole feature removed."""
        strict = _cfg(min_demand=3)
        loose = _cfg(min_demand=1)
        lonely, popular = _title(550, demand=1), _title(550, demand=9)

        report = requests_mod.request_missing(
            strict,
            FakeTmdb(),
            _rows(("strict", strict, demand_of(lonely)), ("loose", loose, demand_of(popular))),
            dry_run=False,
        )

        assert report.pool_by_row == {"strict": 0, "loose": 1}, "the strict row must not borrow demand"


class TestTaggingEndToEnd:
    """The person and row tags must still reach Radarr once demand is split per row.

    Per-row demand makes them accumulate separately, which is where one could silently go missing.
    The target's global tag is added by the client (`arr.py::_tag_ids`, tested in test_arr.py).
    """

    def test_the_person_and_row_tags_reach_the_client(self, radarr):
        base = _cfg()
        title = _title(550)
        title.tags = {"sarah", "picked-for-family"}  # person tag + row tag, as _record_demand builds them

        requests_mod.request_missing(base, FakeTmdb(), _rows(("picked", base, demand_of(title))), dry_run=False)

        assert radarr[("/movies", 1)].tag_calls == [{"sarah", "picked-for-family"}]

    def test_a_queued_title_keeps_its_tags_for_the_later_approval(self, radarr):
        """The inbox row is what an approval months later is built from, so the tags have to survive
        being queued, not just being sent."""
        base = _cfg(auto_send=False)
        title = _title(550)
        title.tags = {"sarah", "kids"}

        report = requests_mod.request_missing(base, FakeTmdb(), _rows(("kids", base, demand_of(title))), dry_run=False)

        assert report.queued[0].tags == {"sarah", "kids"}

    def test_shows_route_to_sonarr_with_their_tags(self, radarr, monkeypatch):
        sonarr_fake = FakeArr()
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr_fake)
        base = _cfg()
        show = MissingTitle(70, "show", MediaType.SHOW, 2021, 8.0, 500, demand=1)
        show.tags = {"sarah", "tv-row"}

        requests_mod.request_missing(
            base, FakeTmdb(tvdb={70: 900}), _rows(("tv", base, demand_of(show))), dry_run=False
        )

        assert sonarr_fake.tag_calls == [{"sarah", "tv-row"}]


class TestARowSetToNeverAskDoesNotAsk:
    """`max_per_row=0` is a row the editor describes as "never asks for anything on its own", not one that
    inherits the run cap. Asserted end to end, along the whole path the owner's setting travels."""

    def test_zero_sends_nothing_while_the_other_row_still_works(self, radarr):
        base = _cfg(max_per_run=6)
        never = resolve_request_config(base, RequestOverrides(max_per_row=0))
        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(
                ("never", never, demand_of(*[_title(i) for i in range(1, 9)])),
                ("normal", base, demand_of(*[_title(i) for i in range(100, 109)])),
            ),
            dry_run=False,
        )
        assert report.sent_by_row.get("never", 0) == 0, "a row set to 0 must send nothing"
        assert report.sent_by_row["normal"] == 6, "and must hand its whole share to the other row"

    def test_its_titles_still_reach_the_inbox_for_approval(self, radarr):
        """The caption promises exactly this: "its picks still wait in Requests for you to approve"."""
        base = _cfg(max_per_run=6)
        never = resolve_request_config(base, RequestOverrides(max_per_row=0))
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("never", never, demand_of(_title(1), _title(2)))), dry_run=False
        )
        assert report.sent == []
        assert {m.tmdb_id for m in report.queued} == {1, 2}

    def test_the_claiming_row_is_stamped_on_every_sent_title(self, radarr):
        """`row_slug` is what an approval months later uses to pick the right Arr target, and it can
        no longer be derived from `why` now that provenance is merged across rows."""
        base = _cfg(max_per_run=4)
        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("a", base, demand_of(_title(1))), ("b", base, demand_of(_title(2)))),
            dry_run=False,
        )
        assert {m.row_slug for m in report.sent} == {"a", "b"}


class TestTheClaimingRowSurvivesTheRequeuePath:
    """When an earlier row held the title back, its copy is already in `report.queued` and `_dedupe_queued`
    keeps the earliest. That surviving inbox row must still name the row that claimed it, or an approval
    falls back to the earliest `why` entry and files it in the wrong place.

    Scenario: a kids row (earlier, auto-send off, /kids) and a main row (later, auto-send on,
    /movies) both want a title. Main claims it, Radarr errors, the title is queued — and a later
    approval must send it to /movies, not /kids.
    """

    def _rows_for(self):
        base = _cfg(max_per_run=5)
        kids = replace(base, auto_send=False)
        return base, _rows(("kids", kids, demand_of(_title(1))), ("main", base, demand_of(_title(1))))

    def test_the_queued_row_carries_the_row_that_actually_claimed_it(self, monkeypatch):
        fake = FakeArr(raise_on=1)  # Radarr rejects it, so the claim is requeued
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        base, rows = self._rows_for()

        report = requests_mod.request_missing(base, FakeTmdb(), rows, dry_run=False)

        assert len(report.queued) == 1
        assert report.queued[0].row_slug == "main", "the inbox row must name the row that sent it"

    def test_the_queued_row_carries_the_real_failure_not_a_threshold_note(self, monkeypatch):
        """The earlier row's copy said "auto-send is off". That is not why it is not here — Radarr
        rejected it — and losing that re-opens "a failed auto-send used to vanish"."""
        fake = FakeArr(raise_on=1)
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        base, rows = self._rows_for()

        report = requests_mod.request_missing(base, FakeTmdb(), rows, dry_run=False)

        assert "boom" in report.queued[0].detail
        assert "auto-send is off" not in report.queued[0].detail

    def test_a_row_held_by_its_own_cap_is_told_so(self, radarr):
        """And not "over your per-run limit", which points at a global setting the owner can
        raise forever without effect."""
        base = _cfg(max_per_run=5)
        capped = resolve_request_config(base, RequestOverrides(max_per_row=1))
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("capped", capped, demand_of(_title(1), _title(2)))), dry_run=False
        )
        assert len(report.sent) == 1
        assert "this row's own limit (1)" in report.queued[0].detail

    def test_a_row_merely_inheriting_the_run_cap_still_blames_the_run(self, radarr):
        """The mirror: a row that never set a limit must not be told its own limit bound."""
        base = _cfg(max_per_run=1)
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("plain", base, demand_of(_title(1), _title(2)))), dry_run=False
        )
        assert "over your per-run limit of 1" in report.queued[0].detail

    def test_three_rows_holding_it_back_still_get_the_real_failure(self, monkeypatch):
        """`_dedupe_queued` keeps the FIRST copy and does not merge `detail`, so with three rows the Arr's
        failure must land on that one. Two rows cannot show this."""
        fake = FakeArr(raise_on=1)
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        base = _cfg(max_per_run=5)
        manual = replace(base, auto_send=False)
        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(
                ("kids", manual, demand_of(_title(1))),
                ("teen", manual, demand_of(_title(1))),
                ("main", base, demand_of(_title(1))),
            ),
            dry_run=False,
        )

        assert len(report.queued) == 1
        assert "boom" in report.queued[0].detail, "the surviving copy must carry the Arr's reason"
        assert report.queued[0].row_slug == "main"

    def test_a_row_capped_at_zero_names_its_own_limit(self, radarr):
        base = _cfg(max_per_run=5)
        never = resolve_request_config(base, RequestOverrides(max_per_row=0))
        report = requests_mod.request_missing(
            base, FakeTmdb(), _rows(("never", never, demand_of(_title(1)))), dry_run=False
        )
        assert report.sent == []
        assert "this row's own limit (0)" in report.queued[0].detail

    def test_claims_are_reported_separately_from_sends(self, radarr, monkeypatch):
        """A claim can still fail at the send — an Arr that refuses it. The caps decide CLAIMS, so a
        breakdown that only reports sends cannot answer "did my row limit bind". Measured live: sent
        read picked:3/because:0 while the caps had allocated picked:4/because:1.

        The vehicle was a show with no TheTVDB id until those stopped being claimed at all (they are
        held back before allocation now); the contract is the same with an Arr that refuses the add."""
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: FakeArr(raise_on=70))
        base = _cfg(max_per_run=4)
        movie = _title(70)

        report = requests_mod.request_missing(
            base,
            FakeTmdb(),
            _rows(("tv", base, demand_of(movie))),
            dry_run=False,
        )

        assert report.claimed_by_row == {"tv": 1}, "the cap allocated it"
        assert report.sent_by_row == {}, "...and the Arr could not take it"
