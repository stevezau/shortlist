"""Watch-state writes made as another account, when the server does not answer cleanly.

A scrobble adds one play each time, so it is the one write that must never be re-sent on an unknown outcome.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.plex_pms import PlexClient

SCROBBLE = "http://pms:32400/:/scrobble"
UNSCROBBLE = "http://pms:32400/:/unscrobble"


@pytest.fixture(autouse=True)
def _no_backoff(monkeypatch):
    monkeypatch.setattr(http_retry.time, "sleep", lambda _s: None)


@pytest.mark.parametrize(
    "outcome", [httpx.ReadTimeout("slow"), httpx.Response(500)], ids=["read-timeout", "server-error"]
)
@respx.mock
def test_a_scrobble_that_may_have_applied_is_sent_once(mock_plex: PlexClient, outcome):
    mock_plex._server.url.return_value = SCROBBLE
    route = respx.get(SCROBBLE).mock(side_effect=[outcome, httpx.Response(200)])

    with pytest.raises(httpx.HTTPError):
        mock_plex.scrobble_as(4242, "TARGET-TOKEN")

    assert route.call_count == 1


@pytest.mark.parametrize(
    "outcome", [httpx.ConnectError("refused"), httpx.Response(429)], ids=["never-sent", "rate-limited"]
)
@respx.mock
def test_a_scrobble_that_certainly_did_not_apply_is_retried(mock_plex: PlexClient, outcome):
    mock_plex._server.url.return_value = SCROBBLE
    route = respx.get(SCROBBLE).mock(side_effect=[outcome, httpx.Response(200)])

    assert mock_plex.scrobble_as(4242, "TARGET-TOKEN") is True
    assert route.call_count == 2


@respx.mock
def test_an_unscrobble_is_safe_to_repeat_so_a_timeout_is_retried(mock_plex: PlexClient):
    mock_plex._server.url.return_value = UNSCROBBLE
    route = respx.get(UNSCROBBLE).mock(side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200)])

    assert mock_plex.unscrobble_as(4242, "TARGET-TOKEN") is True
    assert route.call_count == 2


@respx.mock
def test_a_dry_run_scrobble_sends_nothing(mock_plex: PlexClient):
    mock_plex._server.url.return_value = SCROBBLE
    route = respx.get(SCROBBLE)

    assert mock_plex.scrobble_as(4242, "TARGET-TOKEN", dry_run=True) is True
    assert not route.called
