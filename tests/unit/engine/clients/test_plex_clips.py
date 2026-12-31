"""Reading clip items, folders and newest files, from responses recorded on a real server."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from unittest.mock import MagicMock

import httpx
import pytest
import respx
from plexapi.library import Path as PlexPath

from shortlist.engine.clients.plex_clips import LibraryFile, LibraryFolders, folder_below, parent_folder
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import MediaType
from tests.unit.engine.clients.clients_support import FIXTURES

_PMS = "http://pms:32400"
_CLIPS = "/data/.shortlist-clips"
_FILM = f"{_CLIPS}/films/Up (2009) {{tmdb-14160}} {{edition-Trailer}}/Up (2009) {{tmdb-14160}} {{edition-Trailer}}.mp4"


@pytest.fixture
def plex(mock_plex: PlexClient) -> PlexClient:
    mock_plex._server.url.side_effect = lambda path, includeToken=False: _PMS + path
    return mock_plex


def _body(name: str) -> str:
    return (FIXTURES / f"pms_{name}.xml.txt").read_text()


def _serve(path: str, name: str) -> respx.Route:
    return respx.get(url__startswith=_PMS + path).mock(return_value=httpx.Response(200, text=_body(name)))


@pytest.mark.parametrize(
    ("answer", "folders"),
    [
        ("folders", ["/data/Movies", "/data/Movies2", "/data/TV"]),
        ("hidden_folder", [f"{_CLIPS}/films", f"{_CLIPS}/tv"]),
        ("missing_folder", []),
    ],
)
def test_the_folders_in_a_folder_are_the_paths_plex_lists(plex, answer, folders):
    plex._server.browse.return_value = [
        PlexPath(MagicMock(), element) for element in ET.fromstring(_body(f"browse_{answer}"))
    ]

    assert plex.subfolders("/data") == folders
    plex._server.browse.assert_called_once_with("/data", includeFiles=False)


@respx.mock
def test_a_library_is_read_with_its_folders_and_agent(plex):
    _serve("/library/sections", "sections_folders")

    assert plex.library_folders(7) == LibraryFolders(
        "7", "tv.plex.agents.movie", (f"{_CLIPS}/films", "/data/Movies2"), False
    )
    assert plex.library_folders(99) is None


@respx.mock
def test_a_film_is_read_newest_first_with_its_file_and_the_title_plex_matched_it_to(plex):
    route = _serve("/library/sections/7/all", "clip_newest_films")

    listed = plex.files_added_since(7, MediaType.MOVIE, datetime(1999, 1, 1, tzinfo=UTC))

    assert listed == [LibraryFile(_FILM, 14160, 331, ((1, 331),))]
    assert dict(route.calls.last.request.url.params) == {"type": "1", "sort": "addedAt:desc", "includeGuids": "1"}


@respx.mock
def test_a_file_added_before_the_time_asked_about_is_left_out(plex):
    """A held-back clip is dated 2000, so it is only found by asking from before then."""
    _serve("/library/sections/7/all", "clip_newest_films")

    assert plex.files_added_since(7, MediaType.MOVIE, datetime(2001, 1, 1, tzinfo=UTC)) == []


@respx.mock
def test_a_show_is_read_from_its_episode_and_matched_by_the_show(plex):
    _serve("/library/sections/2/all", "clip_newest_episodes")
    _serve("/library/metadata/3,158,323", "clip_merged_item")

    listed = plex.files_added_since(2, MediaType.SHOW, datetime(1999, 1, 1, tzinfo=UTC))

    file = f"{_CLIPS}/tv/Andor (2022) {{tmdb-83867}}/Season 00/Andor (2022) - S00E00.Trailer.mp4"
    assert listed[-1] == LibraryFile(file, 83867, 323, ((2, 323), (3, 324), (4, 325)))
    assert [found.rating_key for found in listed] == [158, 3, 323]


@respx.mock
def test_an_item_holding_the_real_film_beside_the_clip_is_told_from_one_holding_only_the_clip(plex):
    respx.get(f"{_PMS}/library/metadata/331,323").mock(return_value=httpx.Response(200, text=_body("clip_merged_item")))
    respx.get(f"{_PMS}/library/metadata/331").mock(return_value=httpx.Response(200, text=_body("clip_item")))

    merged = plex.clip_items([331, 323])
    alone = plex.clip_items([331])[331]

    assert merged[331].files == (_FILM, "/data/Movies2/Up (2009)/Up (2009).mp4")
    assert (merged[323].episodes, merged[323].plays, merged[323].last_played) == (1, 2, 1798665080)
    assert plex.holds_real_title(merged[331])
    assert alone.files == (_FILM,) and not plex.holds_real_title(alone)


@respx.mock
def test_agregarrs_trailer_in_a_show_clips_episode_is_seen_beside_ours(plex):
    respx.get(f"{_PMS}/library/metadata/323").mock(return_value=httpx.Response(200, text=_body("clip_merged_item")))
    _serve("/library/metadata/323/allLeaves", "clip_shared_episode")

    show = plex.clip_items([323])[323]

    assert show.section_key == "2"
    assert plex.clip_files(show) == (
        f"{_CLIPS}/tv/Andor (2022) {{tmdb-83867}}/Season 00/Andor (2022) - S00E00.Trailer.mp4",
        "/data/TV/Andor (2022)/Season 00/Andor (2022) S00E00.Trailer.mp4",
    )


@respx.mock
def test_a_show_plex_has_just_dropped_has_no_files_and_any_other_failure_is_raised(plex):
    shows = respx.get(url__startswith=f"{_PMS}/library/metadata/")
    shows.mock(return_value=httpx.Response(404))
    assert plex.files_of(MediaType.SHOW, [158]) == []

    shows.mock(return_value=httpx.Response(403))
    with pytest.raises(httpx.HTTPStatusError):
        plex.files_of(MediaType.SHOW, [158])


@respx.mock
def test_items_plex_has_none_of_are_an_empty_answer(plex):
    respx.get(f"{_PMS}/library/metadata/5").mock(return_value=httpx.Response(404))

    assert plex.clip_items([5]) == {}


@pytest.mark.parametrize(
    ("path", "above", "below"),
    [
        ("/data/Movies", "/data", "/data/Movies/tv"),
        ("/data", "/", "/data/tv"),
        ("D:\\Films", "D:\\", "D:\\Films\\tv"),
        ("\\\\nas\\media\\Films", "\\\\nas\\media", "\\\\nas\\media\\Films\\tv"),
    ],
)
def test_folders_are_named_the_way_the_server_writes_paths(path, above, below):
    assert parent_folder(path) == above
    assert folder_below(path, "tv") == below
