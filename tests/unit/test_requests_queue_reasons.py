"""A title held back before anything was sent is a note in the inbox, not a failed send."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.engine.models import MediaType, MissingTitle, RequestConfig
from shortlist.engine.requests import QUEUE_REASON_PREFIXES, _request_one_seerr, _send_claims
from shortlist.server.services.run_persistence import _is_failure_detail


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
    assert outcome.detail.startswith(QUEUE_REASON_PREFIXES)
    assert not _is_failure_detail(outcome.detail)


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
    assert not _is_failure_detail(outcome.detail)
