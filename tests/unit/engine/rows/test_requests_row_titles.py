"""Which copy of a title a "Your requests" row keeps, what it is called, and the line under it."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from shortlist.engine.models import (
    MediaType,
    RequestSources,
    RowSpec,
)
from shortlist.engine.rows.requested import RequestedTitle, RequestLedger, build_requests_picks, collect_requests
from tests.unit.engine.rows.ledger_rows_support import ledger_policy, library_section
from tests.unit.engine.rows.requests_row_support import ARR, PERSON, SEERR, _item, _person_radarr, _request, _seerr

NOW = datetime(2026, 9, 28, tzinfo=UTC)
SPEC = RowSpec(slug="asked", name_template="You asked for", size=20, requests_row=True)


class TestTwoRequestsForOneTitle:
    """Overseerr lists newest first, so the newer, unfinished request must not hide the one that landed."""

    LANDED = _request(kind="tv", status=5, season="2026-09-10T00:00:00.000Z")
    WAITING = _request(kind="tv", status=2, season="2026-09-20T00:00:00.000Z")

    @pytest.mark.parametrize("rows", [[LANDED, WAITING], [WAITING, LANDED]], ids=["landed-first", "waiting-first"])
    def test_the_landed_season_wins(self, rows):
        ledger = collect_requests(RequestSources(overseerr=SEERR), [PERSON], seerr=_seerr(rows))

        (title,) = ledger.titles
        assert title.seasons_landed and title.on_disk
        assert title.landed_at == datetime(2026, 9, 10, tzinfo=UTC)

    @pytest.mark.parametrize("flip", [False, True])
    def test_an_available_standard_copy_beats_a_waiting_4k_one(self, flip):
        rows = [dict(_request(status=2, status4k=3), is4k=True), _request(status=2)]

        ledger = collect_requests(RequestSources(overseerr=SEERR), [PERSON], seerr=_seerr(rows[::-1] if flip else rows))

        assert [t.on_disk for t in ledger.titles] == [True]

    @pytest.mark.parametrize("flip", [False, True])
    def test_between_two_ready_copies_the_later_arrival_wins(self, flip):
        rows = [
            _request(kind="tv", season="2026-09-10T00:00:00.000Z"),
            _request(kind="tv", season="2026-09-20T00:00:00.000Z"),
        ]

        ledger = collect_requests(RequestSources(overseerr=SEERR), [PERSON], seerr=_seerr(rows[::-1] if flip else rows))

        assert [t.landed_at for t in ledger.titles] == [datetime(2026, 9, 20, tzinfo=UTC)]


class TestTitleNames:
    def test_an_overseerr_request_takes_its_name_from_the_arr_library(self):
        """Overseerr's request list carries no title; the Radarr dump already read does, tagged or not."""
        ledger = collect_requests(
            RequestSources(overseerr=SEERR, radarr=ARR),
            [PERSON],
            seerr=_seerr([_request(7)]),
            radarr=_person_radarr([_item(7, "Alpha", tags=())]),
        )

        assert [t.title for t in ledger.titles] == ["Alpha"]

    def test_the_trace_names_every_title_from_plex_or_tmdb(self):
        ledger = RequestLedger(titles=[_wanted(1), _wanted(2)], complete=True)
        policy = ledger_policy({"1": {1: 11}})
        policy.ctx.tmdb.details.return_value = {"title": "From TMDB"}

        build_requests_picks(policy, SPEC, [library_section()], 20, ledger, now=NOW)

        rows = policy.report.trace["selection"][0]["requests"]
        assert {r["tmdb_id"]: r["title"] for r in rows} == {1: "t11", 2: "From TMDB"}
        policy.ctx.tmdb.details.assert_called_once_with(2, MediaType.MOVIE)

    def test_a_failed_name_lookup_does_not_lose_the_row(self):
        ledger = RequestLedger(titles=[_wanted(1), _wanted(2)], complete=True)
        policy = ledger_policy({"1": {1: 11}})
        policy.ctx.tmdb.details.side_effect = RuntimeError("TMDB API error HTTP 503")

        picks = build_requests_picks(policy, SPEC, [library_section()], 20, ledger, now=NOW)

        assert [p.tmdb_id for p in picks["1"]] == [1]


@pytest.fixture
def sydney(monkeypatch):
    monkeypatch.setenv("TZ", "Australia/Sydney")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


class TestTheAskedOnLine:
    @pytest.mark.usefixtures("sydney")
    @pytest.mark.parametrize(
        ("asked", "line"),
        [
            (datetime(2026, 9, 3, 20, tzinfo=UTC), "You asked for this on 4 Sep"),
            (datetime(2025, 9, 3, 1, tzinfo=UTC), "You asked for this on 3 Sep 2025"),
        ],
        ids=["local-day", "earlier-year"],
    )
    def test_it_gives_the_servers_local_day_and_an_earlier_year(self, asked, line):
        ledger = RequestLedger(titles=[_wanted(1, requested_at=asked)], complete=True)

        picks = build_requests_picks(ledger_policy({"1": {1: 11}}), SPEC, [library_section()], 20, ledger, now=NOW)

        assert [p.reason for p in picks["1"]] == [line]


def _wanted(tmdb_id: int, *, requested_at: datetime = NOW) -> RequestedTitle:
    return RequestedTitle(
        tmdb_id=tmdb_id,
        media_type=MediaType.MOVIE,
        plex_account_id=PERSON.plex_account_id,
        requested_at=requested_at,
        landed_at=NOW,
        on_disk=True,
        seasons_landed=True,
        found_in=("overseerr",),
    )
