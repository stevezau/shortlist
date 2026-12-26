"""The play log of an account that had just been scrobbled 31 times during the write probe, as one server
recorded it: empty. The file records what that server did; it cannot show that a later PMS still does it.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from tests.unit.engine.clients.play_history_support import _response, client

__all__ = ["client"]

RECORDED = (Path(__file__).resolve().parents[3] / "fixtures" / "pms_history_after_scrobble_empty.xml.txt").read_text()


def test_an_empty_log_reads_as_no_plays(client):

    with patch("shortlist.engine.clients.plex_pms.http_retry.get", return_value=_response(RECORDED)):
        assert client.play_history() == []
