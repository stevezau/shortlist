"""`PlexClient.library_moved`: whether a library changed since its section was read, from recorded answers."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import httpx
import pytest

from shortlist.engine.clients.plex_pms import PlexClient

FIXTURES = Path(__file__).parents[3] / "fixtures"


@pytest.fixture
def recorded() -> dict[str, ET.Element]:
    """The section before and after one title was swapped for another: only Plex's change count moved."""
    root = ET.fromstring((FIXTURES / "pms_sections_change_count.xml.txt").read_bytes())
    return {when: root.find(f"{when}/Directory") for when in ("before", "after")}


def moved(monkeypatch, read: ET.Element, now: str, *, status: int = 200, key: str = "1") -> bool:
    asked = []

    def get(url, **kwargs):
        asked.append((url, kwargs["headers"]))
        return httpx.Response(status, text=now, request=httpx.Request("GET", url))

    monkeypatch.setattr("shortlist.engine.clients.http_retry.get", get)
    plex = PlexClient.__new__(PlexClient)
    plex._server = SimpleNamespace(url=lambda path, includeToken: f"http://pms.test{path}")
    plex._token, plex._timeout = "token", 5
    answer = plex.library_moved(SimpleNamespace(key=key, title="Films", _data=read))
    assert asked == [("http://pms.test/library/sections", {"X-Plex-Token": "token"})]
    return answer


def answer(directory: ET.Element) -> str:
    return f"<MediaContainer>{ET.tostring(directory, encoding='unicode')}</MediaContainer>"


def test_a_library_that_was_left_alone_has_not_moved(monkeypatch, recorded):
    recorded["after"].set("contentChangedAt", recorded["before"].get("contentChangedAt"))  # a scan that found nothing
    assert recorded["after"].get("scannedAt") != recorded["before"].get("scannedAt")

    assert not moved(monkeypatch, recorded["before"], answer(recorded["after"]))


def test_a_swapped_title_moves_it(monkeypatch, recorded):
    assert moved(monkeypatch, recorded["before"], answer(recorded["after"]))


def test_a_newer_update_time_moves_it(monkeypatch, recorded):
    now = ET.fromstring(ET.tostring(recorded["before"]))
    now.set("updatedAt", "1798336999")

    assert moved(monkeypatch, recorded["before"], answer(now))


@pytest.mark.parametrize(
    ("now", "status"),
    [("<MediaContainer />", 200), ("not xml", 200), ("", 503)],
    ids=["the library is gone", "an answer that can't be read", "Plex is busy"],
)
def test_not_knowing_counts_as_moved(monkeypatch, recorded, now, status):
    assert moved(monkeypatch, recorded["before"], now, status=status)
