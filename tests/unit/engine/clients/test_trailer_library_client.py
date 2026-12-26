"""Reading a trailer library's files, from responses recorded on a real server."""

from __future__ import annotations

import httpx
import respx

from shortlist.engine.clients.plex_pms import LibraryFile, PlexClient
from shortlist.engine.models import MediaType
from shortlist.server.services.trailers import files
from tests.unit.engine.clients.clients_support import FIXTURES

_URL = "http://pms:32400/library/sections/5/all"


def _serve(mock_plex: PlexClient, **by_type: str) -> None:
    mock_plex._server.url.return_value = _URL
    for number, name in by_type.items():
        body = (FIXTURES / f"pms_trailer_library_{name}.xml.txt").read_text()
        respx.get(_URL, params={"type": number.removeprefix("t")}).mock(return_value=httpx.Response(200, text=body))


@respx.mock
def test_a_film_is_read_with_its_file_and_the_title_plex_matched_it_to(mock_plex: PlexClient):
    _serve(mock_plex, t1="films")

    listed = mock_plex.library_files("5", MediaType.MOVIE)

    name = files.folder_name(MediaType.MOVIE, "Perfect Days", 2023, 976893)
    assert listed == [
        LibraryFile(f"/data/e2e-films/{files.file_in(MediaType.MOVIE, name)}", 976893, 45, ((1, 45),)),
    ]
    assert files.is_ours(MediaType.MOVIE, listed[0].file, "/data/e2e-films")


@respx.mock
def test_a_show_is_read_from_its_episode_and_matched_by_the_show(mock_plex: PlexClient):
    _serve(mock_plex, t2="shows", t4="episodes")

    listed = mock_plex.library_files("5", MediaType.SHOW)

    name = files.folder_name(MediaType.SHOW, "Severance", 2022, 95396)
    assert listed == [
        LibraryFile(f"/data/e2e-tv/{files.file_in(MediaType.SHOW, name)}", 95396, 46, ((2, 46), (3, 47), (4, 48))),
    ]
    assert files.is_ours(MediaType.SHOW, listed[0].file, "/data/e2e-tv")
