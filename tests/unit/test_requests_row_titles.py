"""Which copy of a title a "Your requests" row keeps, what it is called, and the line under it."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from shortlist.engine.models import (
    ArrTarget,
    MediaType,
    RequestSources,
    RowSpec,
    SeerrTarget,
    UserProfile,
    UserType,
)
from shortlist.engine.requests_row import RequestedTitle, RequestLedger, build_requests_picks, collect_requests

SEERR = SeerrTarget(url="http://seerr.test", api_key="k")
ARR = ArrTarget(url="http://arr.test", api_key="k", quality_profile_id=0, root_folder="", tag="shortlist")
NOW = datetime(2026, 9, 28, tzinfo=UTC)
SPEC = RowSpec(slug="asked", name_template="You asked for", size=20, requests_row=True)
PERSON = UserProfile(username="person1", plex_account_id=100001, user_type=UserType.SHARED, slug="person1")


def _request(tmdb_id: int = 7, *, kind: str = "movie", status: int = 5, season: str = "", **media) -> dict:
    row = {
        "status": status,
        "type": kind,
        "createdAt": "2026-09-01T00:00:00.000Z",
        "requestedBy": {"id": 11, "plexId": PERSON.plex_account_id},
        "media": {"tmdbId": tmdb_id, "status": 5, "mediaAddedAt": "2026-09-02T00:00:00.000Z", **media},
    }
    if season:
        row["seasons"] = [{"status": status, "updatedAt": season}]
    return row


def _seerr(requests: list[dict]) -> MagicMock:
    client = MagicMock()
    client.user_identities.return_value = {11: {"created_at": None, "plex_id": PERSON.plex_account_id}}
    client.requests.return_value = requests
    client.arr_settings.return_value = {"radarr": [], "sonarr": []}
    client.media_dates.return_value = {}
    return client


def _radarr(items: list[dict], tags: dict[int, str] | None = None) -> MagicMock:
    client = MagicMock()
    client.app_name = "Radarr"
    client.tags.return_value = tags if tags is not None else {1: "11-person1"}
    client.movies.return_value = items
    return client


def _item(tmdb_id: object, title: str = "Alpha", tags: object = (1,)) -> dict:
    return {
        "tmdbId": tmdb_id,
        "title": title,
        "tags": list(tags) if isinstance(tags, tuple) else tags,
        "added": "2026-09-01T00:00:00Z",
        "hasFile": True,
    }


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
            radarr=_radarr([_item(7, "Alpha", tags=())]),
        )

        assert [t.title for t in ledger.titles] == ["Alpha"]

    def test_the_trace_names_every_title_from_plex_or_tmdb(self):
        ledger = RequestLedger(titles=[_wanted(1), _wanted(2)], complete=True)
        policy = _policy({"1": {1: 11}})
        policy.ctx.tmdb.details.return_value = {"title": "From TMDB"}

        build_requests_picks(policy, SPEC, [_section()], 20, ledger, now=NOW)

        rows = policy.report.trace["selection"][0]["requests"]
        assert {r["tmdb_id"]: r["title"] for r in rows} == {1: "Plex 11", 2: "From TMDB"}
        policy.ctx.tmdb.details.assert_called_once_with(2, MediaType.MOVIE)

    def test_a_failed_name_lookup_does_not_lose_the_row(self):
        ledger = RequestLedger(titles=[_wanted(1), _wanted(2)], complete=True)
        policy = _policy({"1": {1: 11}})
        policy.ctx.tmdb.details.side_effect = RuntimeError("TMDB API error HTTP 503")

        picks = build_requests_picks(policy, SPEC, [_section()], 20, ledger, now=NOW)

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

        picks = build_requests_picks(_policy({"1": {1: 11}}), SPEC, [_section()], 20, ledger, now=NOW)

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


def _policy(section_index: dict) -> MagicMock:
    policy = MagicMock()
    policy.user = PERSON
    policy.ctx.section_index = section_index
    policy.ctx.plex.fetch_items.side_effect = lambda keys: (
        [MagicMock(ratingKey=k, title=f"Plex {k}", year=2020) for k in keys],
        [],
    )
    policy.watched_movies = set()
    policy.watched_shows = {}
    policy.visible.return_value = None
    policy.report.trace = {}
    return policy


def _section() -> MagicMock:
    section = MagicMock()
    section.key = "1"
    section.type = "movie"
    section.title = "Movies"
    return section
