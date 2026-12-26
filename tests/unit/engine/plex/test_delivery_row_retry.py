"""Which ladder retries a row's Plex writes, and that its backoff leaves the write lock free."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

import pytest
from plexapi.exceptions import BadRequest, NotFound

from shortlist.engine.clients import plex_pms
from shortlist.engine.models import MediaType, UserRunReport
from shortlist.engine.plex.marker import row_marker
from shortlist.engine.rows import delivery as row_delivery
from tests.conftest import make_profile
from tests.unit.engine.plex.delivery_support import _section, deliver_rows, picks, plex_mock

OVERLOADED = BadRequest("(500) internal_server_error; http://pms/1")


@pytest.fixture
def row(mock_plex, monkeypatch):
    """One person's existing movie row, delivered through the real `set_items` under the row ladder.

    It holds "Movie 1" and two stale films; the picks are "Movie 1" and "Movie 2".
    """
    profile = make_profile()
    movies, shows = _section("Movies", "movie", 1), _section("TV Shows", "show", 2)
    collection = MagicMock(title="Old Name" + row_marker(profile.plex_account_id), ratingKey=77)
    collection.items.return_value = [MagicMock(title=f"Film {key}", ratingKey=key) for key in (1001, 1003, 1004)]
    plex = plex_mock(movies, shows)
    plex.find_owned_collections.side_effect = lambda section, label: [collection] if section is movies else []
    plex.fetch_items.return_value = ([MagicMock(ratingKey=1002)], [])
    plex.set_items.side_effect = mock_plex.set_items

    ctx = MagicMock(write_lock=threading.Lock())
    ctx.cancelled.return_value = False
    report = UserRunReport(username=profile.username, slug=profile.slug)
    held_during_backoff: list[bool] = []
    monkeypatch.setattr(plex_pms.time, "sleep", lambda _s: held_during_backoff.append(ctx.write_lock.locked()))

    def deliver(config):
        report.breakdown.clear()
        return row_delivery.deliver_with_retry(
            ctx,
            report,
            who=profile.username,
            row_slug="picks",
            libraries=1,
            deliver=lambda retry_state: deliver_rows(
                plex,
                profile,
                picks(media_type=MediaType.MOVIE),
                config,
                retry_state=retry_state,
                breakdown=report.breakdown,
            ),
        )

    return MagicMock(deliver=deliver, collection=collection, held=held_during_backoff, report=report)


def _removed(collection: MagicMock) -> list[int]:
    return sorted(c.args[0][0].ratingKey for c in collection.removeItems.call_args_list)


@pytest.mark.parametrize("write", ["addItems", "sortUpdate"])
def test_an_overloaded_write_is_tried_once_per_row_attempt_with_the_lock_free_between(row, engine_config, write):
    getattr(row.collection, write).side_effect = OVERLOADED

    with pytest.raises(BadRequest):
        row.deliver(engine_config)

    assert getattr(row.collection, write).call_count == 4, "one try per row attempt, not four inside each"
    assert row.held == [False, False, False]


def test_a_retried_row_does_not_send_a_removal_that_already_answered(row, engine_config):
    row.collection.sortUpdate.side_effect = [OVERLOADED, None]

    assert row.deliver(engine_config)

    assert _removed(row.collection) == [1003, 1004]
    assert row.held == [False]
    (entry,) = row.report.breakdown
    assert entry["removed"] == ["Film 1003", "Film 1004"], "the retry still reports the whole change"


def test_a_removal_plex_applied_before_failing_counts_as_done_on_the_row_retry(row, engine_config):
    failed_once: set[int] = set()

    def remove(batch):
        key = batch[0].ratingKey
        if key != 1003:
            return
        if key not in failed_once:
            failed_once.add(key)
            raise OVERLOADED
        raise NotFound("gone")

    row.collection.removeItems.side_effect = remove

    assert row.deliver(engine_config)

    assert _removed(row.collection).count(1003) == 2
    assert row.held == [False]
