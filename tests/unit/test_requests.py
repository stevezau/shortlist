"""Request pass: which missing titles get asked for, and how the demand is gated and routed."""

from __future__ import annotations

import math
from dataclasses import replace
from datetime import date
from typing import ClassVar

import pytest

from shortlist.engine import requests as requests_mod
from shortlist.engine.clients.arr import ArrError
from shortlist.engine.clients.seerr import SeerrError
from shortlist.engine.models import (
    MediaType,
    MissingTitle,
    RequestConfig,
    SeerrTarget,
    TitleKey,
)
from tests.unit.requests_support import (
    RADARR,
    SONARR,
    FakeArr,
    FakeMdbList,
    FakeTmdb,
    _cand,
    _cfg,
    _request_missing,
    demand_of,
)


class TestCollectMissing:
    def test_keeps_only_titles_absent_from_the_delivery_libraries(self):
        library = {MediaType.MOVIE: {1: 111}, MediaType.SHOW: {}}
        pool = [
            _cand(1, MediaType.MOVIE),  # present -> dropped
            _cand(2, MediaType.MOVIE),  # missing -> kept
            _cand(3, MediaType.SHOW),  # missing -> kept
        ]
        missing = requests_mod.collect_missing(pool, library)
        assert sorted((c.tmdb_id, c.media_type) for c in missing) == [(2, MediaType.MOVIE), (3, MediaType.SHOW)]

    def test_same_id_different_namespace_is_distinct(self):
        # Movie 550 present must not mask show 550 (ids are unique only within a namespace).
        library = {MediaType.MOVIE: {550: 1}, MediaType.SHOW: {}}
        pool = [_cand(550, MediaType.MOVIE), _cand(550, MediaType.SHOW)]
        missing = requests_mod.collect_missing(pool, library)
        assert [(c.tmdb_id, c.media_type) for c in missing] == [(550, MediaType.SHOW)]


class TestAccumulate:
    def test_counts_distinct_wanters(self):
        demand: requests_mod.DemandMap = {}
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE)])
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE)])  # a second user wants it
        requests_mod.accumulate(demand, [_cand(3, MediaType.SHOW)])
        assert demand[(2, MediaType.MOVIE)].demand == 2
        assert demand[(3, MediaType.SHOW)].demand == 1

    def test_keeps_the_poster_from_whichever_copy_actually_has_one(self):
        # The same title can reach two people from different sources: TMDB's list carries poster_path,
        # Trakt's "related" does not. Folding must not let the poster-less copy blank out the artwork.
        demand: requests_mod.DemandMap = {}
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE, poster="")])  # Trakt first
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE, poster="/art.jpg")])  # then TMDB
        assert demand[(2, MediaType.MOVIE)].poster_path == "/art.jpg"

        # ...and in the other order, the first one's artwork survives the second, poster-less fold.
        reverse: requests_mod.DemandMap = {}
        requests_mod.accumulate(reverse, [_cand(3, MediaType.MOVIE, poster="/art.jpg")])
        requests_mod.accumulate(reverse, [_cand(3, MediaType.MOVIE, poster="")])
        assert reverse[(3, MediaType.MOVIE)].poster_path == "/art.jpg"

    def test_keeps_the_synopsis_from_whichever_copy_actually_has_one(self):
        # Same fold rule as the poster, and it matters for the same reason: a Trakt-surfaced copy
        # carries no synopsis, and letting it blank out TMDB's costs a detail call in the enrichment
        # loop to buy back text that was already in hand.
        demand: requests_mod.DemandMap = {}
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE, overview="")])
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE, overview="A synopsis.")])
        assert demand[(2, MediaType.MOVIE)].overview == "A synopsis."

        reverse: requests_mod.DemandMap = {}
        requests_mod.accumulate(reverse, [_cand(3, MediaType.MOVIE, overview="A synopsis.")])
        requests_mod.accumulate(reverse, [_cand(3, MediaType.MOVIE, overview="")])
        assert reverse[(3, MediaType.MOVIE)].overview == "A synopsis."

    def test_takes_the_year_from_whichever_copy_has_one(self):
        demand: requests_mod.DemandMap = {}
        requests_mod.accumulate(demand, [replace(_cand(4, MediaType.MOVIE), year=None)])
        requests_mod.accumulate(demand, [replace(_cand(4, MediaType.MOVIE), year=2021)])
        assert demand[(4, MediaType.MOVIE)].year == 2021

    def test_tags_union_across_users_and_dedupe_blanks(self):
        demand: requests_mod.DemandMap = {}
        # Sarah wants it (her tag + a row tag); Mike wants the same title (his tag). The title ends
        # up carrying every contributing tag, and empty strings are dropped, not stored.
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE)], tags={"sarah", "kids", ""})
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE)], tags={"mike"})
        requests_mod.accumulate(demand, [_cand(3, MediaType.SHOW)], tags=set())
        assert demand[(2, MediaType.MOVIE)].tags == {"sarah", "kids", "mike"}
        assert demand[(3, MediaType.SHOW)].tags == set()  # no tags configured -> stays empty

    def test_wanters_collect_the_usernames_behind_the_demand(self):
        demand: requests_mod.DemandMap = {}
        # Two people want the same title; the inbox needs to show WHO, not just a count of 2.
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE)], wanter="Sarah")
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE)], wanter="Mike")
        requests_mod.accumulate(demand, [_cand(3, MediaType.SHOW)], wanter="Sarah")
        assert demand[(2, MediaType.MOVIE)].wanters == {"Sarah", "Mike"}
        assert demand[(2, MediaType.MOVIE)].demand == len(demand[(2, MediaType.MOVIE)].wanters)
        assert demand[(3, MediaType.SHOW)].wanters == {"Sarah"}

    def test_why_collects_per_row_provenance_and_dedupes(self):
        from shortlist.engine.models import RequestWhy

        demand: requests_mod.DemandMap = {}
        sarah_comedy = RequestWhy(user="Sarah", row="Comedy Classics", seed="Fawlty Towers", source="tmdb_similar")
        mike_scifi = RequestWhy(user="Mike", row="Sci-Fi Night", seed="Dune", source="trakt")
        # Sarah wants it from one row; Mike from another; Sarah's SAME (row, seed) re-surfaces next run.
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE)], wanter="Sarah", why=[sarah_comedy])
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE)], wanter="Mike", why=[mike_scifi])
        requests_mod.accumulate(demand, [_cand(2, MediaType.MOVIE)], wanter="Sarah", why=[sarah_comedy])
        why = demand[(2, MediaType.MOVIE)].why
        assert why == [sarah_comedy, mike_scifi]  # both rows kept, the duplicate merged away
        # The provenance is the fuller answer behind the wanters set — same people, more detail.
        assert {w.user for w in why} == demand[(2, MediaType.MOVIE)].wanters


