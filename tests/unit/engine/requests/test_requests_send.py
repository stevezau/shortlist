"""Request pass: what one title's failure costs the others, and what survives a fallback or a fold."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace

import httpx
import pytest

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.arr import RadarrClient
from shortlist.engine.models import ArrTarget, MediaType, MissingTitle
from shortlist.engine.requests import missing as requests_mod
from shortlist.server.services.requests.actions import AutomaticRequestGuard, recently_refused_requests
from tests.unit.engine.requests.requests_support import (
    RADARR,
    SONARR,
    FakeArr,
    FakeMdbList,
    FakeTmdb,
    _cand,
    _cfg,
    _request_missing,
)


def _movies(*ids: int) -> dict:
    """Movies ranked in the order given: the first is the most wanted."""
    return {
        (i, MediaType.MOVIE): MissingTitle(
            i, f"film {i}", MediaType.MOVIE, 2020, rating=8.0, vote_count=900, demand=len(ids) - n
        )
        for n, i in enumerate(ids)
    }


class TestAccumulateRating:
    @pytest.mark.parametrize("unrated_first", [True, False])
    def test_a_rated_copy_supplies_the_rating_whichever_person_came_first(self, unrated_first):
        # A Trakt-only copy has no rating or votes; the floors must not depend on who was processed first.
        unrated = _cand(2, MediaType.MOVIE, rating=0.0, votes=0)
        rated = _cand(2, MediaType.MOVIE, rating=8.0, votes=500)
        demand: requests_mod.DemandMap = {}
        for candidate in [unrated, rated] if unrated_first else [rated, unrated]:
            requests_mod.accumulate(demand, [candidate])
        title = demand[(2, MediaType.MOVIE)]
        assert (title.rating, title.vote_count) == (8.0, 500)


def test_a_rate_limit_falls_back_on_the_tmdb_scores_the_titles_arrived_with(monkeypatch):
    # Rotten Tomatoes carries no votes, so a title scored before the 429 failed `min_votes` on the fallback.
    fake = FakeArr()
    monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
    mdblist = FakeMdbList({1: (9.0, 0)}, rate_limit_after=1)
    cfg = _cfg(radarr=RADARR, rating_source="tomatoes", min_votes=100)

    report = _request_missing(cfg, FakeTmdb(), _movies(1, 2), dry_run=False, mdblist=mdblist)

    assert report.ratings_rate_limited is True
    assert [c[0] for c in fake.movie_calls] == [1, 2]
    assert [(m.rating, m.vote_count) for m in report.sent] == [(8.0, 900), (8.0, 900)]
    assert report.examined == report.pool_size == 2


class TestOneTitlesFailureLeavesTheRest:
    def _run(self, monkeypatch, fake: FakeArr, **kw):
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        return _request_missing(_cfg(radarr=RADARR), FakeTmdb(), _movies(1, 2, 3), dry_run=False, **kw)

    def test_a_claim_that_cannot_be_taken_sends_nothing_for_that_title_only(self, monkeypatch):
        fake = FakeArr()

        @contextmanager
        def guard(slug, title, cfg):
            if title.tmdb_id == 2:
                raise RuntimeError("database is locked")
            yield lambda outcome: None

        report = self._run(monkeypatch, fake, acquisition_guard=guard)

        assert [c[0] for c in fake.movie_calls] == [1, 3]
        assert [o.status for o in report.outcomes] == ["requested", "skipped_not_sent", "requested"]
        assert [m.tmdb_id for m in report.sent] == [1, 3]
        [queued] = report.queued
        assert queued.tmdb_id == 2 and queued.detail.startswith("Nothing was sent")

    def test_a_failure_after_the_claim_is_recorded_as_uncertain(self, monkeypatch):
        fake = FakeArr()

        @contextmanager
        def guard(slug, title, cfg):
            def record(outcome):
                if title.tmdb_id == 2:
                    raise RuntimeError("database is locked")

            yield record

        report = self._run(monkeypatch, fake, acquisition_guard=guard)

        assert [o.status for o in report.outcomes] == ["requested", "error", "requested"]
        assert [m.tmdb_id for m in report.queued] == [2]

    def test_an_unexpected_error_from_the_app_never_reaches_the_inbox_verbatim(self, monkeypatch):
        fake = FakeArr()
        add_movie = fake.add_movie

        def add(tmdb_id, **kw):
            if tmdb_id == 1:
                raise RuntimeError("http://user:hunter2@radarr.test")
            return add_movie(tmdb_id, **kw)

        fake.add_movie = add
        report = self._run(monkeypatch, fake)

        assert [o.status for o in report.outcomes] == ["error", "requested", "requested"]
        assert "hunter2" not in report.outcomes[0].detail


class TestArrPresenceCheckFailures:
    """The reconcile fails open on what a Radarr/Sonarr read can do wrong, not on a bug of ours."""

    def test_a_programming_error_is_not_read_as_an_empty_library(self):
        fake = FakeArr()
        fake.library_tmdb_ids = lambda: (_ for _ in ()).throw(AttributeError("no such attribute"))

        with pytest.raises(AttributeError):
            requests_mod._apply_arr_state(FakeTmdb(), list(_movies(1).values()), fake, None)

    def test_a_reply_that_is_not_json_fails_open(self, monkeypatch):
        html = httpx.Response(200, text="<html>sign in</html>")
        monkeypatch.setattr(http_retry, "get", lambda *a, **k: html)
        radarr = RadarrClient(RADARR)

        kept, dropped, present = requests_mod._apply_arr_state(FakeTmdb(), list(_movies(1).values()), radarr, None)

        assert [m.tmdb_id for m in kept] == [1] and dropped == 0 and present == set()

    def test_an_address_that_cannot_be_parsed_fails_open(self):
        radarr = RadarrClient(ArrTarget("http://radarr:78x8", "key", 1, "/movies"))

        kept, dropped, present = requests_mod._apply_arr_state(FakeTmdb(), list(_movies(1).values()), radarr, None)

        assert [m.tmdb_id for m in kept] == [1] and dropped == 0 and present == set()

    def test_a_key_that_cannot_go_in_a_header_fails_open(self):
        radarr = RadarrClient(ArrTarget("http://radarr.test", "kéy", 1, "/movies"))

        kept, dropped, _ = requests_mod._apply_arr_state(FakeTmdb(), list(_movies(1).values()), radarr, None)

        assert [m.tmdb_id for m in kept] == [1] and dropped == 0


def test_a_show_excluded_in_sonarr_stays_out_of_a_run_that_lost_tmdb_for_a_moment(monkeypatch):
    """Nothing after this checks the exclusion list, so every show TMDB answers for again has to be matched."""

    class Blip(FakeTmdb):
        failures = 5

        def tvdb_id(self, tmdb_id, media_type):
            if self.failures:
                self.failures -= 1
                raise RuntimeError("TMDB API error HTTP 503")
            return tmdb_id + 1000

    sonarr = FakeArr(excluded={1000 + i for i in range(1, 9)})
    monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
    shows = {
        (i, MediaType.SHOW): MissingTitle(i, f"show {i}", MediaType.SHOW, 2020, rating=8.0, vote_count=900, demand=1)
        for i in range(1, 9)
    }

    report = _request_missing(_cfg(sonarr=SONARR, max_per_run=8), Blip(), shows, dry_run=False)

    assert {m.tmdb_id for m in report.queued if m.excluded} == {6, 7, 8}


def test_a_send_refused_by_the_real_guard_holds_that_title_on_the_next_run(request_env, monkeypatch):
    """The stored claim is read back by key, so both ends are run for real: a renamed key would stop
    the hold from applying."""

    class NoSeasons(FakeArr):
        def add_series(self, tvdb_id, **kw):
            self.series_calls.append((tvdb_id, kw["dry_run"]))
            return ("skipped_no_seasons", "no seasons yet", None)

    fake = NoSeasons()
    monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: fake)
    cfg = _cfg(sonarr=replace(SONARR, url="http://sonarr.test/"), sonarr_monitor="lastSeason", season_count=2)
    show = MissingTitle(1399, "a show", MediaType.SHOW, 2011, rating=9.0, vote_count=900, demand=2)
    demand = {(1399, MediaType.SHOW): show}
    guard = AutomaticRequestGuard(request_env.state.sessions)
    _request_missing(cfg, FakeTmdb({1399: 81189}), demand, dry_run=False, acquisition_guard=guard)
    with request_env.state.sessions() as session:
        refused = recently_refused_requests(session)

    report = _request_missing(cfg, FakeTmdb({1399: 81189}), demand, dry_run=False, recently_refused=refused)

    assert len(fake.series_calls) == 1
    assert report.outcomes == []
    assert [m.detail for m in report.queued] == ["refused when last sent, tried again in a week: no seasons yet"]
