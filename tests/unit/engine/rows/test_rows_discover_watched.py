"""The owner's Discover watch state joins their finished titles, and nobody else's."""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
import respx

from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.engine.models import MediaType, RowSpec, UserType
from shortlist.engine.rows.pools import RowPolicy
from shortlist.engine.watching.discover_watched import DiscoverWatched, read_discover_watched

FILM = (10, MediaType.MOVIE)
FINISHED_SHOW = (20, MediaType.SHOW)
STARTED_SHOW = (30, MediaType.SHOW)

DISCOVER = DiscoverWatched(
    movies=frozenset({10}),
    shows={20: (23, 23), 30: (2, 23), 40: (1, 14)},
    checked=5,
    answered=5,
    matched=4,
)


def _policy(
    user_type: UserType, discover: DiscoverWatched = DISCOVER, *, watched_pct: float = 0.0, ctx: MagicMock | None = None
) -> RowPolicy:
    if ctx is None:
        ctx = MagicMock()
        ctx.discover_watched = discover
    return RowPolicy(
        ctx=ctx,
        user=MagicMock(history=[], user_type=user_type),
        cfg=MagicMock(watched_pct=watched_pct),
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
        assert policy.user.history == []
        assert policy.seeds_for(RowSpec(slug="picked", name_template="Picked", size=5)) == []

    def test_the_trace_counts_what_was_checked_answered_matched_and_watched(self):
        policy = _finished(UserType.OWNER)
        assert policy.report.trace["discover_watched"] == {"checked": 5, "answered": 5, "matched": 4, "watched": 4}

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


DISCOVER_FIXTURE = json.loads(
    (Path(__file__).parent.parent.parent.parent / "fixtures" / "plex_discover_user_state.json").read_text()
)
WATCHED_FILM_HEX, UNWATCHED_FILM_HEX, _ = (
    m["ratingKey"] for m in DISCOVER_FIXTURE["body"]["MediaContainer"]["Metadata"]
)
WATCHED_FILM_TMDB, UNWATCHED_FILM_TMDB = 111111, 222222


class TestFromTheRecordedDiscoverAnswer:
    @respx.mock
    def test_a_trailer_only_film_the_owner_watched_is_dropped_from_a_zero_percent_row(self):
        respx.get(re.compile(r"https://discover\.provider\.plex\.tv/library/metadata/.+")).mock(
            return_value=httpx.Response(200, json=DISCOVER_FIXTURE["body"])
        )
        ctx = MagicMock()
        ctx.plextv = PlexTvClient("owner-tok", "machine1")
        ctx.section_index = {"1": {WATCHED_FILM_TMDB: 100, UNWATCHED_FILM_TMDB: 101}}
        ctx.plex.placeholder_guids.return_value = {
            100: f"plex://movie/{WATCHED_FILM_HEX}",
            101: f"plex://movie/{UNWATCHED_FILM_HEX}",
        }
        ctx.discover_watched = read_discover_watched(ctx, [SimpleNamespace(key="1", type="movie")])

        policy = _policy(UserType.OWNER, ctx=ctx)
        policy.load_watched_breakdown()
        policy.mark_finished_titles()

        assert (WATCHED_FILM_TMDB, MediaType.MOVIE) in policy.zero_pct_exclusions()
        assert (UNWATCHED_FILM_TMDB, MediaType.MOVIE) not in policy.zero_pct_exclusions()