class TestRequestMissing:
    def test_a_title_already_sent_never_consumes_a_slot_again(self, monkeypatch):
        """A title asked for last night is still downloading — so it is still 'missing', still the
        most-wanted, and used to re-win a request slot EVERY night. With max_per_run=2, the same two
        titles starved the queue forever and nothing new was ever requested."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "still downloading", MediaType.MOVIE, 2020, rating=9.5, vote_count=900, demand=5),
            MissingTitle(2, "also downloading", MediaType.MOVIE, 2020, rating=9.4, vote_count=900, demand=4),
            MissingTitle(3, "new title", MediaType.MOVIE, 2020, rating=8.5, vote_count=900, demand=3),
        )
        cfg = _cfg(radarr=RADARR, max_per_run=2, auto_min_demand=1, auto_min_rating=8.0)

        report = _request_missing(
            cfg,
            FakeTmdb(),
            demand,
            dry_run=False,
            already_handled={(1, "movie"), (2, "movie")},
        )

        assert [c[0] for c in fake.movie_calls] == [3]  # the slot went to the NEW title
        assert report.considered == 1

    def test_a_missing_title_keeps_one_key_from_the_pool_to_the_claim(self, monkeypatch):
        """Demand, the handled set, `wanted_count` and the claim all join on one key. A side that spells the pair
        the other way round matches nothing and fails silently: titles requested twice, or credited to nobody.
        """
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand: requests_mod.DemandMap = {}
        requests_mod.accumulate(demand, [_cand(1, MediaType.MOVIE), _cand(2, MediaType.MOVIE)], wanter="Sarah")
        cfg = _cfg(radarr=RADARR, auto_min_demand=1)

        # Spelled as the server reads it from its ledger, with plain values: the id, then the media string.
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False, already_handled={(1, "movie")})

        assert report.wanted == 1
        assert [c[0] for c in fake.movie_calls] == [2]
        assert report.claimed_by_row == {demand[(2, MediaType.MOVIE)].row_slug: 1}
        assert demand[(2, MediaType.MOVIE)].row_slug

    def test_a_rejected_title_is_never_auto_sent(self, monkeypatch):
        """The owner said no in the inbox. The engine's auto-send never consulted that ledger, so a
        rejected title came back the moment its demand and rating cleared the bar."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(9, "rejected", MediaType.MOVIE, 2020, rating=9.9, vote_count=5000, demand=10),
        )
        cfg = _cfg(radarr=RADARR, auto_min_demand=1, auto_min_rating=8.0)

        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False, already_handled={(9, "movie")})

        assert fake.movie_calls == []
        assert report.queued == []  # nor does it clutter the inbox again

    def test_a_handled_movie_does_not_silence_the_show_that_shares_its_id(self, monkeypatch):
        # TMDB ids are unique only within a namespace: movie 550 and show 550 are different titles.
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(550, "the movie", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=3),
            MissingTitle(550, "the show", MediaType.SHOW, 2020, rating=9.0, vote_count=900, demand=3),
        )
        cfg = _cfg(radarr=RADARR, sonarr=SONARR, auto_min_demand=1, auto_min_rating=8.0)

        # The show needs a TVDB id to be requestable at all.
        _request_missing(cfg, FakeTmdb({550: 1550}), demand, dry_run=False, already_handled={(550, "movie")})

        assert fake.movie_calls == []  # the MOVIE was handled
        assert len(fake.series_calls) == 1  # ...but the show that shares its id was still requested

    def test_thresholds_exclude_low_rating_or_thin_votes(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "good", MediaType.MOVIE, 2020, rating=8.0, vote_count=500),
            MissingTitle(2, "low rated", MediaType.MOVIE, 2020, rating=6.0, vote_count=500),
            MissingTitle(3, "thin votes", MediaType.MOVIE, 2020, rating=9.0, vote_count=12),
        )
        cfg = _cfg(radarr=RADARR)
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        assert report.considered == 1  # only the well-rated, widely-voted title
        assert [c[0] for c in fake.movie_calls] == [1]

    def test_backfills_a_missing_poster_but_leaves_one_it_already_has(self, monkeypatch):
        """A title a non-TMDB source surfaced arrives with no artwork; the inbox still needs some."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "From Trakt", MediaType.MOVIE, 2020, rating=8.0, vote_count=500, poster_path=""),
            MissingTitle(2, "From TMDB", MediaType.MOVIE, 2020, rating=8.0, vote_count=500, poster_path="/already.jpg"),
        )
        tmdb = FakeTmdb()
        report = _request_missing(_cfg(radarr=RADARR), tmdb, demand, dry_run=False)
        by_title = {m.title: m for m in report.sent}
        assert by_title["From Trakt"].poster_path == "/poster-1.jpg"  # looked up
        assert by_title["From TMDB"].poster_path == "/already.jpg"  # left alone
        assert tmdb.poster_calls == [1]  # and the one that had art cost no call at all

    def test_backfills_a_missing_synopsis_but_leaves_one_it_already_has(self, monkeypatch):
        """The inbox's whole point is judging an unfamiliar title, so a poster-less source's title
        needs its synopsis bought too — and a title that arrived with one must not pay for it."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "From Trakt", MediaType.MOVIE, 2020, rating=8.0, vote_count=500, overview=""),
            MissingTitle(2, "From TMDB", MediaType.MOVIE, 2020, rating=8.0, vote_count=500, overview="Already known."),
        )
        tmdb = FakeTmdb()
        report = _request_missing(_cfg(radarr=RADARR), tmdb, demand, dry_run=False)
        by_title = {m.title: m for m in report.sent}
        assert by_title["From Trakt"].overview == "synopsis for 1"  # looked up
        assert by_title["From TMDB"].overview == "Already known."  # left alone
        assert tmdb.overview_calls == [1]  # and the one that had text cost no call at all

    def test_a_failing_synopsis_lookup_never_fails_the_run(self, monkeypatch):
        """TMDB being down must cost a paragraph, not the whole request pass."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(1, "no text", MediaType.MOVIE, 2020, rating=8.0, vote_count=500))
        report = _request_missing(_cfg(radarr=RADARR), FakeTmdb(overview_raises=True), demand, dry_run=False)
        # Still requested, and carrying "" — never None, which the NOT NULL column rejects.
        assert [m.title for m in report.sent] == ["no text"]
        assert report.sent[0].overview == ""

    def test_a_failing_poster_lookup_never_fails_the_run(self, monkeypatch):
        """TMDB being down must cost a picture, not the whole request pass."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(1, "no art", MediaType.MOVIE, 2020, rating=8.0, vote_count=500, poster_path=""))
        report = _request_missing(_cfg(radarr=RADARR), FakeTmdb(poster_raises=True), demand, dry_run=False)
        # The title is still requested, and carries "" — never None, which the NOT NULL column rejects.
        assert [m.title for m in report.sent] == ["no art"]
        assert report.sent[0].poster_path == ""

    def test_does_not_look_up_a_poster_for_a_title_the_arr_already_has(self, monkeypatch):
        """Enrichment runs AFTER the Arr drop, so a discarded title costs no TMDB call."""
        fake = FakeArr(present={10})  # Radarr already tracks tmdb 10
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(10, "already downloading", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, poster_path="")
        )
        tmdb = FakeTmdb()
        report = _request_missing(_cfg(radarr=RADARR), tmdb, demand, dry_run=False)
        assert report.sent == []  # dropped as already-present
        # Asserting the CALL, not the outcome: the engine swallows a failed poster lookup, so a test
        # that only checked the result would pass whether or not the wasted call was made.
        assert tmdb.poster_calls == []

    def test_ranks_by_demand_then_rating_and_caps_at_max_per_run(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "one wanter", MediaType.MOVIE, 2020, rating=9.5, vote_count=999, demand=1),
            MissingTitle(2, "three wanters", MediaType.MOVIE, 2020, rating=7.1, vote_count=200, demand=3),
            MissingTitle(3, "two wanters", MediaType.MOVIE, 2020, rating=7.0, vote_count=200, demand=2),
        )
        cfg = _cfg(radarr=RADARR, max_per_run=2)
        _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        # Highest demand first (3 wanters, then 2), capped at 2 — the lone-wanter high score is dropped.
        assert [c[0] for c in fake.movie_calls] == [2, 3]

    @pytest.mark.parametrize("rating_source", ["tmdb", "imdb"])
    def test_equal_demand_is_broken_by_rating_and_then_by_votes(self, monkeypatch, rating_source):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        scores = {1: (8.0, 500), 2: (8.0, 900), 3: (9.0, 200)}
        # On the MDBList gate the TMDB ratings run the opposite way, so only the service's scores
        # can produce the expected order.
        arriving = scores if rating_source == "tmdb" else {1: (9.5, 900), 2: (9.0, 900), 3: (8.5, 900)}
        demand = demand_of(
            *(
                MissingTitle(i, f"t{i}", MediaType.MOVIE, 2020, rating=rating, vote_count=votes, demand=2)
                for i, (rating, votes) in arriving.items()
            )
        )
        cfg = _cfg(radarr=RADARR, rating_source=rating_source)

        _request_missing(cfg, FakeTmdb(), demand, dry_run=False, mdblist=FakeMdbList(scores))

        assert [c[0] for c in fake.movie_calls] == [3, 2, 1]

    def test_routes_movies_to_radarr_and_shows_to_sonarr_via_tvdb(self, monkeypatch):
        radarr, sonarr = FakeArr(), FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: radarr)
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(
            MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500),
            MissingTitle(20, "show", MediaType.SHOW, 2020, rating=8.0, vote_count=500),
        )
        cfg = _cfg(radarr=RADARR, sonarr=SONARR)
        tmdb = FakeTmdb({20: 55555})  # the show's TVDB id
        _request_missing(cfg, tmdb, demand, dry_run=False)
        assert radarr.movie_calls == [(10, False)]
        assert sonarr.series_calls == [(55555, False)]  # requested by TVDB id, not TMDB id

    def test_a_title_already_in_radarr_is_dropped_not_requested(self, monkeypatch):
        # A title Radarr already tracks (or is downloading) isn't really "missing" — it's dropped, not
        # re-requested and not queued to clutter the inbox.
        fake = FakeArr(present={5})
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(5, "have it", MediaType.MOVIE, 2020, rating=8.0, vote_count=500))
        report = _request_missing(_cfg(radarr=RADARR), FakeTmdb(), demand, dry_run=False)
        assert fake.movie_calls == []
        assert report.queued == [] and report.sent == []

    def test_a_show_already_in_sonarr_is_dropped_matched_on_tvdb(self, monkeypatch):
        # Sonarr keys on TVDB, candidates on TMDB — the drop must cross the namespace (the ID gap).
        sonarr = FakeArr(present={55555})
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(MissingTitle(20, "have show", MediaType.SHOW, 2020, rating=8.0, vote_count=500))
        report = _request_missing(_cfg(sonarr=SONARR), FakeTmdb({20: 55555}), demand, dry_run=False)
        assert sonarr.series_calls == [] and report.queued == []

    def test_an_excluded_title_is_queued_with_a_reason_never_auto_sent(self, monkeypatch):
        fake = FakeArr(excluded={5})
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(5, "excluded film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500))
        report = _request_missing(_cfg(radarr=RADARR), FakeTmdb(), demand, dry_run=False)
        assert fake.movie_calls == []  # the Arr would refuse it, so it's never auto-sent
        assert len(report.queued) == 1
        assert report.queued[0].excluded is True  # surfaced as a flag, not a mislabelled "last attempt"

    def test_an_arr_state_fetch_error_drops_nothing(self, monkeypatch):
        # Fail OPEN: a Radarr hiccup on the presence fetch must not silently drop a wanted title.
        fake = FakeArr(present={5})
        fake.library_tmdb_ids = lambda: (_ for _ in ()).throw(ArrError("radarr down"))
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(5, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500))
        report = _request_missing(_cfg(radarr=RADARR), FakeTmdb(), demand, dry_run=False)
        assert fake.movie_calls == [(5, False)] and report.requested == 1

    def test_an_excluded_show_is_flagged_via_tvdb_never_auto_sent(self, monkeypatch):
        # The one cell that exercises TVDB crossing AND the exclusion flag together.
        sonarr = FakeArr(excluded={55555})
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(MissingTitle(20, "excluded show", MediaType.SHOW, 2020, rating=8.0, vote_count=500))
        report = _request_missing(_cfg(sonarr=SONARR), FakeTmdb({20: 55555}), demand, dry_run=False)
        assert sonarr.series_calls == []
        assert len(report.queued) == 1 and report.queued[0].excluded is True

    def test_arr_present_carries_every_tracked_id_for_the_stale_row_prune(self, monkeypatch):
        # The report must hand the server EVERYTHING the Arrs track — keyed by tmdb for both types
        # (shows via Sonarr v4's own tmdbId) — not just the titles in this run's pool, so
        # persist_request_queue can prune stale pending rows for titles added by other means.
        radarr = FakeArr(present={5, 6})
        sonarr = FakeArr(present={55555}, present_tmdb={20, 21})
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: radarr)
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(
            MissingTitle(5, "tracked film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500),
            MissingTitle(20, "tracked show", MediaType.SHOW, 2020, rating=8.0, vote_count=500),
        )
        report = _request_missing(_cfg(radarr=RADARR, sonarr=SONARR), FakeTmdb({20: 55555}), demand, dry_run=False)
        assert report.arr_present == {(5, "movie"), (6, "movie"), (20, "show"), (21, "show")}
        assert radarr.movie_calls == [] and sonarr.series_calls == []  # both tracked -> neither sent

    def test_a_show_sonarr_tracks_by_tmdb_is_dropped_even_when_tvdb_disagrees(self, monkeypatch):
        # Issue #104. Presence had two keyings that could disagree: the pool drop matched Sonarr's
        # tvdbIds, `arr_present` its tmdbIds. A show whose TVDB id TMDB maps differently (or not at
        # all) therefore survived the drop and was queued, while the server's prune read the SAME
        # title as already tracked — and persisting a run that both prunes and re-queues one key
        # died with an IntegrityError. Either keying counts as tracked, so the two agree by
        # construction.
        sonarr = FakeArr(present={99999}, present_tmdb={20})
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(MissingTitle(20, "tracked show", MediaType.SHOW, 2020, rating=8.0, vote_count=500))
        report = _request_missing(_cfg(sonarr=SONARR), FakeTmdb({20: 55555}), demand, dry_run=False)
        assert sonarr.series_calls == []  # Sonarr already has it — never sent
        assert report.queued == []  # and never offered for approval either
        assert (20, "show") in report.arr_present

    def test_show_without_tvdb_is_skipped_not_requested(self, monkeypatch):
        """Approving one from the inbox still reaches the send, and the send is where it is skipped.

        Driven through the approval path since the run stopped claiming these (see the test below):
        that is now the only way such a show reaches `_request_one`.
        """
        sonarr = FakeArr()
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        title = MissingTitle(20, "show", MediaType.SHOW, 2020, rating=8.0, vote_count=500)
        report = requests_mod.request_titles_by_row(
            {"r": _cfg(sonarr=SONARR)}, FakeTmdb({20: None}), [("r", title)], dry_run=False
        )
        assert sonarr.series_calls == []
        assert report.outcomes[0].status == "skipped_no_tvdb"
        # The reason is what the operator READS on the Requests page, so it has to end their search
        # rather than restate the fault. "no TheTVDB id for this show" was true and useless: nothing
        # in it says whether Shortlist is broken, Sonarr is misconfigured, or this is simply how it
        # is — and there is exactly one remedy, which is to add the show in Sonarr by hand.
        detail = report.outcomes[0].detail
        assert "TMDB has no TheTVDB id" in detail
        assert "Add it in Sonarr yourself" in detail, f"the reason must say what to do, got: {detail!r}"

    def test_a_show_without_a_tvdb_id_never_takes_an_auto_send_slot(self, monkeypatch):
        """It used to win a slot, be skipped at the send, and land in neither `sent` nor `queued` — so
        the next night it was the same qualifying title and won the slot again. In production one show
        took a slot 15 nights running; over one week 25 of 40 slots went to shows Sonarr can never add.
        """
        radarr, sonarr = FakeArr(), FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: radarr)
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(
            MissingTitle(20, "no tvdb show", MediaType.SHOW, 2020, rating=9.0, vote_count=900, demand=9),
            MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500, demand=2),
        )
        cfg = _cfg(radarr=RADARR, sonarr=SONARR, max_per_run=1)

        report = _request_missing(cfg, FakeTmdb({20: None}), demand, dry_run=False)

        assert [o.tmdb_id for o in report.outcomes] == [10]  # the one slot went to a title that can land
        assert radarr.movie_calls == [(10, False)]
        assert sonarr.series_calls == []
        # Held in the inbox with its reason, rather than vanishing: the owner can still add it by hand.
        [held] = report.queued
        assert held.tmdb_id == 20
        assert held.detail.startswith("no TheTVDB id"), held.detail
        assert "Add this show in Sonarr yourself" in held.detail

    def test_a_movie_with_no_radarr_set_up_never_takes_an_auto_send_slot(self, monkeypatch):
        """The same loop as the no-TheTVDB show, one step earlier: a movie on a server with no usable
        Radarr was claimed, skipped as "Radarr not fully configured", recorded nowhere, and claimed
        again the next night — taking the slot from a show Sonarr could have added."""
        sonarr = FakeArr()
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(
            MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=9),
            MissingTitle(20, "show", MediaType.SHOW, 2020, rating=8.0, vote_count=500, demand=2),
        )
        cfg = _cfg(sonarr=SONARR, max_per_run=1)

        report = _request_missing(cfg, FakeTmdb({20: 7777}), demand, dry_run=False)

        assert [o.tmdb_id for o in report.outcomes] == [20]
        assert sonarr.series_calls == [(7777, False)]
        [held] = report.queued
        assert held.tmdb_id == 10
        assert held.detail.startswith("Radarr isn't fully set up"), held.detail

    def test_a_show_with_no_sonarr_set_up_is_held_for_that_not_for_its_tvdb_id(self, monkeypatch):
        """The mirror cell. With no Sonarr, "Add this show in Sonarr yourself" would be wrong advice."""
        radarr = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: radarr)
        demand = demand_of(
            MissingTitle(20, "show", MediaType.SHOW, 2020, rating=9.0, vote_count=900, demand=9),
            MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500, demand=2),
        )
        cfg = _cfg(radarr=RADARR, max_per_run=1)

        report = _request_missing(cfg, FakeTmdb({20: None}), demand, dry_run=False)

        assert radarr.movie_calls == [(10, False)]
        [held] = report.queued
        assert held.tmdb_id == 20
        assert held.detail.startswith("Sonarr isn't fully set up"), held.detail

    def test_a_failed_tvdb_lookup_is_told_apart_from_a_missing_one(self, monkeypatch):
        """Same missing id, opposite advice — so the two must not share wording.

        A lookup that RAISED (TMDB down, a timeout) may succeed next run and is worth waiting on. A
        lookup that succeeded and came back empty is a settled fact about TMDB's data that will never
        change on its own. Telling someone to go and edit Sonarr by hand because TMDB was briefly
        down would send them off to fix something that is not broken.
        """

        class Exploding:
            def tvdb_id(self, *a, **k):
                raise RuntimeError("boom")

        sonarr = FakeArr()
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(MissingTitle(20, "show", MediaType.SHOW, 2020, rating=8.0, vote_count=500))
        report = _request_missing(_cfg(sonarr=SONARR), Exploding(), demand, dry_run=False)

        assert report.outcomes[0].status == "skipped_not_sent"
        assert "may work next run" in report.outcomes[0].detail
        assert "add it in sonarr" not in report.outcomes[0].detail.lower()

    def test_missing_target_for_media_type_is_skipped(self, monkeypatch):
        # Movies wanted but only Sonarr configured -> skipped_no_target, never an error. Driven through
        # an approval: the run holds these back before the send (test above), so only a hand-approved
        # title reaches this branch now.
        title = MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500)
        report = requests_mod.request_titles_by_row(
            {"r": _cfg(sonarr=SONARR)}, FakeTmdb(), [("r", title)], dry_run=False
        )
        assert report.outcomes[0].status == "skipped_no_target"
        assert report.requested == 0

    def test_dry_run_flows_through_to_the_client(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500))
        cfg = _cfg(radarr=RADARR)
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=True)
        assert fake.movie_calls == [(10, True)]
        assert report.outcomes[0].status == "would_request"

    def test_each_titles_tags_reach_the_client(self, monkeypatch):
        radarr, sonarr = FakeArr(), FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: radarr)
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(
            MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500, tags={"sarah", "kids"}),
            MissingTitle(20, "show", MediaType.SHOW, 2020, rating=8.0, vote_count=500, tags={"mike"}),
        )
        cfg = _cfg(radarr=RADARR, sonarr=SONARR)
        _request_missing(cfg, FakeTmdb({20: 55555}), demand, dry_run=False)
        assert radarr.tag_calls == [{"sarah", "kids"}]  # the movie's per-user/per-row tags
        assert sonarr.tag_calls == [{"mike"}]

    def test_min_demand_excludes_titles_too_few_people_want(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "one wanter", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=1),
            MissingTitle(2, "two wanters", MediaType.MOVIE, 2020, rating=8.0, vote_count=900, demand=2),
        )
        cfg = _cfg(radarr=RADARR, min_demand=2)
        _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        assert [c[0] for c in fake.movie_calls] == [2]  # the lone-wanter title is filtered out

    def test_records_the_lowest_demand_floor_any_row_gated_on(self, monkeypatch):
        """`demand_floor` is what lets the server tell "your floors are too tight" from "this run
        covered fewer people than its own floor, so the pool could never fill" — the second of which
        raised the "Nothing is being requested" alert six times on a real server while the
        nightly run was requesting normally. The LOWEST floor, because a title passing through any
        one row is enough to make the floor reachable."""
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: FakeArr())
        strict = _cfg(radarr=RADARR, min_demand=5)
        lenient = _cfg(radarr=RADARR, min_demand=2)
        title = MissingTitle(1, "one wanter", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=1)

        report = requests_mod.request_missing(
            strict,
            FakeTmdb(),
            [
                requests_mod.RowRequest("strict_row", strict, demand_of(title)),
                requests_mod.RowRequest("lenient_row", lenient, demand_of(title)),
            ],
            dry_run=False,
        )

        assert report.pool_size == 0
        assert report.demand_floor == 2

    def test_min_year_excludes_older_titles(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "old", MediaType.MOVIE, 1998, rating=9.0, vote_count=900),
            MissingTitle(2, "new", MediaType.MOVIE, 2021, rating=8.0, vote_count=900),
            MissingTitle(3, "no year", MediaType.MOVIE, None, rating=8.5, vote_count=900),
        )
        cfg = _cfg(radarr=RADARR, min_year=2000)
        _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        assert [c[0] for c in fake.movie_calls] == [2]  # 1998 and unknown-year both excluded

    def test_max_year_excludes_newer_titles(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "classic", MediaType.MOVIE, 1975, rating=9.0, vote_count=900),
            MissingTitle(2, "recent", MediaType.MOVIE, 2021, rating=8.0, vote_count=900),
            MissingTitle(3, "no year", MediaType.MOVIE, None, rating=8.5, vote_count=900),
        )
        cfg = _cfg(radarr=RADARR, max_year=1990)
        _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        assert [c[0] for c in fake.movie_calls] == [1]  # 2021 and unknown-year both excluded

    def test_year_window_keeps_only_titles_inside_both_bounds(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "too old", MediaType.MOVIE, 1995, rating=9.0, vote_count=900),
            MissingTitle(2, "in window", MediaType.MOVIE, 2010, rating=8.0, vote_count=900),
            MissingTitle(3, "too new", MediaType.MOVIE, 2024, rating=8.5, vote_count=900),
        )
        cfg = _cfg(radarr=RADARR, min_year=2000, max_year=2020)
        _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        assert [c[0] for c in fake.movie_calls] == [2]  # only the 2010 title is inside [2000, 2020]

    def test_impossible_year_window_requests_nothing_and_does_not_raise(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "a", MediaType.MOVIE, 2005, rating=9.0, vote_count=900),
            MissingTitle(2, "b", MediaType.MOVIE, 2015, rating=8.0, vote_count=900),
        )
        cfg = _cfg(radarr=RADARR, min_year=2020, max_year=2010)  # max < min -> matches nothing
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        assert fake.movie_calls == []  # fails safe: no request, no crash
        assert report.considered == 0

    def test_source_gates_on_mdblist_rating_not_tmdb(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        # Both clear TMDB, but only title 2 clears the IMDb floor once MDBList is consulted.
        mdblist = FakeMdbList({1: (6.2, 5000), 2: (8.3, 400000)})
        demand = demand_of(
            MissingTitle(1, "tmdb-hyped", MediaType.MOVIE, 2020, rating=9.0, vote_count=900),
            MissingTitle(2, "imdb-loved", MediaType.MOVIE, 2020, rating=7.5, vote_count=900),
        )
        cfg = _cfg(radarr=RADARR, rating_source="imdb")
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False, mdblist=mdblist)
        assert [c[0] for c in fake.movie_calls] == [2]
        assert report.considered == 1

    def test_mdblist_lookup_failure_drops_only_that_title(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        mdblist = FakeMdbList({2: (8.5, 900)}, error_on=1)
        demand = demand_of(
            MissingTitle(1, "mdblist boom", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=5),
            MissingTitle(2, "fine", MediaType.MOVIE, 2020, rating=8.0, vote_count=900, demand=1),
        )
        cfg = _cfg(radarr=RADARR, rating_source="imdb")
        _request_missing(cfg, FakeTmdb(), demand, dry_run=False, mdblist=mdblist)
        assert [c[0] for c in fake.movie_calls] == [2]  # the raising lookup is skipped, the rest survive

    def test_non_tmdb_source_without_a_client_falls_back_to_tmdb(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(1, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=900))
        # rating_source imdb but no MDBList client -> gate on TMDB (never silently request nothing).
        cfg = _cfg(radarr=RADARR, rating_source="imdb")
        _request_missing(cfg, FakeTmdb(), demand, dry_run=False, mdblist=None)
        assert [c[0] for c in fake.movie_calls] == [1]

    def test_critic_source_skips_the_vote_floor_but_still_enforces_rating(self, monkeypatch):
        # Rotten Tomatoes/Metacritic are critic scores, so the audience min_votes floor is skipped —
        # but a low score is still rejected. (votes=0 here would fail the floor for imdb.)
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        mdblist = FakeMdbList({1: (9.0, 0), 2: (5.5, 0)})  # already-normalised 0..10; no votes
        demand = demand_of(
            MissingTitle(1, "acclaimed", MediaType.MOVIE, 2020, rating=6.0, vote_count=10),
            MissingTitle(2, "panned", MediaType.MOVIE, 2020, rating=9.9, vote_count=10),
        )
        cfg = _cfg(radarr=RADARR, rating_source="tomatoes", min_votes=100)
        _request_missing(cfg, FakeTmdb(), demand, dry_run=False, mdblist=mdblist)
        assert [c[0] for c in fake.movie_calls] == [1]  # 9.0 clears despite 0 votes; 5.5 rejected

    def test_mdblist_quota_exhaustion_falls_back_to_tmdb_and_flags(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        # First lookup fine, then the quota is spent — the whole pool is re-gated on TMDB and flagged.
        mdblist = FakeMdbList({1: (8.0, 900)}, rate_limit_after=1)
        demand = demand_of(
            MissingTitle(1, "a", MediaType.MOVIE, 2020, rating=8.0, vote_count=900, demand=2),
            MissingTitle(2, "b", MediaType.MOVIE, 2020, rating=8.0, vote_count=900, demand=1),
        )
        cfg = _cfg(radarr=RADARR, rating_source="imdb")
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False, mdblist=mdblist)
        assert report.ratings_rate_limited is True
        assert sorted(c[0] for c in fake.movie_calls) == [1, 2]  # both requested via the TMDB fallback

    def test_an_mdblist_outage_sends_nothing_judged_on_tmdb_and_flags_it(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        # Title 1 was rated on an earlier run and is cached; title 2 would need asking.
        mdblist = FakeMdbList({1: (8.0, 900)}, down=True, cached={1})
        demand = demand_of(
            MissingTitle(1, "cached", MediaType.MOVIE, 2020, rating=8.0, vote_count=900, demand=2),
            MissingTitle(2, "unrated", MediaType.MOVIE, 2020, rating=9.9, vote_count=900, demand=1),
        )
        cfg = _cfg(radarr=RADARR, rating_source="imdb")

        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False, mdblist=mdblist)

        assert report.ratings_unavailable is True
        assert report.ratings_rate_limited is False
        assert [c[0] for c in fake.movie_calls] == [1]

    def test_max_per_run_zero_requests_nothing(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=9.0, vote_count=900))
        cfg = _cfg(radarr=RADARR, max_per_run=0)
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        assert fake.movie_calls == []  # the cap of 0 selects nothing, even though a title qualified
        assert report.requested == 0
        assert report.considered == 1  # it still counts as considered — it was gated by the cap, not thresholds

    def test_a_tvdb_lookup_error_becomes_that_titles_outcome_not_a_pass_wide_failure(self, monkeypatch):
        # A TMDB hiccup while resolving one show's TVDB id must not escape and discard the whole
        # report — the movie before it and the recorded show outcome must both survive.
        radarr, sonarr = FakeArr(), FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: radarr)
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        demand = demand_of(
            MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500),
            MissingTitle(20, "cursed show", MediaType.SHOW, 2020, rating=8.0, vote_count=500),
        )
        cfg = _cfg(radarr=RADARR, sonarr=SONARR)
        report = _request_missing(cfg, FakeTmdb(raise_on=20), demand, dry_run=False)
        statuses = {o.tmdb_id: o.status for o in report.outcomes}
        assert statuses == {10: "requested", 20: "skipped_not_sent"}  # both recorded; the movie still went through
        assert sonarr.series_calls == []  # the failed lookup never reached Sonarr

    def test_one_titles_failure_does_not_stop_the_rest(self, monkeypatch):
        fake = FakeArr(raise_on=10)  # the first title's add raises
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(10, "boom", MediaType.MOVIE, 2020, rating=9.9, vote_count=999, demand=5),
            MissingTitle(11, "fine", MediaType.MOVIE, 2020, rating=8.0, vote_count=500, demand=1),
        )
        cfg = _cfg(radarr=RADARR)
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        statuses = {o.tmdb_id: o.status for o in report.outcomes}
        assert statuses == {10: "error", 11: "requested"}  # the second still went through

    def test_a_failed_auto_send_is_queued_with_its_reason_not_dropped(self, monkeypatch):
        # A failed auto-send used to vanish (neither sent nor queued) and retry blindly every night.
        # It must land in the inbox WITH the reason, so the owner sees it and can retry by hand.
        fake = FakeArr(raise_on=10)
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(10, "boom", MediaType.MOVIE, 2020, rating=9.9, vote_count=999, demand=5))
        cfg = _cfg(radarr=RADARR)
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        assert report.requested == 0  # it didn't land
        assert [m.tmdb_id for m in report.queued] == [10]  # queued for the inbox, not lost
        outcome_detail = next(o.detail for o in report.outcomes if o.tmdb_id == 10)
        assert report.queued[0].detail == outcome_detail  # carries WHY, shown as "Last attempt: …"

    def test_a_title_the_app_could_not_find_waits_in_the_inbox_with_that_reason(self, monkeypatch):
        fake = FakeArr(not_found={10})
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(10, "lost", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=5))

        report = _request_missing(_cfg(radarr=RADARR), FakeTmdb(), demand, dry_run=False)

        assert [o.status for o in report.outcomes] == ["skipped_not_found"]
        assert [(m.tmdb_id, m.detail) for m in report.queued] == [(10, report.outcomes[0].detail)]

    def test_a_skipped_present_auto_title_is_not_queued(self, monkeypatch):
        # "already in Radarr" is being handled — it must NOT clutter the inbox as a pending row that
        # reappears every night. Only genuine "error" outcomes are queued, never the skips.
        fake = FakeArr(skip_present={10})
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(10, "have it", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=5))
        report = _request_missing(_cfg(radarr=RADARR), FakeTmdb(), demand, dry_run=False)
        assert [o.status for o in report.outcomes] == ["skipped_present"]
        assert report.queued == [] and report.sent == []  # handled elsewhere — kept out of the inbox


