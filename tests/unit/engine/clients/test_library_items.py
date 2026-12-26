from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

from shortlist.engine.clients.plex_pms import PlexClient

FIXTURE = Path(__file__).parents[3] / "fixtures" / "pms_library_items_by_id.xml.txt"


def test_a_by_id_read_asks_for_the_ids_and_drops_nothing_plex_returned(mock_plex: PlexClient):
    answer = [SimpleNamespace(_data=element) for element in ET.fromstring(FIXTURE.read_bytes())]
    mock_plex._server.fetchItems.return_value = answer

    items = mock_plex.library_items(SimpleNamespace(key=1, type="movie"), [1, 2, 99999])

    mock_plex._server.fetchItems.assert_called_once_with("/library/sections/1/all?type=1&includeGuids=1&id=1,2,99999")
    assert [item._data.get("ratingKey") for item in items] == ["1", "2"]


def test_many_ids_are_read_a_hundred_at_a_time(mock_plex: PlexClient):
    mock_plex._server.fetchItems.return_value = []

    assert mock_plex.library_items(SimpleNamespace(key=2, type="show"), list(range(1, 202))) == []

    paths = [call.args[0] for call in mock_plex._server.fetchItems.call_args_list]
    assert [path.count(",") + 1 for path in paths] == [100, 100, 1]
    assert all(path.startswith("/library/sections/2/all?type=2&") for path in paths)


def test_the_signature_moves_when_only_the_contents_did(mock_plex: PlexClient):
    def signature(changed: str) -> str | None:
        data = ET.Element("Directory", {"contentChangedAt": changed})
        return mock_plex.section_signature(SimpleNamespace(totalSize=3, updatedAt=999, _data=data))

    assert signature("100") == "3:999:100"
    assert signature("101") != signature("100")
