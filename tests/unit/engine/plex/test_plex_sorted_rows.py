"""Rows Plex sorts: the sort map, and how a smart id-list row reads and is written."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import unquote
from xml.etree import ElementTree

import pytest
import requests

from shortlist.engine.clients import plex_http, plex_pms
from shortlist.engine.clients.plex_pms import PlexClient, is_smart, smart_row_sort
from shortlist.engine.models import PLEX_SORTS, RowSpec, plex_sort
from tests.log_support import captured_messages
from tests.plex_doubles import plex_client
from tests.unit.engine.clients.clients_support import FIXTURES

RECORDED = json.loads((FIXTURES / "pms_smart_id_list_row.json").read_text())


def _spec(**kw) -> RowSpec:
    return RowSpec(slug="gems", name_template="Gems", size=5, **kw)


class TestPlexSort:
    def test_the_three_orders_plex_can_apply(self):
        assert PLEX_SORTS == {
            "rating": "audienceRating:desc",
            "newest": "originallyAvailableAt:desc",
            "shuffle": "random",
        }

    @pytest.mark.parametrize(("order", "expected"), PLEX_SORTS.items())
    def test_a_plex_row_maps_its_order(self, order, expected):
        assert plex_sort(_spec(sorted_by="plex", pick_order=order)) == expected

    @pytest.mark.parametrize("order", ["best", "new_first", "rotate", "watchlist"])
    def test_an_order_plex_cannot_apply_falls_back_to_shortlist_sorting(self, order):
        assert plex_sort(_spec(sorted_by="plex", pick_order=order)) is None

    def test_an_order_plex_cannot_apply_is_logged_with_the_row_and_the_order(self):

        with captured_messages() as lines:
            plex_sort(_spec(sorted_by="plex", pick_order="best"))

        assert any("gems" in line and "best" in line for line in lines), lines

    @pytest.mark.parametrize("order", ["best", "rating"])
    def test_a_shortlist_row_logs_nothing_about_its_order(self, order):

        with captured_messages() as lines:
            plex_sort(_spec(pick_order=order))

        assert lines == []

    @pytest.mark.parametrize("order", ["best", "rating", "newest", "shuffle"])
    def test_a_shortlist_row_is_never_sorted_by_plex(self, order):
        assert plex_sort(_spec(pick_order=order)) is None

    def test_shortlist_sorts_by_default(self):
        assert _spec().sorted_by == "shortlist"


class TestRecordedSmartRow:
    created = RECORDED["create"]["created"]

    def test_a_smart_row_reads_as_smart(self):
        assert is_smart(SimpleNamespace(smart=True)) is True
        assert is_smart(SimpleNamespace(smart=False)) is False

    def test_a_collection_that_does_not_say_it_is_smart_is_not(self):
        assert is_smart(MagicMock()) is False

    def test_the_sort_is_read_from_the_recorded_content(self):
        assert smart_row_sort(SimpleNamespace(content=self.created["content"])) == "audienceRating:desc"
        replaced = RECORDED["replace_items"]["after"]["content"]
        assert smart_row_sort(SimpleNamespace(content=replaced)) == "originallyAvailableAt:desc"

    @pytest.mark.parametrize("content", [None, "", "server://M/com.plexapp.plugins.library/library/sections/1/all"])
    def test_a_rule_without_a_sort_reads_as_none(self, content):
        assert smart_row_sort(SimpleNamespace(content=content)) is None

    @staticmethod
    def _created_uri(monkeypatch, machine_id: str, section, keys: list[int], sort: str) -> str:
        monkeypatch.setattr(plex_pms, "Collection", MagicMock())
        server = MagicMock(machineIdentifier=machine_id)
        client = plex_client(server)
        client.create_smart_collection(section, "Row", keys, sort)
        return unquote(server.query.call_args.args[0].split("uri=", 1)[1].split("&type=", 1)[0])

    def test_the_uri_is_the_recorded_one(self, monkeypatch):
        section = SimpleNamespace(type="movie", key="1")
        keys = [720588, 720585, 720529, 720528, 720516, 720474]

        uri = self._created_uri(monkeypatch, "MACHINE_ID", section, keys, "audienceRating:desc")

        assert uri == self.created["content"]

    def test_a_show_library_asks_for_type_two(self, monkeypatch):
        section = SimpleNamespace(type="show", key="2")

        uri = self._created_uri(monkeypatch, "M", section, [5, 6], "random")

        assert uri == "server://M/com.plexapp.plugins.library/library/sections/2/all?type=2&id=5,6&sort=random"


class TestSmartWrites:
    content = RECORDED["create"]["created"]["content"]

    def _client(self) -> tuple[PlexClient, MagicMock]:
        server = MagicMock()
        client = plex_client(server)
        return client, server

    def _collection(self, server: MagicMock) -> SimpleNamespace:
        return SimpleNamespace(
            ratingKey=720591, key="/library/collections/720591", title="Row", content=self.content, _server=server
        )

    def test_set_smart_items_puts_the_rule_to_the_collections_items_endpoint(self):
        client, server = self._client()

        client.set_smart_items(self._collection(server), [720516, 720474], "originallyAvailableAt:desc", attempts=4)

        call = server.query.call_args
        uri = "server://MACHINE_ID/com.plexapp.plugins.library/library/sections/1/all?type=1&id=720516,720474"
        assert call.args[0].startswith("/library/collections/720591/items?uri=")
        assert unquote(call.args[0].split("uri=", 1)[1]) == uri + "&sort=originallyAvailableAt:desc"
        assert call.kwargs["method"] == client._http.put

    def test_set_smart_items_retries_an_overloaded_pms(self, monkeypatch):
        client, server = self._client()
        monkeypatch.setattr(plex_http.time, "sleep", lambda _s: None)
        server.query.side_effect = [requests.exceptions.ReadTimeout("slow"), None]

        client.set_smart_items(self._collection(server), [1], "random", attempts=4)

        assert server.query.call_count == 2


class TestRecordedHideWatchedRows:
    """A real PMS with a watched filter in the rule: tests/fixtures/pms_smart_hide_watched_*.xml.txt."""

    @staticmethod
    def _collection(name: str) -> SimpleNamespace:
        directory = ElementTree.fromstring((FIXTURES / f"pms_smart_hide_watched_{name}.xml.txt").read_bytes())[0]
        return SimpleNamespace(
            smart=True, content=directory.get("content"), childCount=int(directory.get("childCount"))
        )

    @pytest.mark.parametrize(
        ("name", "media_type", "ids", "sort"),
        [("collection", 1, [2, 3, 4, 1], "titleSort"), ("shows_collection", 2, [5, 8], "titleSort")],
    )
    def test_the_rule_we_build_is_the_rule_the_server_echoes(self, name, media_type, ids, sort):
        recorded = self._collection(name)
        base = recorded.content.split("?", 1)[0]

        assert plex_pms._smart_rule_uri(base, media_type, ids, sort, hide_watched=True) == recorded.content
        assert plex_pms.smart_row_hides_watched(recorded) is True

    def test_the_children_lose_the_watched_film_while_the_members_stay_four(self):
        def listed(name: str) -> list[int]:
            root = ElementTree.fromstring((FIXTURES / f"pms_smart_hide_watched_{name}.xml.txt").read_bytes())
            return [int(video.get("ratingKey")) for video in root]

        recorded = self._collection("collection")
        client = MagicMock()
        client.fetch_items.side_effect = lambda keys: (keys, [])

        members, gone = plex_pms.row_members(client, recorded)

        assert (listed("before"), listed("after")) == ([2, 3, 4, 1], [3, 4, 1])
        assert (members, gone, recorded.childCount) == ([2, 3, 4, 1], [], 4)
