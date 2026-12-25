"""`PlexClient(follow_redirects=False)` is what keeps a permitted address from bouncing a fetch onto a blocked one."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients import plex_pms


@pytest.mark.parametrize("follow_redirects", [True, False])
def test_every_request_of_a_client_told_not_to_follow_redirects_says_so(monkeypatch, follow_redirects: bool):
    session = MagicMock()
    send = session.request
    monkeypatch.setattr(plex_pms, "_retrying_session", lambda: session)
    monkeypatch.setattr(plex_pms, "PlexServer", MagicMock())

    plex_pms.PlexClient("http://pms:32400", "token", follow_redirects=follow_redirects)
    # As plexapi and `requests` call it: the caller asking to follow must not win.
    session.request("GET", "http://pms:32400/identity", allow_redirects=True)

    send.assert_called_once_with("GET", "http://pms:32400/identity", allow_redirects=follow_redirects)