class TestHybridSplit:
    """The auto-send-vs-queue split: strong titles go now, borderline ones wait for the owner."""

    def _hybrid(self, **kw) -> RequestConfig:
        base = dict(
            enabled=True,
            radarr=RADARR,
            min_rating=7.0,
            min_votes=100,
            min_demand=1,
            auto_send=True,
            auto_min_demand=3,
            auto_min_rating=8.0,
            max_per_run=10,
        )
        base.update(kw)
        return RequestConfig(**base)

    def test_strong_titles_auto_send_borderline_ones_queue(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(1, "strong", MediaType.MOVIE, 2020, rating=8.5, vote_count=900, demand=4),  # clears auto
            MissingTitle(2, "few wanters", MediaType.MOVIE, 2020, rating=8.5, vote_count=900, demand=1),  # base only
            MissingTitle(3, "lower rated", MediaType.MOVIE, 2020, rating=7.2, vote_count=900, demand=5),  # base only
        )
        report = _request_missing(self._hybrid(), FakeTmdb(), demand, dry_run=False)
        assert [c[0] for c in fake.movie_calls] == [1]  # only the title clearing BOTH auto bars is sent
        assert sorted(m.tmdb_id for m in report.queued) == [2, 3]  # the borderline ones wait for approval
        assert report.considered == 3

    def _blocked_log(self, cfg, demand) -> str:
        """The request pass's INFO lines. Loguru doesn't feed stdlib logging, so `caplog` sees
        nothing here — the suite's convention is a sink on the module's own logger."""
        lines: list[str] = []
        sink = requests_mod.logger.add(lines.append, level="INFO", format="{message}")
        try:
            _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        finally:
            requests_mod.logger.remove(sink)
        return "\n".join(lines)

    def test_the_log_names_which_bar_blocked_each_queued_title(self, monkeypatch):
        """ "0 auto-sent" alone is unanswerable — the run must say WHICH bar stopped each title.

        Every bar here is owner-tunable, so a run can queue everything simply because the settings
        at the time were stricter than the ones you read afterwards. Reconstructing that took a full
        forensic pass (settings timestamps vs run times vs persisted ratings, 2026-08-01); the run
        already holds all four facts, so it logs them.
        """
        fake = FakeArr(excluded={4})
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            MissingTitle(2, "few wanters", MediaType.MOVIE, 2020, rating=8.5, vote_count=900, demand=1),
            MissingTitle(3, "lower rated", MediaType.MOVIE, 2020, rating=7.2, vote_count=900, demand=5),
            MissingTitle(4, "excluded", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=5),
        )
        text = self._blocked_log(self._hybrid(), demand)

        assert fake.movie_calls == []
        assert "wanted by fewer than 3 people" in text, "the demand-blocked title must name its bar"
        assert "rated below 8.0, your minimum" in text, "the rating-blocked title must name its bar"
        assert "exclusion list" in text, "the excluded title must name its reason"

    def test_the_log_names_auto_send_being_off_as_the_reason(self, monkeypatch):
        """The commonest cause of a silent inbox, and the one the old line hid completely."""
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: FakeArr())
        demand = demand_of(MissingTitle(1, "strong", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=9))
        assert "auto-send is off" in self._blocked_log(self._hybrid(auto_send=False), demand)

    def test_the_log_names_the_cap_when_it_is_what_blocked_the_overflow(self, monkeypatch):
        """An overflow title is queued for a completely different reason than a weak one — raising
        `max_per_run` fixes it, and nothing else does. The line has to tell them apart."""
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: FakeArr())
        demand = demand_of(
            *[MissingTitle(i, f"t{i}", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=5) for i in range(4)]
        )
        assert "over your per-run limit of 2" in self._blocked_log(self._hybrid(max_per_run=2), demand)

    def test_auto_send_off_queues_every_qualifying_title(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(1, "strong", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=9))
        report = _request_missing(self._hybrid(auto_send=False), FakeTmdb(), demand, dry_run=False)
        assert fake.movie_calls == []  # fully manual: even a clear winner waits
        assert [m.tmdb_id for m in report.queued] == [1]

    def test_auto_worthy_overflow_beyond_cap_is_queued_not_lost(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            *[MissingTitle(i, f"t{i}", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=5) for i in range(4)]
        )
        report = _request_missing(self._hybrid(max_per_run=2), FakeTmdb(), demand, dry_run=False)
        assert len(fake.movie_calls) == 2  # only max_per_run auto-sent
        assert len(report.queued) == 2  # the two that overflowed the cap wait for approval, not dropped

    def test_below_base_floor_is_neither_sent_nor_queued(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(MissingTitle(1, "too low", MediaType.MOVIE, 2020, rating=5.0, vote_count=900, demand=9))
        report = _request_missing(self._hybrid(), FakeTmdb(), demand, dry_run=False)
        assert fake.movie_calls == []
        assert report.queued == []  # below the base rating floor -> not even worth queuing
        assert report.considered == 0

    def test_imdb_rating_is_carried_onto_queued_titles(self, monkeypatch):
        # rating_source=imdb: a queued title must show the IMDb score it was gated on, not its TMDB one.
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: FakeArr())
        mdblist = FakeMdbList({1: (8.8, 250000)})
        demand = demand_of(
            # 1 wanter -> below the auto bar -> queued (with its IMDb score, checked below)
            MissingTitle(1, "imdb-loved", MediaType.MOVIE, 2020, rating=7.1, vote_count=120, demand=1),
        )
        cfg = self._hybrid(rating_source="imdb")
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False, mdblist=mdblist)
        assert len(report.queued) == 1
        assert report.queued[0].rating == 8.8  # IMDb, not the 7.1 TMDB value it arrived with
        assert report.queued[0].vote_count == 250000


