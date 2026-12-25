"""A Tautulli-free play history client over a recorded response."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from shortlist.engine.clients.plex_pms import PlexClient

FIXTURE = (Path(__file__).resolve().parents[1] / "fixtures" / "pms_play_history.xml.txt").read_text()


@pytest.fixture
def client():
    with patch("shortlist.engine.clients.plex_pms.PlexServer"):
        c = PlexClient("http://pms:32400", "tok")
    c._server.url = lambda path, includeToken=True: f"http://pms:32400{path}"
    return c


def _response(text: str = FIXTURE) -> MagicMock:
    r = MagicMock()
    r.text = text
    r.status_code = 200
    return r
