"""Stand-ins for the reader's Plex: recorded listings, a library that holds them, and a client."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from xml.etree import ElementTree as ET

FIXTURES = Path(__file__).parents[3] / "fixtures"


def listing(name: str) -> list:
    root = ET.fromstring((FIXTURES / f"pms_library_listing_{name}.xml.txt").read_bytes())
    return [SimpleNamespace(_data=element) for element in root]


def section(items: list, *, key: str = "1", kind: str = "movie") -> MagicMock:
    made = MagicMock(key=key, type=kind, title="Films")
    made.all.return_value = items
    return made


def plex_client(signature: str | None = "4:100", trailers: frozenset[int] = frozenset()) -> MagicMock:
    plex = MagicMock()
    plex.section_signature.return_value = signature
    plex.placeholder_keys.return_value = trailers
    plex.stand_in_keys.return_value = trailers or frozenset()
    plex.library_moved.return_value = False
    return plex