class TestRequestTitles:
    """Explicit send of owner-approved titles from the inbox — no floors applied."""

    def test_denied_live_claim_prevents_client_creation(self, monkeypatch):
        from contextlib import contextmanager

        def unexpected(*args, **kwargs):
            raise AssertionError("A denied claim must not open an acquisition client")

        @contextmanager
        def guard(slug, title, cfg):
            assert slug == "r"
            assert title.tmdb_id == 10
            assert cfg.radarr == RADARR
            yield None

        monkeypatch.setattr(requests_mod, "RadarrClient", unexpected)
        outcomes = requests_mod._send_claims(
            [("r", MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8, vote_count=1000))],
            {"r": RequestConfig(enabled=True, radarr=RADARR)},
            FakeTmdb(),
            dry_run=False,
            min_write_interval=1,
            acquisition_guard=guard,
        )
        assert [item.status for item in outcomes] == ["skipped_claimed"]

    def test_live_claim_records_actual_outcome_before_exit(self, monkeypatch):
        from contextlib import contextmanager

        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *args, **kwargs: fake)
        recorded = []

        @contextmanager
        def guard(slug, title, cfg):
            assert fake.movie_calls == []
            yield recorded.append
            assert fake.movie_calls == [(10, False)]
            assert recorded[0].status == "requested"

        outcomes = requests_mod._send_claims(
            [("r", MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8, vote_count=1000))],
            {"r": RequestConfig(enabled=True, radarr=RADARR)},
            FakeTmdb(),
            dry_run=False,
            min_write_interval=1,
            acquisition_guard=guard,
        )
        assert recorded == outcomes

    def test_dry_run_never_reserves_live_claim(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *args, **kwargs: fake)

        def unexpected(*args):
            raise AssertionError("A preview must not claim a title")

        outcomes = requests_mod._send_claims(
            [("r", MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8, vote_count=1000))],
            {"r": RequestConfig(enabled=True, radarr=RADARR)},
            FakeTmdb(),
            dry_run=True,
            min_write_interval=1,
            acquisition_guard=unexpected,
        )
        assert fake.movie_calls == [(10, True)]
        assert outcomes[0].status == "would_request"

    def test_checkpointed_batch_reuses_clients_and_server_clock(self, monkeypatch):
        from dataclasses import replace

        constructed = []

        def factory(target, **kwargs):
            fake = FakeArr()
            constructed.append((target, kwargs, fake))
            return fake

        monkeypatch.setattr(requests_mod, "RadarrClient", factory)
        batch = requests_mod.RequestBatch()
        changed_profile = replace(RADARR, quality_profile_id=2)
        changed_key = replace(RADARR, api_key="rotated")
        for index, target in enumerate([RADARR, RADARR, changed_profile, changed_key]):
            cfg = RequestConfig(enabled=True, radarr=target)
            title = MissingTitle(index + 1, "film", MediaType.MOVIE, 2020, rating=8, vote_count=1000)
            requests_mod.request_titles_by_row(
                {"r": cfg}, FakeTmdb(), [("r", title)], dry_run=False, batch=batch, min_write_interval=1.5
            )

        assert len(constructed) == 3
        assert constructed[0][2].movie_calls == [(1, False), (2, False)]
        assert constructed[1][2].movie_calls == [(3, False)]
        assert constructed[2][2].movie_calls == [(4, False)]
        assert all(kwargs["min_write_interval"] == 1.5 for _, kwargs, _ in constructed)
        assert all(kwargs["write_clock"] is constructed[0][1]["write_clock"] for _, kwargs, _ in constructed)

    def test_independent_batches_do_not_reuse_remote_state(self, monkeypatch):
        constructed = []

        def factory(target, **kwargs):
            fake = FakeArr()
            constructed.append((kwargs["write_clock"], fake))
            return fake

        monkeypatch.setattr(requests_mod, "RadarrClient", factory)
        cfg = RequestConfig(enabled=True, radarr=RADARR)
        for index in range(2):
            title = MissingTitle(index + 1, "film", MediaType.MOVIE, 2020, rating=8, vote_count=1000)
            requests_mod.request_titles_by_row({"r": cfg}, FakeTmdb(), [("r", title)], dry_run=False)
        assert len(constructed) == 2
        assert constructed[0][0] is not constructed[1][0]
        assert constructed[0][1] is not constructed[1][1]

    def test_sends_given_titles_ignoring_all_floors(self, monkeypatch):
        radarr, sonarr = FakeArr(), FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: radarr)
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        titles = [
            MissingTitle(10, "obscure film", MediaType.MOVIE, 1990, rating=3.0, vote_count=4, demand=1),
            MissingTitle(20, "niche show", MediaType.SHOW, 1990, rating=3.0, vote_count=4, demand=1),
        ]
        # Floors set impossibly high: request_titles must ignore them because the owner chose by hand.
        cfg = RequestConfig(enabled=True, radarr=RADARR, sonarr=SONARR, min_rating=9.9, min_votes=99999, min_demand=99)
        report = requests_mod.request_titles_by_row(
            {"r": cfg}, FakeTmdb({20: 7777}), [("r", t) for t in titles], dry_run=False
        )
        assert radarr.movie_calls == [(10, False)]
        assert sonarr.series_calls == [(7777, False)]  # routed by TVDB id, same path as the auto pass
        assert report.requested == 2

    def test_each_row_sends_shows_under_its_own_monitor_mode(self, monkeypatch):
        """The per-row control is worth nothing if every row's shows reach Sonarr the same way.

        Both rows share one Sonarr (one client, one rate limiter), so the mode has to travel with the
        title rather than with the client — the mistake this asserts against.
        """
        sonarr = FakeArr()
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        taster = MissingTitle(20, "kids show", MediaType.SHOW, 2020, rating=8.0, vote_count=500)
        everything = MissingTitle(21, "long show", MediaType.SHOW, 2020, rating=8.0, vote_count=500)
        cfg_by_row = {
            "kids": RequestConfig(enabled=True, sonarr=SONARR, sonarr_monitor="firstSeason"),
            "grown": RequestConfig(enabled=True, sonarr=SONARR, sonarr_monitor="all"),
        }

        requests_mod.request_titles_by_row(
            cfg_by_row, FakeTmdb({20: 7777, 21: 8888}), [("kids", taster), ("grown", everything)], dry_run=False
        )

        assert sonarr.series_calls == [(7777, False), (8888, False)]
        assert sonarr.monitor_calls == ["firstSeason", "all"]

    def test_dry_run_flows_through(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        titles = [MissingTitle(10, "film", MediaType.MOVIE, 2020, rating=8.0, vote_count=500)]
        cfg = RequestConfig(enabled=True, radarr=RADARR)
        report = requests_mod.request_titles_by_row({"r": cfg}, FakeTmdb(), [("r", t) for t in titles], dry_run=True)
        assert fake.movie_calls == [(10, True)]
        assert report.outcomes[0].status == "would_request"

    def test_empty_list_sends_nothing(self, monkeypatch):
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: FakeArr())
        report = requests_mod.request_titles_by_row(
            {"r": RequestConfig(enabled=True, radarr=RADARR)}, FakeTmdb(), [], dry_run=False
        )
        assert report.outcomes == []
        assert report.considered == 0


class TestWhyATitleWasNotSent:
    """A queued title records WHY it stayed queued.

    The engine already worked the reason out per title — "wanted by fewer than 2 people, ...",
    "over your per-run limit of 3" — and then dropped it into a Counter for one aggregate log line.
    So every `sent` row carried a detail and every `pending` row carried none, and the one question
    an owner actually asks of the requests inbox ("why didn't THIS one go?") had no answer anywhere
    in the product. The reason is now kept on the title, which is what reaches the DB and the trace.
    """

    @pytest.fixture(autouse=True)
    def _fake_radarr(self, monkeypatch):
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: FakeArr())

    def test_a_title_below_the_auto_rating_bar_says_so(self):
        cfg = _cfg(radarr=RADARR, auto_min_demand=1, auto_min_rating=8.0, min_rating=7.0)
        report = _request_missing(
            cfg,
            FakeTmdb(),
            demand_of(MissingTitle(1, "Nearly", MediaType.MOVIE, 2020, rating=7.5, vote_count=900, demand=5)),
            dry_run=True,
        )
        assert len(report.queued) == 1
        assert "rated below 8.0" in report.queued[0].detail

    def test_a_title_below_the_auto_demand_bar_says_so(self):
        cfg = _cfg(radarr=RADARR, auto_min_demand=3, auto_min_rating=0.0, min_rating=7.0)
        report = _request_missing(
            cfg,
            FakeTmdb(),
            demand_of(MissingTitle(1, "Lonely", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=1)),
            dry_run=True,
        )
        assert "wanted by fewer than 3 people" in report.queued[0].detail

    def test_a_title_that_overflowed_the_per_run_cap_says_so(self):
        cfg = _cfg(radarr=RADARR, max_per_run=1, auto_min_demand=1, auto_min_rating=0.0, min_rating=7.0)
        report = _request_missing(
            cfg,
            FakeTmdb(),
            demand_of(
                MissingTitle(1, "First", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=9),
                MissingTitle(2, "Overflow", MediaType.MOVIE, 2020, rating=8.9, vote_count=900, demand=8),
            ),
            dry_run=False,
        )
        assert len(report.queued) == 1
        assert "over your per-run limit" in report.queued[0].detail

    def test_auto_send_switched_off_says_so(self):
        cfg = _cfg(radarr=RADARR, auto_send=False, min_rating=7.0)
        report = _request_missing(
            cfg,
            FakeTmdb(),
            demand_of(MissingTitle(1, "Waiting", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=9)),
            dry_run=True,
        )
        assert "auto-send is off" in report.queued[0].detail

    def test_an_excluded_title_says_so(self):
        cfg = _cfg(radarr=RADARR, auto_min_demand=1, auto_min_rating=0.0, min_rating=7.0)
        title = MissingTitle(1, "Blocked", MediaType.MOVIE, 2020, rating=9.0, vote_count=900, demand=9)
        title.excluded = True
        report = _request_missing(cfg, FakeTmdb(), demand_of(title), dry_run=True)
        assert "exclusion list" in report.queued[0].detail


