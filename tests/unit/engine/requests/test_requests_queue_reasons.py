"""A title held back before anything was sent is a note in the inbox, not a failed send."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients.seerr import SeerrError, SeerrNotSentError, SeerrRefusedError
from shortlist.engine.models import MediaType, MissingTitle, RequestConfig
from shortlist.engine.requests.missing import _request_one_seerr, _send_claims


def _show() -> MissingTitle:
    return MissingTitle(
        tmdb_id=5, title="A Show", media_type=MediaType.SHOW, year=2024, rating=8.0, vote_count=500, demand=1
    )


def _tmdb(*, tvdb: object = 900, details: object = None) -> MagicMock:
    tmdb = MagicMock()
    tmdb.tvdb_id.side_effect = [tvdb]
    tmdb.details.side_effect = [details if details is not None else {"seasons": []}]
    return tmdb


@pytest.mark.parametrize(
    "tmdb,monitor",
    [
        pytest.param(_tmdb(tvdb=RuntimeError("down")), "all", id="tvdb-lookup-failed"),
        pytest.param(_tmdb(details=RuntimeError("down")), "firstSeason", id="season-list-unreadable"),
        pytest.param(_tmdb(), "pilot", id="mode-overseerr-cannot-take"),
        pytest.param(_tmdb(), "firstSeason", id="no-seasons-yet"),
    ],
)
def test_a_send_held_back_before_the_post_reads_as_a_note(tmdb, monitor):
    seerr = MagicMock()

    outcome = _request_one_seerr(_show(), seerr, tmdb, dry_run=False, monitor=monitor)

    seerr.request_title.assert_not_called()
    assert outcome.status.startswith("skipped_")
    assert not outcome.send_failed


def test_a_title_that_could_not_be_claimed_reads_as_a_note():
    guard = MagicMock(side_effect=RuntimeError("database is locked"))

    (outcome,) = _send_claims(
        [("row", _show())],
        {"row": RequestConfig(target="overseerr")},
        _tmdb(),
        dry_run=False,
        min_write_interval=0.0,
        acquisition_guard=guard,
    )

    assert outcome.status == "skipped_not_sent"
    assert not outcome.send_failed


@pytest.mark.parametrize("error", [SeerrNotSentError, SeerrRefusedError, SeerrError])
def test_a_send_the_app_failed_reads_as_a_failed_send(error):
    """Including one that never reached it: "couldn't connect" is what the owner has to fix."""
    seerr = MagicMock()
    seerr.request_title.side_effect = error("Overseerr said no")

    outcome = _request_one_seerr(_show(), seerr, _tmdb(), dry_run=False, monitor="all")

    assert outcome.send_failed
