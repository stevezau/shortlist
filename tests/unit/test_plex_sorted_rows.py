"""Rows Plex sorts: the sort map, and how a smart id-list row reads and is written."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import unquote

import pytest

from shortlist.engine.clients import plex_pms
from shortlist.engine.clients.plex_pms import PlexClient, is_smart, smart_row_sort
from shortlist.engine.models import PLEX_SORTS, RowSpec, plex_sort
from tests.unit.clients_support import FIXTURES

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
        from loguru import logger

        lines: list[str] = []
        sink = logger.add(lambda m: lines.append(str(m)), level="WARNING")
        try:
            plex_sort(_spec(sorted_by="plex", pick_order="best"))
        finally:
            logger.remove(sink)

        assert any("gems" in line and "best" in line for line in lines), lines

    @pytest.mark.parametrize("order", ["best", "rating"])
    def test_a_shortlist_row_logs_nothing_about_its_order(self, order):
        from loguru import logger

        lines: list[str] = []
        sink = logger.add(lambda m: lines.append(str(m)), level="WARNING")
        try:
            plex_sort(_spec(pick_order=order))
        finally:
            logger.remove(sink)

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
        client = PlexClient.__new__(PlexClient)
        server = MagicMock(machineIdentifier=machine_id)
        client._server = server
        client._collections_cache = {}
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
        client = PlexClient.__new__(PlexClient)
        server = MagicMock()
        client._server = server
        client._collections_cache = {}
        return client, server

    def _collection(self, server: MagicMock) -> SimpleNamespace:
        return SimpleNamespace(
            ratingKey=720591, key="/library/collections/720591", title="Row", content=self.content, _server=server
        )

    def test_set_smart_items_puts_the_rule_to_the_collections_items_endpoint(self):
        client, server = self._client()

        client.set_smart_items(self._collection(server), [720516, 720474], "originallyAvailableAt:desc")

        call = server.query.call_args
        uri = "server://MACHINE_ID/com.plexapp.plugins.library/library/sections/1/all?type=1&id=720516,720474"
        assert call.args[0].startswith("/library/collections/720591/items?uri=")
        assert unquote(call.args[0].split("uri=", 1)[1]) == uri + "&sort=originallyAvailableAt:desc"
        assert call.kwargs["method"] is server._session.put

    def test_set_smart_items_retries_an_overloaded_pms(self, monkeypatch):
        client, server = self._client()
        monkeypatch.setattr(plex_pms.time, "sleep", lambda _s: None)
        server.query.side_effect = [plex_pms.requests.exceptions.ReadTimeout("slow"), None]

        client.set_smart_items(self._collection(server), [1], "random")

        assert server.query.call_count == 2