class TestTheLookupBudgetFollowsTheOwnersRequestCap:
    """`requests.max_per_run` is validated 0..100, so the MDBList shortlist must scale with it.

    It was a flat 20. The TMDB gate filters the whole pool and has no limit, so an owner who set
    `max_per_run` to 40 got 40 requests on TMDB and at most 20 on IMDb/Trakt/RT/Metacritic — the same
    setting meaning two different things, with nothing anywhere saying so. This is the `_REORDER_TOP_N`
    shape: a hidden number quietly overriding a visible one.
    """

    def test_a_raised_cap_raises_the_pool(self):
        """The bug: at max_per_run=40 the old flat 20 could not even supply the run, let alone let
        the rating floors reject anything."""
        assert requests_mod._lookup_budget(40) > 40, "the pool must exceed the cap, or the run cannot fill"
        assert requests_mod._lookup_budget(100) == 400

    def test_a_low_send_rate_does_not_mean_a_shallow_look(self):
        """`max_per_run` is how many to SEND — everything else qualifying goes to the Waiting inbox.
        Choosing 3 a night says "add a little to my library", not "and barely look". The floor is what
        keeps those apart, and at 20 it did not: 20 lookups at the observed ~10% pass rate yield about
        two qualifying titles, so a modest cap silently meant a run that found nothing at all."""
        assert requests_mod._lookup_budget(3) == 100
        assert requests_mod._lookup_budget(1) == 100
        assert requests_mod._lookup_budget(0) == 100

    def test_the_gate_actually_looks_up_more_when_the_cap_is_raised(self, monkeypatch):
        """The wiring, not just the arithmetic: a flat budget at the floor must fail this."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        budget = requests_mod._lookup_budget(40)
        assert budget > requests_mod._MIN_LOOKUP_POOL, "the cap must be high enough to leave the floor"
        mdblist = FakeMdbList({})  # nothing cached, so every lookup is billed
        demand = demand_of(
            *[
                MissingTitle(i, f"t{i}", MediaType.MOVIE, 2020, rating=8.0, vote_count=900, demand=1)
                for i in range(1, budget * 2 + 1)
            ]
        )
        cfg = _cfg(radarr=RADARR, rating_source="imdb", max_per_run=40)

        _request_missing(cfg, FakeTmdb(), demand, dry_run=False, mdblist=mdblist)

        assert mdblist.live_lookups == budget


class TestACachedHeadOfTheListMustNotStarveTheGate:
    """Production, 2026-08-10..18: 10,488 titles wanted, `0 qualifying, 0 auto-sent, 0 queued`, every
    night for five days, and nothing sent to Radarr/Sonarr since the 13th.

    The gate rated the top `_lookup_budget` titles BY DEMAND and stopped there. Ratings cache for a
    week and the demand ranking barely moves, so the same head was re-inspected every night — the
    server's own cache showed 18 of 20 slots going to titles already rated and already rejected —
    while every title that WOULD have cleared the floor sat below the cut and was never looked at.

    The budget exists to protect MDBList's daily quota. A cache hit costs no quota, so billing one
    against the budget protects nothing and pins the run to the titles it has already rejected. Budget
    the API calls, and the walk can read straight past a stale head for free.

    The demand-vs-rating mismatch is what makes it permanent rather than unlucky: the shortlist is
    ordered by how many people want a title, the gate asks how well-rated it is, and on a large server
    the most-wanted MISSING titles are the ones nobody bothered to add — so the head of the list is
    systematically the worst-rated part of it.
    """

    def _cfg_imdb(self, **kw) -> RequestConfig:
        return _cfg(
            **{
                "radarr": RADARR,
                "rating_source": "imdb",
                "max_per_run": 3,
                "min_rating": 7.3,
                "min_votes": 100,
                "min_demand": 1,
                "auto_min_demand": 1,
                "auto_min_rating": 7.5,
                **kw,
            }
        )

    def test_a_qualifying_title_below_a_cached_head_is_still_found(self, monkeypatch):
        """The outage, minimised: a cached head longer than the budget that all fails, one that passes
        ranked beneath it.

        A slice of the budget's length never reaches the winner — not on this run, and not on any
        later one, because the head's ratings stay cached and its demand stays top.
        """
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        head_len = requests_mod._lookup_budget(3) + 50
        losers = [MissingTitle(i, f"loser{i}", MediaType.MOVIE, 2021, 0.0, 0, demand=5) for i in range(1, head_len + 1)]
        winner = MissingTitle(90_000, "winner", MediaType.MOVIE, 2021, 0.0, 0, demand=2)
        ratings: dict[int, tuple[float, int] | None] = {t.tmdb_id: (6.1, 5000) for t in losers}
        ratings[winner.tmdb_id] = (8.4, 9000)
        mdblist = FakeMdbList(ratings, cached={t.tmdb_id for t in losers})

        report = _request_missing(
            self._cfg_imdb(), FakeTmdb(), demand_of(*losers, winner), dry_run=False, mdblist=mdblist
        )

        assert [m.title for m in report.sent] == ["winner"]
        assert fake.movie_calls == [(winner.tmdb_id, False)]

    def test_reading_past_the_cached_head_costs_no_quota(self, monkeypatch):
        """The daily-cap guard is the reason the budget exists — it must survive the fix intact.

        Only the one uncached title may cost an API call, however far down the list it sits.
        """
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        head_len = requests_mod._lookup_budget(3) + 50
        losers = [MissingTitle(i, f"loser{i}", MediaType.MOVIE, 2021, 0.0, 0, demand=5) for i in range(1, head_len + 1)]
        winner = MissingTitle(90_000, "winner", MediaType.MOVIE, 2021, 0.0, 0, demand=2)
        ratings: dict[int, tuple[float, int] | None] = {t.tmdb_id: (6.1, 5000) for t in losers}
        ratings[winner.tmdb_id] = (8.4, 9000)
        mdblist = FakeMdbList(ratings, cached={t.tmdb_id for t in losers})

        _request_missing(self._cfg_imdb(), FakeTmdb(), demand_of(*losers, winner), dry_run=False, mdblist=mdblist)

        assert mdblist.live_lookups == 1, "cached titles must not bill a single request against the cap"
        assert mdblist.calls == head_len + 1, "but every one must actually have been consulted"

    def test_uncached_titles_still_stop_at_the_budget(self, monkeypatch):
        """The other half of the guard: when nothing is cached, the walk must stop at the budget and
        NOT read on through a 10,000-title pool spending a live request on each."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        budget = requests_mod._lookup_budget(3)
        # Flat demand, deliberately: a descending `100 - i` goes non-positive partway down and
        # `min_demand` then trims the pool below the budget, so the assertion would pass by running
        # out of titles rather than by the budget stopping the walk.
        pool = [MissingTitle(i, f"t{i}", MediaType.MOVIE, 2021, 0.0, 0, demand=5) for i in range(1, budget * 3)]
        mdblist = FakeMdbList({t.tmdb_id: (6.1, 5000) for t in pool})  # nothing cached, nothing passes

        _request_missing(self._cfg_imdb(), FakeTmdb(), demand_of(*pool), dry_run=False, mdblist=mdblist)

        assert mdblist.live_lookups == budget

    def test_a_clear_reject_is_not_re_rated_next_week(self, monkeypatch):
        """Without this the fix undoes itself in about a week.

        Everything rated is cached for 7 days, so in a steady state the titles expiring each night
        equal the titles rated each night — which is the budget. The whole allowance would go back to
        re-rating the same high-demand rejects and the walk would stop advancing again. A title far
        below the bar is held much longer; a near miss keeps the weekly re-check, because that is the
        one that can actually cross.
        """
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        hopeless = MissingTitle(1, "hopeless", MediaType.MOVIE, 2021, 0.0, 0, demand=9)
        near_miss = MissingTitle(2, "near miss", MediaType.MOVIE, 2021, 0.0, 0, demand=8)
        mdblist = FakeMdbList({1: (5.0, 5000), 2: (7.1, 5000)})  # floor is 7.3

        _request_missing(self._cfg_imdb(), FakeTmdb(), demand_of(hopeless, near_miss), dry_run=False, mdblist=mdblist)

        assert mdblist.deferred == {1: requests_mod._REJECT_RECHECK_TTL_S}
        assert 2 not in mdblist.deferred, "a title 0.2 off the bar must still be re-checked weekly"

    def test_a_deferred_title_is_still_admitted_when_the_floor_drops(self, monkeypatch):
        """Deferral holds the SCORE, not a verdict — so lowering min_rating admits it next run, free."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        title = MissingTitle(1, "held", MediaType.MOVIE, 2021, 0.0, 0, demand=9)
        mdblist = FakeMdbList({1: (6.0, 5000)})
        _request_missing(self._cfg_imdb(), FakeTmdb(), demand_of(title), dry_run=False, mdblist=mdblist)
        assert mdblist.deferred and not fake.movie_calls  # rejected at 7.3, and its score is held

        report = _request_missing(
            self._cfg_imdb(min_rating=5.5, auto_min_rating=5.5),
            FakeTmdb(),
            demand_of(MissingTitle(1, "held", MediaType.MOVIE, 2021, 0.0, 0, demand=9)),
            dry_run=False,
            mdblist=mdblist,
        )

        assert [m.title for m in report.sent] == ["held"]
        assert mdblist.live_lookups == 1, "the second run must read the held score, not re-buy it"

    def test_the_free_walk_is_still_bounded(self, monkeypatch):
        """Cache hits are free but not instant — each is a local read. A pool whose head is an
        unbounded run of cached titles must still terminate rather than scan the lot."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        limit = requests_mod._walk_limit(requests_mod._lookup_budget(3))
        pool = [MissingTitle(i, f"t{i}", MediaType.MOVIE, 2021, 0.0, 0, demand=1) for i in range(1, limit + 200)]
        mdblist = FakeMdbList({t.tmdb_id: (6.1, 5000) for t in pool}, cached={t.tmdb_id for t in pool})

        report = _request_missing(self._cfg_imdb(), FakeTmdb(), demand_of(*pool), dry_run=False, mdblist=mdblist)

        assert mdblist.calls == limit
        assert report.examined == limit

    def test_zero_qualifying_says_how_far_it_looked(self, monkeypatch):
        """The second half of the outage: it was SILENT. `0 qualifying, 0 auto-sent, 0 queued` is the
        same sentence whether the floors emptied the pool or the gate never reached the good titles,
        and neither the run stats nor the inbox carried the difference — the only way to tell them
        apart was reading the container's log by hand."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        pool = [MissingTitle(i, f"t{i}", MediaType.MOVIE, 2021, 0.0, 0, demand=100 - i) for i in range(1, 51)]
        mdblist = FakeMdbList({t.tmdb_id: (6.1, 5000) for t in pool}, cached={t.tmdb_id for t in pool})

        report = _request_missing(self._cfg_imdb(), FakeTmdb(), demand_of(*pool), dry_run=False, mdblist=mdblist)

        assert report.considered == 0
        assert report.pool_size == 50, "how many titles cleared the base floors"
        assert report.examined == 50, "how many the rating gate actually rated"
        assert report.lookups_spent == 0, "and what that cost against the daily cap"


class TestTheCachedHeadStarvesRowsToo:
    """Head-of-cache starvation on the row axis. It needs three or more rows whose pools overlap.

    The lookup budget is split between rows, which is right: it is an API quota. But the WALK limit
    was derived from each row's share of it, while the rating cache the walk has to get past is
    global to the run. So the first rows stop inside a head of already-cached titles, spend nothing,
    and hand their share to later rows — which then have a bigger walk limit and clear the head. The
    run looks healthy (budget fully spent, titles considered, no "nothing qualified" alert), while
    the rows at the TOP of the owner's row order get zero, every night.

    Not hypothetical for the server this was found on: it builds four per-person rows per user, two
    of them over the same movie pool.
    """

    def _cfg(self, **kw) -> RequestConfig:
        return _cfg(
            **{
                "radarr": RADARR,
                "rating_source": "imdb",
                "max_per_run": 4,
                "min_rating": 7.3,
                "min_votes": 100,
                "min_demand": 1,
                "auto_min_demand": 1,
                "auto_min_rating": 7.5,
                **kw,
            }
        )

    def test_the_first_row_is_not_starved_by_a_head_the_last_row_can_clear(self, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        cfg = self._cfg()
        rows = ["r0", "r1", "r2", "r3"]
        # A head every row must walk past, sized between one row's share of the budget and the whole
        # run's: short enough that the run CAN see past it, long enough that a quarter-share cannot.
        head_len = requests_mod._walk_limit(requests_mod._lookup_budget(cfg.max_per_run) // len(rows)) + 50
        head = [MissingTitle(i, f"cached{i}", MediaType.MOVIE, 2021, 0.0, 0, demand=90) for i in range(1, head_len)]
        winners = [MissingTitle(90_000 + i, f"win{i}", MediaType.MOVIE, 2021, 0.0, 0, demand=5) for i in range(4)]
        scores = {t.tmdb_id: (6.0, 5000) for t in head} | {w.tmdb_id: (8.9, 5000) for w in winners}
        mdblist = FakeMdbList(scores, cached={t.tmdb_id for t in head})
        pool = demand_of(*head, *winners)

        report = requests_mod.request_missing(
            cfg,
            FakeTmdb(),
            [requests_mod.RowRequest(slug, cfg, pool) for slug in rows],
            dry_run=False,
            mdblist=mdblist,
        )

        assert report.examined_by_row["r0"] >= head_len, (
            f"row r0 stopped at {report.examined_by_row['r0']} inside a {head_len}-title cached head — "
            "it spends nothing and hands its share to a later row, which then clears the head"
        )
        assert report.sent or report.queued, "the run as a whole must still find the good titles"


class TestLanguagePreference:
    """The language gate: which bar a title is judged against, and what "prefer" versus "only" means.

    The matrix `.claude/rules/testing.md` asks for, in full — mode (any / prefer / only) crossed with
    the title's language (preferred / other / unknown). No cell collapses into another: each of the
    three modes answers differently for a non-preferred title, and unknown is deliberately NOT the
    same case as "other" (see `is_preferred_language`).
    """

    def _title(self, tmdb_id: int, language: str, *, rating: float, demand: int = 5) -> MissingTitle:
        m = MissingTitle(tmdb_id, f"t{tmdb_id}", MediaType.MOVIE, 2020, rating=rating, vote_count=900, demand=demand)
        m.language = language
        return m

    def _cfg_lang(self, **kw) -> RequestConfig:
        """min_rating 7.0 -> the derived other-language bar is 8.5, and auto_min_rating sits below it
        at 8.0 so the LANGUAGE bar is what decides, not the ordinary auto bar."""
        base = dict(
            enabled=True,
            radarr=RADARR,
            min_rating=7.0,
            min_votes=100,
            min_demand=1,
            auto_send=True,
            auto_min_demand=1,
            auto_min_rating=8.0,
            max_per_run=10,
        )
        base.update(kw)
        return RequestConfig(**base)

    def _run(self, cfg, demand, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        return fake, report

    # ---- mode "any": one bar for everything (the shipped default) ----

    def test_any_mode_sends_every_language_on_the_one_bar(self, monkeypatch):
        """The default must be byte-identical to the behaviour before this setting existed."""
        demand = demand_of(
            self._title(1, "en", rating=8.2),
            self._title(2, "ja", rating=8.2),
            self._title(3, "", rating=8.2),
        )
        fake, _ = self._run(self._cfg_lang(language_mode="any"), demand, monkeypatch)
        assert sorted(c[0] for c in fake.movie_calls) == [1, 2, 3]

    # ---- mode "prefer": preferred keeps the normal bars, others need a higher one ----

    def test_prefer_sends_a_preferred_title_on_the_ordinary_bar(self, monkeypatch):
        demand = demand_of(self._title(1, "en", rating=8.2))
        fake, report = self._run(self._cfg_lang(language_mode="prefer"), demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [1]
        assert report.queued == []

    def test_prefer_holds_back_another_language_below_the_higher_bar(self, monkeypatch):
        """8.2 clears min_rating (7.0) AND auto_min_rating (8.0), and is still held — only the
        language bar (7.0 + 1.5 = 8.5) can explain that, which is exactly what it must say."""
        demand = demand_of(self._title(2, "ja", rating=8.2))
        fake, report = self._run(self._cfg_lang(language_mode="prefer"), demand, monkeypatch)
        assert fake.movie_calls == []
        assert [m.tmdb_id for m in report.queued] == [2]
        assert report.queued[0].detail == "rating below the bar for other languages (8.5)"

    def test_prefer_still_sends_another_language_that_is_really_highly_rated(self, monkeypatch):
        """The whole promise of the feature: great foreign titles are not excluded, only mid-tier ones."""
        demand = demand_of(self._title(2, "ja", rating=8.7))
        fake, report = self._run(self._cfg_lang(language_mode="prefer"), demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [2]
        assert report.queued == []

    def test_prefer_sends_a_title_sitting_exactly_on_the_bar(self, monkeypatch):
        """The comparison is `<`, so the bar itself passes. An off-by-one here silently moves
        everyone's threshold by a tenth of a point."""
        demand = demand_of(self._title(2, "ko", rating=8.5))
        fake, _ = self._run(self._cfg_lang(language_mode="prefer"), demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [2]

    def test_prefer_treats_an_unknown_language_as_preferred(self, monkeypatch):
        """Only a non-TMDB source (Trakt) leaves this empty. Holding those back would look like
        Trakt being broken rather than a language preference working."""
        demand = demand_of(self._title(3, "", rating=8.2))
        fake, _ = self._run(self._cfg_lang(language_mode="prefer"), demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [3]

    def test_prefer_honours_extra_languages_the_owner_added(self, monkeypatch):
        demand = demand_of(self._title(2, "ja", rating=8.2))
        cfg = self._cfg_lang(language_mode="prefer", preferred_languages=("en", "ja"))
        fake, _ = self._run(cfg, demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [2]

    def test_prefer_uses_an_explicit_bar_over_the_derived_one(self, monkeypatch):
        """min_rating_other=9.0 must beat the derived 8.5 — otherwise the setting reads back but
        never applies, the worst kind of disagreement between screen and run."""
        demand = demand_of(self._title(2, "ja", rating=8.7))
        cfg = self._cfg_lang(language_mode="prefer", min_rating_other=9.0)
        fake, report = self._run(cfg, demand, monkeypatch)
        assert fake.movie_calls == []
        assert report.queued[0].detail == "rating below the bar for other languages (9.0)"

    def test_a_zero_bar_is_a_real_choice_not_an_unset_one(self, monkeypatch):
        """0.0 is falsy, and the None-means-derive sentinel exists precisely so it cannot be mistaken
        for "unset" — a `x or derived` anywhere in the chain would turn this into 8.5."""
        demand = demand_of(self._title(2, "ja", rating=8.05))
        cfg = self._cfg_lang(language_mode="prefer", min_rating_other=0.0)
        fake, _ = self._run(cfg, demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [2]

    def test_prefer_with_an_empty_language_list_raises_the_bar_on_everything_it_can_identify(self, monkeypatch):
        """The fourth corner of the mode x list-state matrix, and the one the warning copy describes.

        With no languages listed, nothing is preferred — so every title whose language is KNOWN takes
        the higher bar, and only the unknown ones still go on the ordinary one. That last clause is
        why the on-screen warning says "every title Shortlist can identify a language for" rather
        than "every title": unknown stays permissive here, unlike in "only" mode.
        """
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            self._title(1, "en", rating=8.2),  # known, and now "other" — below the 8.5 bar
            self._title(2, "ja", rating=8.2),  # known, likewise
            self._title(3, "", rating=8.2),  # unknown — still preferred, still sent
        )
        cfg = self._cfg_lang(language_mode="prefer", preferred_languages=())
        fake, report = self._run(cfg, demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [3], "only the unidentifiable one goes"
        assert sorted(m.tmdb_id for m in report.queued) == [1, 2]
        assert all("other languages" in (m.detail or "") for m in report.queued)

    # ---- mode "only": never request another language at all ----

    def test_only_mode_drops_another_language_entirely(self, monkeypatch):
        """ "Only" is the one language decision that DISCARDS — a 9.9 must not reach the inbox either,
        or "never ask for this" would still be asking the owner about it every night."""
        demand = demand_of(self._title(1, "en", rating=8.2), self._title(2, "ja", rating=9.9))
        fake, report = self._run(self._cfg_lang(language_mode="only"), demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [1]
        assert [m.tmdb_id for m in report.queued] == []
        assert report.pool_size == 1, "the dropped title must not even be counted in the gated pool"

    def test_only_mode_keeps_an_unknown_language(self, monkeypatch):
        """Same call as `prefer` makes, and for the same reason — but here it is the difference
        between a Trakt title being requested and being silently deleted from the run."""
        demand = demand_of(self._title(3, "", rating=8.2))
        fake, _ = self._run(self._cfg_lang(language_mode="only"), demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [3]

    def test_only_mode_with_an_empty_language_list_requests_nothing(self, monkeypatch):
        """An empty list is a real state the row editor can produce, and it must not silently mean
        "everything" — the inverse of the control, on a path that adds titles to Radarr.

        The UNKNOWN title is the one that matters and the one this test originally missed. Unknown
        normally counts as preferred, so with an empty list every Trakt-sourced title was still
        auto-sent while the settings screen, the row editor and the reference table all said the
        server would ask for nothing. A test named `_requests_nothing` that only feeds it an English
        title proves the weaker claim and lets that copy go unchallenged.
        """
        demand = demand_of(
            self._title(1, "en", rating=9.0),
            self._title(2, "ja", rating=9.0),
            self._title(3, "", rating=9.0),  # unknown — the Trakt case
        )
        cfg = self._cfg_lang(language_mode="only", preferred_languages=())
        fake, report = self._run(cfg, demand, monkeypatch)
        assert fake.movie_calls == [], "nothing listed means nothing requested — unknown included"
        assert report.queued == [], "and nothing queued either; 'only' discards"

    # ---- the bar itself ----

    def test_the_derived_bar_is_clamped_to_a_reachable_number(self):
        """`min_rating` may legally be 10, and 10 + 1.5 is a bar no rating can clear — which turns
        "prefer" into "hold back every other language" while the screen still says 8.5-ish. The
        settings UI clamps its preview at 10, so an unclamped engine would also disagree with it."""
        assert requests_mod.other_language_bar(self._cfg_lang(min_rating=8.6)) == 10.0
        assert requests_mod.other_language_bar(self._cfg_lang(min_rating=10.0)) == 10.0

    def test_the_derived_bar_rounds_the_way_the_settings_screen_does(self):
        """The API accepts two decimals, so 7.25 + 1.5 = 8.75 — which the screen renders as 8.8.
        Two implementations of one rule that disagree is how a setting starts lying about itself.

        7.15 is the regression case: `round(8.65, 1)` is 8.6 (banker's rounding on the true binary
        value) where the browser's `Math.round(86.5) / 10` is 8.7. The obvious Python spelling was
        wrong on 42 of the 1001 two-decimal floors in range, and this is one of them."""
        assert requests_mod.other_language_bar(self._cfg_lang(min_rating=7.25)) == 8.8
        assert requests_mod.other_language_bar(self._cfg_lang(min_rating=7.15)) == 8.7

    def test_the_derived_bar_matches_the_settings_screens_formula_on_every_legal_floor(self):
        """Checks the engine against a copy of `otherLanguageBar` in web/src/lib/request-language.ts,
        `Math.round(Math.min(10, m + 1.5) * 10) / 10`, across the whole domain.
        """
        for hundredths in range(0, 1001):
            floor_value = hundredths / 100
            screen = math.floor(min(10.0, floor_value + 1.5) * 10 + 0.5) / 10
            assert requests_mod.other_language_bar(self._cfg_lang(min_rating=floor_value)) == screen, (
                f"min_rating={floor_value} diverges from the settings screen"
            )

    def test_a_title_one_row_knows_the_language_of_is_not_blank_in_another(self, monkeypatch):
        """Per-row demand builds one copy of a title per row, from that row's OWN users' candidates —
        so a row that only saw it via Trakt has no language while another row's TMDB copy does. In
        "only" mode the blank copy would be requested: the exact title the owner said never to ask
        for, sent because a different row happened to find it a different way."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        cfg = self._cfg_lang(language_mode="only")

        knows = self._title(42, "ja", rating=9.0)
        blank = self._title(42, "", rating=9.0)
        report = requests_mod.request_missing(
            cfg,
            FakeTmdb(),
            [
                requests_mod.RowRequest("trakt_row", cfg, demand_of(blank)),
                requests_mod.RowRequest("tmdb_row", cfg, demand_of(knows)),
            ],
            dry_run=False,
        )
        assert fake.movie_calls == [], "the row with the blank copy must not request an excluded title"
        assert report.pool_size == 0

    def test_the_language_drops_are_counted_apart_from_the_other_floors(self, monkeypatch):
        """`pool_size` drives the "nothing qualified" alert, which tells the owner which limit to
        loosen. A pool emptied by the language mode must not be reported as their demand and year
        settings being too tight — advice they could follow forever without effect."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(
            self._title(1, "ja", rating=9.0),
            self._title(2, "ko", rating=9.0),
            self._title(3, "en", rating=9.0),
        )
        report = _request_missing(self._cfg_lang(language_mode="only"), FakeTmdb(), demand, dry_run=False)
        assert report.dropped_by_language == 2
        assert report.pool_size == 1

    def test_a_poisoned_language_list_fails_closed_in_only_mode(self, monkeypatch):
        """`normalise_languages` degrades an unusable stored value to `()`, which lands in the same
        branch as a deliberately-cleared list — so in "only" mode a corrupt setting makes the run
        request NOTHING rather than everything.

        That direction is the point. This path adds titles to someone's library: a run that asks for
        nothing is a visible non-event the owner can investigate, where a run that asks for
        everything is a mess to undo.
        """
        from shortlist.engine.models import normalise_languages

        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        cfg = self._cfg_lang(language_mode="only", preferred_languages=normalise_languages(12345))
        assert cfg.preferred_languages == (), "a poisoned value degrades to empty, not to a crash"
        demand = demand_of(self._title(1, "en", rating=9.5), self._title(2, "ja", rating=9.5))
        fake, _ = self._run(cfg, demand, monkeypatch)
        assert fake.movie_calls == [], "fail closed — never request everything on a corrupt setting"

    def test_a_poisoned_language_list_degrades_instead_of_crashing_every_run(self):
        """The context builder reads this on EVERY run, and validation does not cover every way a
        value can get into the database — a hand edit, a future format, a downgrade. A TypeError here
        is a crash loop rather than one broken setting, which is the shape of a bug this codebase has
        already shipped once (`row.size: "abc"` crashed every run and 500'd two endpoints).

        A bare string is the subtle one: iterating "en" yields ("e", "n"), two codes that match
        nothing, silently putting every title on the higher bar.
        """
        from shortlist.engine.models import normalise_languages, row_languages_or_inherit

        assert normalise_languages("en") == ("en",), "a bare string is ONE code, not two letters"
        assert normalise_languages(["EN", None, 5, "", "  ja  "]) == ("en", "ja")
        for poison in (123, 4.5, True, {"a": 1}, object()):
            assert normalise_languages(poison) == ()
            assert row_languages_or_inherit(poison) == ()
        # The inherit/cleared distinction must survive the hardening — they mean different things.
        assert row_languages_or_inherit(None) is None, "None inherits the owner's list"
        assert row_languages_or_inherit([]) == (), "[] is a row that cleared its languages"

    def test_a_title_two_rows_wanted_counts_as_one_language_drop(self, monkeypatch):
        """`report.wanted` is a DEDUPLICATED set of keys, and the "nothing qualified" alert compares
        the two to ask "did the language setting rule out everything?". Summing per row counts a
        title two rows both wanted twice, so the drop count can exceed `wanted` and the alert then
        blames the language setting as the sole cause when it was not — the exact mis-attribution
        this counter was added to prevent, reintroduced one level up."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        cfg = self._cfg_lang(language_mode="only")
        report = requests_mod.request_missing(
            cfg,
            FakeTmdb(),
            [
                requests_mod.RowRequest("row_a", cfg, demand_of(self._title(42, "ja", rating=9.0))),
                requests_mod.RowRequest("row_b", cfg, demand_of(self._title(42, "ja", rating=9.0))),
            ],
            dry_run=False,
        )
        assert report.wanted == 1, "one title, however many rows wanted it"
        assert report.dropped_by_language == 1, "and one drop — not one per row"
        assert report.dropped_by_language <= report.wanted

    def test_nothing_is_counted_as_a_language_drop_in_the_other_modes(self, monkeypatch):
        """ "prefer" holds back at the AUTO tier, so it must never register as a base-floor drop —
        or the alert would blame the language setting for titles sitting safely in the inbox."""
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        demand = demand_of(self._title(1, "ja", rating=7.4))
        report = _request_missing(self._cfg_lang(language_mode="prefer"), FakeTmdb(), demand, dry_run=False)
        assert report.dropped_by_language == 0
        assert [m.tmdb_id for m in report.queued] == [1]

    def test_language_matching_is_case_insensitive_at_the_boundary(self, monkeypatch):
        """TMDB reports lowercase, but a code typed into settings or seeded from an env var may not
        be — and a case mismatch would reclassify a whole language as "other" silently."""
        from shortlist.engine.models import normalise_languages

        demand = demand_of(self._title(2, "ja", rating=8.2))
        cfg = self._cfg_lang(language_mode="prefer", preferred_languages=normalise_languages(["EN", "JA"]))
        fake, _ = self._run(cfg, demand, monkeypatch)
        assert [c[0] for c in fake.movie_calls] == [2]


OVERSEERR = SeerrTarget(url="http://overseerr.test", api_key="ok")


def _refusal(detail: str, snapshot: dict) -> requests_mod.Refusal:
    return requests_mod.Refusal(detail, requests_mod.SendSetup.from_snapshot(snapshot))


class FakeSeerr:
    """A stand-in Overseerr/Jellyseerr client that records requests and can be told to fail.

    Deliberately NOT easier than the real client: `media_state` is keyed the way the real one keys
    it, by `TitleKey`, so a test cannot pass against a keying production doesn't use.
    """

    def __init__(
        self,
        *,
        state: dict[TitleKey, str] | None = None,
        blocked: set[TitleKey] | None = None,
        raise_on_state: Exception | None = None,
        target: SeerrTarget = OVERSEERR,
    ):
        self.blocked = blocked or set()
        # The real client exposes this so `_send_claims` can key its client cache by it. A fake
        # without it made the send path AttributeError the moment that cache was introduced — which
        # is the fake being easier than the server, the one thing the testing rules forbid.
        self.target = target
        self.state = state or {}
        self.raise_on_state = raise_on_state
        self.state_calls = 0
        self.requests: list[tuple[int, MediaType, bool]] = []
        self.season_calls: list[list[int] | None] = []  # the seasons each request named; None = all
        self.blocklist_error: str | None = None

    def blocklisted(self) -> set[TitleKey]:
        return self.blocked

    def media_state(self) -> dict[TitleKey, str]:
        self.state_calls += 1
        if self.raise_on_state:
            raise self.raise_on_state
        return self.state

    def request_title(self, tmdb_id: int, media_type: MediaType, *, dry_run: bool, seasons: list[int] | None = None):
        self.requests.append((tmdb_id, media_type, dry_run))
        self.season_calls.append(seasons)
        if TitleKey(tmdb_id, media_type) in self.state:
            return "skipped_present", "already in Overseerr", None
        return ("would_request" if dry_run else "requested"), "requested from Overseerr", None


class TestOverseerrTarget:
    """The Overseerr/Jellyseerr route, cell by cell against the Arr route it replaces."""

    def _run(self, monkeypatch, fake: FakeSeerr, demand, **kw):
        monkeypatch.setattr(requests_mod, "SeerrClient", lambda *a, **k: fake)
        cfg = _cfg(overseerr=OVERSEERR, **kw.pop("cfg", {}))
        # Every show has a TVDB id unless a test says otherwise, as nearly every real one does: Seerr
        # needs one to deliver a show to Sonarr, so a show without one is held back on this route.
        tvdb = {t.tmdb_id: 900_000 + t.tmdb_id for t in demand.values() if t.media_type is not MediaType.MOVIE}
        tmdb = FakeTmdb(tvdb | kw.pop("tvdb", {}))
        return cfg, _request_missing(cfg, tmdb, demand, dry_run=kw.pop("dry_run", False), **kw)

    def test_movies_and_shows_both_go_through_the_one_client(self, monkeypatch):
        """The Arr route needs two apps; this one takes both media types through one client."""
        fake = FakeSeerr()
        demand = demand_of(
            MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3),
            MissingTitle(1399, "a show", MediaType.SHOW, 2011, rating=9.2, vote_count=900, demand=3),
        )
        _, report = self._run(monkeypatch, fake, demand)
        assert sorted(t for t, _, _ in fake.requests) == [603, 1399]
        assert {o.status for o in report.outcomes} == {"requested"}

    def test_a_title_overseerr_already_knows_is_dropped_before_the_gate(self, monkeypatch):
        """Overseerr's media table is the union of "in Plex" and "already requested", so a title it
        knows about is not missing — the same drop `_apply_arr_state` does from four Arr calls."""
        fake = FakeSeerr(state={TitleKey(603, MediaType.MOVIE): "downloading"})
        demand = demand_of(
            MissingTitle(603, "on its way", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3),
            MissingTitle(604, "genuinely missing", MediaType.MOVIE, 1999, rating=8.6, vote_count=900, demand=3),
        )
        _, report = self._run(monkeypatch, fake, demand)
        assert [t for t, _, _ in fake.requests] == [604]
        assert report.arr_present == {(603, "movie")}

    def test_a_show_is_matched_on_tmdb_not_tvdb(self, monkeypatch):
        """`FakeTmdb` would happily hand back a TVDB id; reading one here would be a bug, because
        Overseerr keys shows by TMDB and the inbox's stale-row prune keys `arr_present` the same."""
        fake = FakeSeerr(state={TitleKey(1399, MediaType.SHOW): "downloaded"})
        demand = demand_of(MissingTitle(1399, "a show", MediaType.SHOW, 2011, rating=9.2, vote_count=900, demand=3))
        _, report = self._run(monkeypatch, fake, demand)
        assert fake.requests == []
        assert report.arr_present == {(1399, "show")}

    def test_a_show_without_a_tvdb_id_is_held_back_on_this_route_too(self, monkeypatch):
        """Asked by TMDB id, but delivered to Sonarr by TVDB id — and Seerr 3.4.1 DELETES a show request
        it cannot map (`MediaRequestSubscriber.sendToSonarr`: no `external_ids.tvdb_id` -> remove the
        media and the request, throw "TVDB ID not found"). Shortlist had already filed it as sent, so
        the show vanished from both apps: The Vampire Lestat and Animaniacs, 2026-09-03."""
        fake = FakeSeerr()
        demand = demand_of(
            MissingTitle(1399, "no tvdb show", MediaType.SHOW, 2011, rating=9.2, vote_count=900, demand=9),
            MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3),
        )
        _, report = self._run(monkeypatch, fake, demand, tvdb={1399: None}, cfg={"max_per_run": 1})
        assert [t for t, _, _ in fake.requests] == [603]
        [held] = report.queued
        assert held.tmdb_id == 1399
        assert held.detail.startswith("no TheTVDB id"), held.detail

    def test_approving_a_show_without_a_tvdb_id_is_skipped_not_filed(self, monkeypatch):
        """The inbox path reaches the send directly, so the send has to refuse it as well — filing it
        would be marked sent here and deleted there."""
        fake = FakeSeerr()
        monkeypatch.setattr(requests_mod, "SeerrClient", lambda *a, **k: fake)
        title = MissingTitle(1399, "no tvdb show", MediaType.SHOW, 2011, rating=9.2, vote_count=900)
        report = requests_mod.request_titles_by_row(
            {"r": _cfg(overseerr=OVERSEERR)}, FakeTmdb({1399: None}), [("r", title)], dry_run=False
        )
        assert fake.requests == []
        assert [o.status for o in report.outcomes] == ["skipped_no_tvdb"]
        assert "Add it in Sonarr yourself" in report.outcomes[0].detail

    def test_a_failed_state_fetch_fails_open(self, monkeypatch):
        """Same contract as the Arr reconcile: a redundant request is a far smaller sin than
        silently dropping a title the owner wanted."""
        fake = FakeSeerr(raise_on_state=SeerrError("Overseerr unreachable (ConnectError)"))
        demand = demand_of(MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3))
        _, report = self._run(monkeypatch, fake, demand)
        assert [t for t, _, _ in fake.requests] == [603]
        assert report.arr_present == set()

    def test_dry_run_never_writes(self, monkeypatch):
        fake = FakeSeerr()
        demand = demand_of(MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3))
        _, report = self._run(monkeypatch, fake, demand, dry_run=True)
        assert fake.requests == [(603, MediaType.MOVIE, True)]
        assert [o.status for o in report.outcomes] == ["would_request"]

    def test_a_failed_send_is_a_footnote_not_a_run_failure(self, monkeypatch):
        """The *seerr is optional plumbing — the same promise `_request_one` makes for the Arrs."""

        class Boom(FakeSeerr):
            def request_title(self, tmdb_id, media_type, *, dry_run, seasons=None):
                raise SeerrError("Overseerr refused the request (HTTP 500): boom")

        fake = Boom()
        demand = demand_of(MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3))
        _, report = self._run(monkeypatch, fake, demand)
        assert [o.status for o in report.outcomes] == ["error"]
        assert report.sent == []

    def test_the_arr_route_is_untouched_when_no_seerr_target_is_set(self, monkeypatch):
        """The default. Adding a second route must not change what an existing install does."""
        arr = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: arr)
        demand = demand_of(MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3))
        _request_missing(_cfg(radarr=RADARR), FakeTmdb(), demand, dry_run=False)
        assert [c[0] for c in arr.movie_calls] == [603]

    def test_a_chosen_but_unconnected_overseerr_is_explained_in_its_own_words(self, monkeypatch):
        """The message the owner actually reads.

        With only the targets to go on, "Overseerr picked but not connected" was indistinguishable
        from "Radarr not configured" — so every title came back `Radarr not fully configured (check
        quality profile and root folder)`, naming an app they had deliberately stopped using and two
        settings their route does not have. That text reaches the run event and the run-detail UI.
        """
        demand = demand_of(MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3))
        cfg = _cfg(target="overseerr")  # chosen, but no target resolved
        report = _request_missing(cfg, FakeTmdb(), demand, dry_run=False)
        assert report.outcomes == []
        [held] = report.queued
        assert held.tmdb_id == 603
        assert held.detail.startswith("Overseerr isn't connected")
        assert "Radarr" not in held.detail

        # Only a hand-approved title reaches the send.
        sent = requests_mod.request_titles_by_row({"r": cfg}, FakeTmdb(), [("r", held)], dry_run=False)
        assert [o.status for o in sent.outcomes] == ["skipped_no_target"]
        assert "Overseerr" in sent.outcomes[0].detail
        assert "Radarr" not in sent.outcomes[0].detail

    def test_a_run_stopped_between_sends_queues_the_rest(self, monkeypatch):
        fake = FakeSeerr()
        demand = demand_of(
            MissingTitle(603, "first", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=5),
            MissingTitle(604, "second", MediaType.MOVIE, 1999, rating=8.6, vote_count=900, demand=3),
        )

        _, report = self._run(monkeypatch, fake, demand, cancelled=lambda: bool(fake.requests))

        assert [t for t, _, _ in fake.requests] == [603]
        assert [m.tmdb_id for m in report.sent] == [603]
        [held] = report.queued
        assert held.tmdb_id == 604
        assert held.detail.startswith("the run was stopped")
        assert held.detail.startswith(requests_mod.QUEUE_REASON_PREFIXES)

    def test_a_resolved_target_settles_the_route_on_its_own(self):
        """The inverse state is nonsense, so it is made unreachable rather than merely avoided: an
        `overseerr` target the route ignores is only ever a way to send to the wrong app."""
        cfg = RequestConfig(enabled=True, overseerr=OVERSEERR)
        assert cfg.target == "overseerr"

    def test_a_blocklist_that_could_not_be_read_is_a_warning_on_the_run(self, monkeypatch):
        fake = FakeSeerr()
        fake.blocklist_error = "it needs View Blocklist"
        demand = demand_of(MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3))

        _, report = self._run(monkeypatch, fake, demand)

        [warning] = report.warnings
        assert "blocklist" in warning and "View Blocklist" in warning

    def test_a_blocklisted_title_is_flagged_rather_than_asked_for_again(self, monkeypatch):
        """The gap this closes. This route was documented as having no "never fetch this" list — it
        has one, spelled `/blocklist`, and ignoring it meant re-asking every night for exactly the
        titles the owner had gone out of their way to refuse."""
        fake = FakeSeerr(blocked={TitleKey(603, MediaType.MOVIE)})
        demand = demand_of(
            MissingTitle(603, "blocklisted", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3),
            MissingTitle(604, "fine", MediaType.MOVIE, 1999, rating=8.6, vote_count=900, demand=3),
        )
        _, report = self._run(monkeypatch, fake, demand)
        # Kept, flagged, and held OUT of auto-send — the existing `excluded` machinery already does
        # the right thing once the flag is set, so the blocklisted title lands in the inbox with its
        # reason on it instead of being asked for again or silently vanishing.
        assert [t for t, _, _ in fake.requests] == [604]
        assert [m.tmdb_id for m in report.sent] == [604]
        queued = {m.tmdb_id: m for m in report.queued}
        assert queued[603].excluded is True
        # The reason travels ON the title, which is what the inbox renders — and it names the
        # BLOCKLIST, not "an Arr exclusion list", so the owner is sent to the app that holds it.
        assert queued[603].detail == "on the blocklist"


