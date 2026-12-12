"""The owner's Discover watch state joins their finished titles, and nobody else's."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.engine.discover_watched import DiscoverWatched
from shortlist.engine.models import MediaType, RowSpec, UserType
from shortlist.engine.rows import RowPolicy

FILM = (10, MediaType.MOVIE)
FINISHED_SHOW = (20, MediaType.SHOW)
STARTED_SHOW = (30, MediaType.SHOW)

DISCOVER = DiscoverWatched(
    movies=frozenset({10}),
    shows={20: (23, 23), 30: (2, 23), 40: (1, 14)},
    checked=5,
)


def _policy(user_type: UserType, discover: DiscoverWatched = DISCOVER, *, watched_pct: float = 0.0) -> RowPolicy:
    ctx = MagicMock()
    ctx.discover_watched = discover
    return RowPolicy(
        ctx=ctx,
        user=MagicMock(history=[], user_type=user_type),
        cfg=MagicMock(watched_show_pct=0.8, watched_pct=watched_pct),
        specs=[],
        library_index={},
        report=MagicMock(trace={}),
        resolve=lambda item: None,
    )


def _finished(user_type: UserType, **kw) -> RowPolicy:
    policy = _policy(user_type, **kw)
    policy.load_watched_breakdown()
    policy.mark_finished_titles()
    return policy


class TestOwner:
    def test_a_row_at_zero_percent_drops_a_film_and_a_show_watched_on_discover(self):
        policy = _finished(UserType.OWNER)
        assert {FILM, FINISHED_SHOW} <= policy.zero_pct_exclusions()

    def test_a_row_at_zero_percent_drops_a_show_started_on_discover(self):
        """2 of 23 is not finished, but a 0% row leaves out every show that was started."""
        policy = _finished(UserType.OWNER)
        assert STARTED_SHOW not in policy.watched_titles
        assert STARTED_SHOW in policy.zero_pct_exclusions()

    def test_an_unstarted_only_row_drops_a_show_started_on_discover(self):
        policy = _finished(UserType.OWNER)
        spec = RowSpec(slug="fresh", name_template="Fresh", size=5, media="show", unstarted_only=True)
        assert {STARTED_SHOW, (40, MediaType.SHOW)} <= policy.pool_exclusions(spec)

    def test_above_zero_percent_the_watched_cap_counts_them_as_finished(self):
        policy = _finished(UserType.OWNER, watched_pct=0.5)
        assert {FILM, FINISHED_SHOW} <= policy.watched_titles

    def test_above_zero_percent_a_show_started_on_discover_is_not_finished(self):
        policy = _finished(UserType.OWNER, watched_pct=0.5)
        assert STARTED_SHOW not in policy.watched_titles
        assert (40, MediaType.SHOW) not in policy.watched_titles

    def test_nothing_reaches_history_or_the_seeds(self):
        policy = _finished(UserType.OWNER)
        assert policy.watched_movies == set()
        assert policy.watched_shows == {}
        assert policy.played_earlier == set()

    def test_the_trace_counts_what_was_checked_and_what_was_watched(self):
        policy = _finished(UserType.OWNER)
        assert policy.report.trace["discover_watched"] == {"checked": 5, "watched": 4}

    def test_an_empty_read_changes_nothing(self):
        policy = _finished(UserType.OWNER, discover=DiscoverWatched())
        assert policy.watched_titles == set()
        assert policy.zero_pct_exclusions() == set()
        assert "discover_watched" not in policy.report.trace


@pytest.mark.parametrize("user_type", [UserType.SHARED, UserType.MANAGED])
class TestEveryoneElse:
    """Shared and managed people collapse into one case: neither has Discover data read for them."""

    def test_their_finished_titles_ignore_the_owners_discover_state(self, user_type):
        policy = _finished(user_type)
        assert policy.watched_titles == set()
        assert policy.zero_pct_exclusions() == set()
        assert "discover_watched" not in policy.report.trace
