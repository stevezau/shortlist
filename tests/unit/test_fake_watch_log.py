"""The fake PMS's watch dates and play log, held to the shapes recorded from a real server."""

from __future__ import annotations

from pathlib import Path
from xml.etree import ElementTree

from fastapi.testclient import TestClient

from shortlist.engine.clients.plex_pms import PlexClient
from tests.fakes.fake_plex import FakeHistoryEntry, FakeMovie, FakePlexState, make_fake_plex, seed_state

_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
#: Recorded on a play-log row and read by nothing: artwork, and the device that played it.
_UNSERVED = {"thumb", "parentThumb", "grandparentThumb", "grandparentArt", "deviceID"}
_WHEN = 1_752_200_000


def _log(state: FakePlexState, **params) -> list[ElementTree.Element]:
    response = TestClient(make_fake_plex(state)).get("/status/sessions/history/all", params=params)
    return list(ElementTree.fromstring(response.text))


def _plays(*rating_keys: int) -> FakePlexState:
    state = seed_state()
    state.history = [
        FakeHistoryEntry(account_id=201, rating_key=k, viewed_at=_WHEN + i) for i, k in enumerate(rating_keys)
    ]
    return state


def _recorded(kind: str) -> set[str]:
    root = ElementTree.parse(_FIXTURES / "pms_play_history.xml.txt").getroot()
    return {name for el in root if el.get("type") == kind for name in el.attrib}


def test_a_play_log_row_carries_the_recorded_attributes() -> None:
    by_type = {el.get("type"): el for el in _log(_plays(101, 301))}

    for kind in ("movie", "episode"):
        assert set(by_type[kind].attrib) == _recorded(kind) - _UNSERVED, kind


def test_a_tv_play_names_its_show_the_way_the_engine_reads_it() -> None:
    state = _plays(301)
    state.shows[9301] = FakeMovie(
        rating_key=9301, title="Pilot", year=2001, added_at=_WHEN, tmdb_id=0, audience_rating=7.0,
        media_type="episode", grandparent_rating_key=302, parent_index=1, index=1,
    )  # fmt: skip
    state.history.append(FakeHistoryEntry(account_id=201, rating_key=9301, viewed_at=_WHEN - 1))

    events = [PlexClient._play_event(el) for el in _log(state)]

    assert [event.show_rating_key for event in events] == [301, 302]


def test_a_play_keeps_its_history_key_when_a_newer_one_is_logged() -> None:
    state = _plays(101, 102)
    first = {el.get("ratingKey"): el.get("historyKey") for el in _log(state)}

    state.history.append(FakeHistoryEntry(account_id=201, rating_key=103, viewed_at=_WHEN + 100))
    second = {el.get("ratingKey"): el.get("historyKey") for el in _log(state)}

    assert {key: second[key] for key in first} == first
    assert len(set(second.values())) == 3


def test_the_play_log_honours_viewedAt() -> None:
    rows = _log(_plays(101, 102, 103), **{"viewedAt>": _WHEN + 1})

    assert [el.get("ratingKey") for el in rows] == ["103", "102"]


def _part_watched_films(state: FakePlexState) -> dict[str, ElementTree.Element]:
    response = TestClient(make_fake_plex(state)).get(
        f"/library/sections/{state.section_id}/all",
        params={"viewOffset>": 0},
        headers={"X-Plex-Token": state.owner_token},
    )
    return {el.get("ratingKey"): el for el in ElementTree.fromstring(response.text)}


def test_a_part_watched_title_is_dated_by_when_it_was_played() -> None:
    state = seed_state()
    state.set_progress(state.owner_pms_account_id, 101, 60_000)

    row = _part_watched_films(state)["101"]

    assert row.get("viewCount") is None
    assert int(row.get("lastViewedAt")) > state.movies[101].added_at
    assert row.get("addedAt") == str(state.movies[101].added_at)