def _show(*, demand: int = 3) -> MissingTitle:
    """A new object each time: the request pass writes ids, reasons and tags onto what it is given."""
    return MissingTitle(1399, "a show", MediaType.SHOW, 2011, rating=9.2, vote_count=900, demand=demand)


class TestATitleThatCannotBeSentNeverHoldsASlot:
    """A refusal that will repeat must not win an auto-send slot night after night: with one
    slot, a refused show would take it every run and the film below it would never go."""

    def _night(self, monkeypatch, cfg, **kw):
        fake = FakeSeerr()
        monkeypatch.setattr(requests_mod, "SeerrClient", lambda *a, **k: fake)
        demand = demand_of(
            _show(demand=5), MissingTitle(550, "a film", MediaType.MOVIE, 1999, rating=8.8, vote_count=900, demand=3)
        )
        report = _request_missing(cfg, FakeTmdb({1399: 81189}), demand, dry_run=False, **kw)
        return report, [o.tmdb_id for o in report.outcomes if o.status == "requested"]

    @pytest.mark.parametrize("mode", ["pilot", "none"])
    def test_a_mode_overseerr_cannot_take_is_held_before_the_slots_are_shared(self, monkeypatch, mode):
        cfg = _cfg(overseerr=OVERSEERR, target="overseerr", sonarr_monitor=mode, max_per_run=1)
        report, sent = self._night(monkeypatch, cfg)
        assert sent == [550]
        [held] = [m for m in report.queued if m.tmdb_id == 1399]
        assert held.detail.startswith("not possible through Overseerr")

    SEERR_ALL: ClassVar[dict] = {"service": "overseerr", "monitor": "all", "season_count": 1}

    def test_a_title_refused_lately_waits_in_the_inbox_and_frees_its_slot(self, monkeypatch):
        cfg = _cfg(overseerr=OVERSEERR, target="overseerr", max_per_run=1)
        refused = {(1399, "show"): _refusal("TMDB lists no seasons for this show yet", self.SEERR_ALL)}
        report, sent = self._night(monkeypatch, cfg, recently_refused=refused)
        assert sent == [550]
        [held] = [m for m in report.queued if m.tmdb_id == 1399]
        assert held.detail == "refused when last sent, tried again in a week: TMDB lists no seasons for this show yet"

    @pytest.mark.parametrize(
        "target",
        [
            {"service": "sonarr", "monitor": "all", "season_count": 1},  # sent to Sonarr; the row now uses Overseerr
            {"service": "overseerr", "monitor": "lastSeason", "season_count": 1},  # refused under another mode
            {"service": "overseerr", "destination": "http://other.test", "monitor": "all", "season_count": 1},
        ],
    )
    def test_a_change_of_setup_lifts_the_hold(self, monkeypatch, target):
        cfg = _cfg(overseerr=OVERSEERR, target="overseerr", max_per_run=1)
        refused = {(1399, "show"): _refusal("Sonarr could not find this title", target)}
        _, sent = self._night(monkeypatch, cfg, recently_refused=refused)
        assert sent == [1399]

    @pytest.mark.parametrize("media", [MediaType.MOVIE, MediaType.SHOW])
    @pytest.mark.parametrize("route", ["arr", "overseerr"])
    @pytest.mark.parametrize("change", ["nothing", "app", "destination", "season_mode"])
    def test_a_refusal_holds_a_title_only_while_it_would_be_sent_the_same_way(self, monkeypatch, media, route, change):
        arr, seerr = FakeArr(), FakeSeerr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: arr)
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: arr)
        monkeypatch.setattr(requests_mod, "SeerrClient", lambda *a, **k: seerr)
        is_movie = media is MediaType.MOVIE
        arr_app, arr_target = ("radarr", RADARR) if is_movie else ("sonarr", SONARR)
        if route == "arr":
            cfg = _cfg(radarr=RADARR, sonarr=SONARR)
            service, other_app, url = arr_app, "overseerr", arr_target.url
        else:
            cfg = _cfg(overseerr=OVERSEERR, target="overseerr")
            service, other_app, url = "overseerr", arr_app, OVERSEERR.url
        # As the claim stores it: a movie has no season settings.
        target = {
            "service": service,
            "destination": url,
            "monitor": None if is_movie else "all",
            "season_count": None if is_movie else 1,
        }
        key, value = {
            "nothing": ("service", service),
            "app": ("service", other_app),
            "destination": ("destination", "http://other.test"),
            "season_mode": ("monitor", "lastSeason"),
        }[change]
        title = MissingTitle(1399, "a title", media, 2011, rating=9.2, vote_count=900, demand=3)
        refused = {(1399, media.value): _refusal("could not find this title", target | {key: value})}

        report = _request_missing(
            cfg, FakeTmdb({1399: 81189}), demand_of(title), dry_run=False, recently_refused=refused
        )

        held = change == "nothing" or (change == "season_mode" and is_movie)
        assert [o.status for o in report.outcomes] == ([] if held else ["requested"])
        assert [m.tmdb_id for m in report.queued] == ([1399] if held else [])

    def test_with_nothing_refused_the_higher_demand_title_takes_the_slot(self, monkeypatch):
        cfg = _cfg(overseerr=OVERSEERR, target="overseerr", max_per_run=1)
        _, sent = self._night(monkeypatch, cfg)
        assert sent == [1399]


class TestSeasonsOnTheSeerrRoute:
    """First/last N seasons reach Overseerr as a season list; the modes it cannot take are refused."""

    DETAILS: ClassVar[dict] = {
        "seasons": [
            {"season_number": 0, "episode_count": 3, "air_date": "2010-01-01"},
            {"season_number": 1, "episode_count": 10, "air_date": "2011-01-01"},
            {"season_number": 2, "episode_count": 10, "air_date": "2012-01-01"},
            {"season_number": 3, "episode_count": 10, "air_date": "2013-01-01"},
        ]
    }

    def _send(self, monkeypatch, *, monitor: str, count: int = 2, details=None):
        fake = FakeSeerr()
        monkeypatch.setattr(requests_mod, "SeerrClient", lambda *a, **k: fake)
        monkeypatch.setattr(requests_mod, "_today", lambda: date(2026, 10, 11))
        cfg = _cfg(overseerr=OVERSEERR, sonarr_monitor=monitor, season_count=count)
        tmdb = FakeTmdb({1399: 81189}, details=self.DETAILS if details is None else details)
        report = requests_mod.request_titles_by_row({"r": cfg}, tmdb, [("r", _show())], dry_run=False)
        return fake, report.outcomes[0]

    def test_all_still_asks_for_every_season(self, monkeypatch):
        fake, outcome = self._send(monkeypatch, monitor="all")
        assert fake.season_calls == [None]
        assert outcome.status == "requested"

    def test_first_seasons_are_computed_from_tmdb(self, monkeypatch):
        fake, _ = self._send(monkeypatch, monitor="firstSeason", count=2)
        assert fake.season_calls == [[1, 2]]

    def test_last_seasons_are_computed_from_tmdb(self, monkeypatch):
        fake, _ = self._send(monkeypatch, monitor="lastSeason", count=2)
        assert fake.season_calls == [[2, 3]]

    # Every refusal here is a `skipped_*` status, never "error": the request claim records anything
    # else as an uncertain send, and an uncertain send is never retried — so one TMDB blip, or a
    # Sonarr-only mode left over from before the owner switched routes, would block the show for good.
    @pytest.mark.parametrize("mode", ["pilot", "none"])
    def test_a_mode_overseerr_cannot_take_is_refused_and_sends_nothing(self, monkeypatch, mode):
        fake, outcome = self._send(monkeypatch, monitor=mode)
        assert fake.requests == []
        assert outcome.status == "skipped_unsupported"
        assert "Overseerr can't take" in outcome.detail
        assert "How much of a show to grab" in outcome.detail

    def test_a_tmdb_failure_is_refused_never_a_request_for_every_season(self, monkeypatch):
        fake, outcome = self._send(monkeypatch, monitor="firstSeason", details=RuntimeError("TMDB API error HTTP 503"))
        assert fake.requests == []
        assert outcome.status == "skipped_not_sent"  # a blip, retried next run; not a standing refusal
        assert "next run" in outcome.detail
        assert "503" not in outcome.detail

    def test_a_show_with_no_listed_seasons_is_refused(self, monkeypatch):
        fake, outcome = self._send(monkeypatch, monitor="lastSeason", details={"seasons": []})
        assert fake.requests == []
        assert outcome.status == "skipped_no_seasons"
        assert "lists no seasons" in outcome.detail

    @pytest.mark.parametrize(
        ("mode", "details"),
        # "pilot" is held before the send, with its own reason: TestATitleThatCannotBeSentNeverHoldsASlot.
        [("firstSeason", RuntimeError("TMDB down")), ("lastSeason", {"seasons": []})],
    )
    def test_a_refused_show_waits_in_the_inbox_with_its_reason(self, monkeypatch, mode, details):
        """Skips are normally settled facts the inbox leaves out; these are not — the owner can act on
        them, and next run may succeed — so the auto-send pass queues them with the reason."""
        fake = FakeSeerr()
        monkeypatch.setattr(requests_mod, "SeerrClient", lambda *a, **k: fake)
        monkeypatch.setattr(requests_mod, "_today", lambda: date(2026, 10, 11))
        cfg = _cfg(overseerr=OVERSEERR, sonarr_monitor=mode, season_count=1)
        tmdb = FakeTmdb({1399: 81189}, details=self.DETAILS if details is None else details)
        demand = demand_of(_show())

        report = _request_missing(cfg, tmdb, demand, dry_run=False)

        assert fake.requests == []
        [held] = report.queued
        assert held.tmdb_id == 1399
        assert held.detail == report.outcomes[0].detail

    def test_a_movie_is_unaffected_by_the_mode(self, monkeypatch):
        fake = FakeSeerr()
        monkeypatch.setattr(requests_mod, "SeerrClient", lambda *a, **k: fake)
        movie = MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3)
        cfg = _cfg(overseerr=OVERSEERR, sonarr_monitor="pilot")
        report = requests_mod.request_titles_by_row({"r": cfg}, FakeTmdb(), [("r", movie)], dry_run=False)
        assert fake.season_calls == [None]
        assert report.outcomes[0].status == "requested"

    def test_the_arr_route_tells_sonarr_which_seasons_have_aired(self, monkeypatch):
        monkeypatch.setattr(requests_mod, "_today", lambda: date(2026, 10, 11))
        announced = {"season_number": 4, "episode_count": 8, "air_date": "2027-03-01"}
        details = {"seasons": [*self.DETAILS["seasons"], announced]}
        sonarr = FakeArr()
        requests_mod._request_one(
            _show(),
            None,
            sonarr,
            FakeTmdb({1399: 81189}, details=details),
            dry_run=False,
            sonarr_monitor="lastSeason",
        )
        assert sonarr.tmdb_seasons_calls == [{1: True, 2: True, 3: True, 4: False}]

    def test_a_tmdb_failure_still_sends_last_seasons_to_sonarr(self):
        sonarr = FakeArr()
        report = requests_mod._request_one(
            _show(),
            None,
            sonarr,
            FakeTmdb({1399: 81189}, details=RuntimeError("tmdb down")),
            dry_run=False,
            sonarr_monitor="lastSeason",
        )
        assert report.status == "requested"
        assert sonarr.tmdb_seasons_calls == [None]

    def test_first_seasons_do_not_read_tmdb_seasons(self):
        sonarr = FakeArr()
        requests_mod._request_one(
            _show(),
            None,
            sonarr,
            FakeTmdb({1399: 81189}, details=AssertionError("read")),
            dry_run=False,
            sonarr_monitor="firstSeason",
        )
        assert sonarr.tmdb_seasons_calls == [None]

    def test_the_arr_route_passes_the_count_to_sonarr(self):
        sonarr = FakeArr()
        requests_mod._request_one(
            _show(),
            None,
            sonarr,
            FakeTmdb({1399: 81189}),
            dry_run=False,
            sonarr_monitor="lastSeason",
            season_count=3,
        )
        assert sonarr.season_count_calls == [3]
