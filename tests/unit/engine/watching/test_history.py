"""Watch-history: the share-token source's token matrix + orchestration, plus seed derivation."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients.plex_pms import PlexClient, SectionNotShared, WatchedRead
from shortlist.engine.models import MediaType, UserType
from shortlist.engine.timestamps import as_utc
from shortlist.engine.watching.history import (
    NoWatchToken,
    ShareTokenWatchSource,
    derive_seeds,
    disliked_seed_keys,
    distinct_recent,
    ratings_are_trustworthy,
)
from tests.conftest import NOW, make_profile, make_watched
from tests.log_support import captured_messages


def _section(key: str, section_type: str) -> SimpleNamespace:
    """A stand-in for a plexapi library section — the source only reads `.key` and `.type`."""
    return SimpleNamespace(key=key, type=section_type)


@contextmanager
def _warnings():
    """Every WARNING logged inside the block, as stripped message text."""
    with captured_messages() as lines:
        yield lines


def _read(*items) -> WatchedRead:
    """What the PMS client hands back. `covers_window` is False throughout: `fetch` always asks
    for everything, and keeps every title whether or not the read proved it saw them all."""
    return WatchedRead(items=list(items), covers_window=False)


class TestShareTokenWatchSource:
    """The one watch source: reads each user's COMPLETE watched set from the PMS as that user.

    The value under test is which token it reads AS (the user_type matrix) and that it aggregates
    every library fail-soft — the XML→WatchedItem parsing lives in test_clients (PMS `watched_titles`).
    """

    def _source(self, mock_plex, mock_plextv, *, owner_token: str = "OWNER-TOK") -> ShareTokenWatchSource:
        # Two libraries, one of each type, so fetch() must iterate both and pick the media type per one.
        mock_plex._server.library.sections.return_value = [_section("1", "movie"), _section("2", "show")]
        mock_plex.watched_titles = MagicMock(return_value=_read())
        return ShareTokenWatchSource(mock_plex, mock_plextv, owner_token=owner_token)

    def test_owner_is_read_with_the_admin_token_never_the_shared_roster(self, mock_plex, mock_plextv):
        """The owner isn't shared to their own server, so they aren't in shared_servers — read their
        own watched state with the admin token, and don't waste a roster call to discover that."""
        source = self._source(mock_plex, mock_plextv)
        source.fetch(make_profile(username="steve", user_type=UserType.OWNER, account_id=1))

        tokens_used = {call.args[2] for call in mock_plex.watched_titles.call_args_list}
        assert tokens_used == {"OWNER-TOK"}
        mock_plextv.shared_server_tokens.assert_not_called()

    def test_a_shared_user_is_read_with_their_own_roster_token(self, mock_plex, mock_plextv):
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {100: "SARAH-TOK", 200: "OTHER-TOK"}

        source.fetch(make_profile(username="sarah", user_type=UserType.SHARED, account_id=100))

        tokens_used = {call.args[2] for call in mock_plex.watched_titles.call_args_list}
        assert tokens_used == {"SARAH-TOK"}  # never the owner's, never another user's
        mock_plextv.home_user_server_token.assert_not_called()  # already in the roster — no switch needed

    def test_one_kind_reads_only_that_kinds_libraries(self, mock_plex, mock_plextv):
        source = self._source(mock_plex, mock_plextv)

        source.fetch(make_profile("owner", user_type=UserType.OWNER), MediaType.MOVIE)

        assert [call.args[:2] for call in mock_plex.watched_titles.call_args_list] == [("1", MediaType.MOVIE)]

    def test_the_roster_is_fetched_once_and_reused_across_users(self, mock_plex, mock_plextv):
        """One shared_servers call covers the whole roster; a 40-user run must not call it 40 times."""
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {100: "A", 200: "B"}

        source.fetch(make_profile(username="a", account_id=100))
        source.fetch(make_profile(username="b", account_id=200))

        mock_plextv.shared_server_tokens.assert_called_once()

    def test_a_managed_user_absent_from_the_roster_is_read_via_a_switched_token(self, mock_plex, mock_plextv):
        """A managed sub-account with no share invite of its own isn't in shared_servers — the source
        switches to it and exchanges for a server token (the switch-and-exchange path)."""
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {}  # not shared to it directly
        mock_plextv.home_user_server_token.return_value = "KID-TOK"

        source.fetch(make_profile(username="kid", user_type=UserType.MANAGED, account_id=200))

        mock_plextv.home_user_server_token.assert_called_once_with(200)
        tokens_used = {call.args[2] for call in mock_plex.watched_titles.call_args_list}
        assert tokens_used == {"KID-TOK"}

    def test_no_obtainable_token_yields_empty_history_and_reads_nothing(self, mock_plex, mock_plextv):
        """If neither the roster nor a switch can produce a token, fail soft to "nothing watched" (it
        may re-surface a title they've seen) rather than crash the run — and never read the PMS."""
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {}
        mock_plextv.home_user_server_token.side_effect = PermissionError("PIN-protected")

        result = source.fetch(make_profile(username="pin", user_type=UserType.MANAGED, account_id=200))

        assert result == []
        mock_plex.watched_titles.assert_not_called()

    def test_only_fetch_reports_a_missing_token_as_no_watch_history(self, mock_plex, mock_plextv):
        """The same lookup serves reads that raise and privacy checks, so the shared warning must not
        claim the person is being treated as having watched nothing."""
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {}
        mock_plextv.home_user_server_token.side_effect = PermissionError("PIN-protected")
        profile = make_profile(username="pin", user_type=UserType.MANAGED, account_id=200)

        with _warnings() as warned:
            assert source.server_token_for(profile) is None
            with pytest.raises(NoWatchToken):
                source.fetch_section(profile, _section("1", "movie"), MediaType.MOVIE)
        assert warned == ["pin: no server token available (PermissionError)"] * 2

        with _warnings() as warned:
            source.fetch(profile)
        assert warned == [
            "pin: no server token available (PermissionError)",
            "pin: treating them as having watched nothing",
        ]

    @pytest.mark.parametrize(
        ("user_type", "shared", "switch", "for_good"),
        [
            (UserType.OWNER, {}, None, False),
            (UserType.SHARED, {200: "TOK"}, None, False),
            (UserType.MANAGED, {}, PermissionError("PIN-protected"), True),
            (UserType.SHARED, {}, LookupError("not a Home user"), True),
            (UserType.MANAGED, {}, TimeoutError("plex.tv did not answer"), False),
        ],
        ids=["owner", "shared with a token", "PIN-protected", "not a Home user", "plex.tv not answering"],
    )
    def test_a_token_is_unreadable_for_good_only_when_asking_again_changes_nothing(
        self, mock_plex, mock_plextv, user_type, shared, switch, for_good
    ):
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = shared
        mock_plextv.home_user_server_token.side_effect = switch

        assert source.unreadable_for_good(make_profile(user_type=user_type, account_id=200)) is for_good

    @pytest.mark.parametrize(
        "refusal",
        [PermissionError("PIN-protected"), LookupError("not a Home user")],
        ids=["PIN-protected", "no access"],
    )
    def test_a_token_found_gone_for_good_is_not_asked_for_again_to_say_so(self, mock_plex, mock_plextv, refusal):
        """An email asks for the token, then whether it is gone for good: one plex.tv call and one warning."""
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {}
        mock_plextv.home_user_server_token.side_effect = refusal
        profile = make_profile(username="pin", user_type=UserType.MANAGED, account_id=200)

        with _warnings() as warned:
            assert source.server_token_for(profile) is None
            assert source.unreadable_for_good(profile) is True

        assert warned == [f"pin: no server token available ({type(refusal).__name__})"]
        mock_plextv.home_user_server_token.assert_called_once_with(200)

    def test_a_token_plex_tv_did_not_answer_for_is_asked_for_again(self, mock_plex, mock_plextv):
        """An outage is not an answer, so nothing is remembered from it."""
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {}
        mock_plextv.home_user_server_token.side_effect = TimeoutError("plex.tv did not answer")
        profile = make_profile(user_type=UserType.MANAGED, account_id=200)

        assert source.server_token_for(profile) is None

        assert source.unreadable_for_good(profile) is False
        assert mock_plextv.home_user_server_token.call_count == 2

    def test_a_plex_tv_reply_with_a_field_missing_is_an_outage_and_not_a_refusal(self, mock_plex, mock_plextv):
        """`KeyError` is a `LookupError`, which is also how a refusal arrives."""
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {}
        mock_plextv.home_user_server_token.side_effect = KeyError("authToken")
        profile = make_profile(user_type=UserType.MANAGED, account_id=200)

        assert source.fetch(profile) == []

        assert profile.history_read_failed is True
        assert source.unreadable_for_good(profile) is False
        assert mock_plextv.home_user_server_token.call_count == 2

    def test_one_persons_refusal_is_not_remembered_for_another(self, mock_plex, mock_plextv):
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {}
        mock_plextv.home_user_server_token.side_effect = [PermissionError("PIN-protected"), "KID-TOK"]

        assert source.server_token_for(make_profile(user_type=UserType.MANAGED, account_id=200)) is None

        assert source.unreadable_for_good(make_profile(user_type=UserType.MANAGED, account_id=201)) is False

    def test_a_missing_token_raises_from_fetch_section_rather_than_reading_as_empty(self, mock_plex, mock_plextv):
        """`fetch` may fail soft; `fetch_section` must not. It feeds the watched-title CACHE, which
        treats what a read returns as the truth for the window it covers and deletes the rest — so
        "plex.tv would not mint a token just now" arriving as "they have watched nothing" wipes the
        history it was meant to refresh and stamps the sync a success."""
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {}
        mock_plextv.home_user_server_token.side_effect = PermissionError("PIN-protected")
        profile = make_profile(username="pin", user_type=UserType.MANAGED, account_id=200)

        with pytest.raises(NoWatchToken):
            source.fetch_section(profile, _section("1", "movie"), MediaType.MOVIE)

        mock_plex.watched_titles.assert_not_called()

    def test_the_owner_still_reads_with_the_admin_token_rather_than_raising(self, mock_plex, mock_plextv):
        """The OWNER row of the matrix is NOT vacuous here: `server_token_for` returns the admin token
        without consulting the roster, so it takes a different path to the raise above and must keep
        reading normally. (SHARED-with-a-roster-miss collapses onto the MANAGED row — both fall
        through to the same switch-and-exchange and the same `token is None`.)"""
        source = self._source(mock_plex, mock_plextv)
        profile = make_profile(username="steve", user_type=UserType.OWNER, account_id=1)

        source.fetch_section(profile, _section("1", "movie"), MediaType.MOVIE)

        assert {call.args[2] for call in mock_plex.watched_titles.call_args_list} == {"OWNER-TOK"}

    def test_selects_the_media_type_per_library_and_aggregates_across_them(self, mock_plex, mock_plextv):
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {100: "SARAH-TOK"}
        mock_plex.watched_titles.side_effect = lambda key, mt, tok: (
            _read(make_watched("Heat", media_type=MediaType.MOVIE))
            if mt is MediaType.MOVIE
            else _read(make_watched("Suits", media_type=MediaType.SHOW))
        )

        items = source.fetch(make_profile(account_id=100))

        # Movie library read as type=movie, show library as type=show, results merged.
        by_key = {call.args[0]: call.args[1] for call in mock_plex.watched_titles.call_args_list}
        assert by_key == {"1": MediaType.MOVIE, "2": MediaType.SHOW}
        assert {(i.title, i.media_type) for i in items} == {
            ("Heat", MediaType.MOVIE),
            ("Suits", MediaType.SHOW),
        }

    def test_one_unreadable_library_degrades_to_empty_without_failing_the_others(self, mock_plex, mock_plextv):
        """A single library erroring must not lose the user's whole history — the other library's
        titles still come back (fail-soft per library, matching the old sources' stance)."""
        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {100: "SARAH-TOK"}

        def read(key, media_type, token):
            if media_type is MediaType.MOVIE:
                raise RuntimeError("section unreadable")
            return _read(make_watched("Suits", media_type=MediaType.SHOW))

        mock_plex.watched_titles.side_effect = read
        with _warnings() as warned:
            items = source.fetch(make_profile(account_id=100))

        assert [i.title for i in items] == ["Suits"]
        assert [w for w in warned if "watched read failed" in w] == [
            "sarah: watched read failed for section 1 (RuntimeError)"
        ]

    def test_an_unshared_library_is_skipped_without_losing_the_shared_ones(self, mock_plex, mock_plextv):
        """A 403 means the owner never shared that library — "nothing watched there" is correct.

        `sections()` is the OWNER's list, so this is the normal state for anyone with a partial
        share, not an error worth warning about on every read.
        """
        from shortlist.engine.clients.plex_pms import SectionNotShared

        source = self._source(mock_plex, mock_plextv)
        mock_plextv.shared_server_tokens.return_value = {100: "SARAH-TOK"}

        def read(key, media_type, token):
            if media_type is MediaType.SHOW:
                raise SectionNotShared("section 12 is not shared with this user")
            return _read(make_watched("Dune", media_type=MediaType.MOVIE))

        mock_plex.watched_titles.side_effect = read
        with _warnings() as warned:
            items = source.fetch(make_profile(account_id=100))

        assert [i.title for i in items] == ["Dune"]
        failures = [w for w in warned if "watched read failed" in w]
        assert failures == [], "an unshared library is normal and must not warn on every read"


class TestTheUnmatchedWatchedSummary:
    """Titles Plex returns with no `tmdb://` guid are dropped from the person's watched set. The PMS
    client warns about that once per library per client, so only the FIRST person it happened to was
    ever named — the same titles vanished from everyone else's watched set with no word at all."""

    @staticmethod
    def _source(mock_plex, mock_plextv, dropped: dict[tuple[int, str], set[str]]) -> ShareTokenWatchSource:
        mock_plex._server.library.sections.return_value = [_section("2", "show"), _section("12", "show")]
        mock_plextv.shared_server_tokens.return_value = {100: "SARAH", 200: "MIKE", 300: "ANN"}
        account_by_token = {"SARAH": 100, "MIKE": 200, "ANN": 300}

        def watched_titles(section_key, media_type, token):
            keys = dropped.get((account_by_token[token], str(section_key)), set())
            return WatchedRead(items=[], covers_window=True, dropped_keys=frozenset(keys))

        mock_plex.watched_titles = MagicMock(side_effect=watched_titles)
        return ShareTokenWatchSource(mock_plex, mock_plextv, owner_token="OWNER")

    @staticmethod
    def _summary(source: ShareTokenWatchSource) -> list[str]:
        with _warnings() as lines:
            source.log_unmatched_summary()
        return lines

    def test_one_line_per_library_counts_distinct_titles_and_the_people_they_were_dropped_for(
        self, mock_plex, mock_plextv
    ):
        # One title dropped for two people is ONE title; section 12's single title is one person's.
        source = self._source(
            mock_plex, mock_plextv, {(100, "2"): {"501", "502"}, (200, "2"): {"501"}, (100, "12"): {"901"}}
        )
        sarah = make_profile(username="sarah", account_id=100)
        source.fetch(sarah)  # the engine's direct read
        source.fetch_section(make_profile(username="mike", account_id=200), _section("2", "show"), MediaType.SHOW)
        source.fetch(make_profile(username="ann", account_id=300))  # a healthy account

        assert self._summary(source) == [
            "watched read: section 2 — 2 distinct watched title(s) carry no tmdb:// guid, so they are missing "
            "from 2 person(s)' watched sets this pass.",
            "watched read: section 12 — 1 distinct watched title(s) carry no tmdb:// guid, so they are missing "
            "from 1 person(s)' watched sets this pass.",
        ]

    def test_it_says_nothing_when_nothing_was_dropped_and_each_summary_is_said_once(self, mock_plex, mock_plextv):
        source = self._source(mock_plex, mock_plextv, {(100, "2"): {"501"}})
        assert self._summary(source) == [], "no read yet, nothing to report"

        source.fetch(make_profile(username="sarah", account_id=100))

        assert len(self._summary(source)) == 1
        assert self._summary(source) == [], "the same drops were reported twice"


class TestAsUtc:
    def test_a_naive_time_is_read_as_utc(self):
        assert as_utc(datetime(2026, 3, 1, 12)) == datetime(2026, 3, 1, 12, tzinfo=UTC)

    def test_an_aware_time_keeps_its_own_offset(self):
        """It names the zone of a naive value; it never converts one that already has a zone."""
        ahead = datetime(2026, 3, 1, 12, tzinfo=timezone(timedelta(hours=10)))

        assert as_utc(ahead) is ahead

    def test_no_time_stays_no_time(self):
        assert as_utc(None) is None


class TestDistinctRecent:
    def test_a_binge_collapses_to_one_entry_and_lets_variety_through(self):
        # 20 episodes of one show + a few other titles. The naive "last N raw watches" would be all
        # one show; distinct_recent must collapse the binge to a single entry so variety survives.
        history = [make_watched("Suits", days_ago=i, media_type=MediaType.SHOW) for i in range(20)]
        history += [
            make_watched("Heat", days_ago=1, media_type=MediaType.MOVIE),
            make_watched("Dune", days_ago=2, media_type=MediaType.MOVIE),
        ]
        titles = [w.title for w in distinct_recent(history, limit=5)]
        assert titles.count("Suits") == 1
        assert set(titles) == {"Suits", "Heat", "Dune"}

    def test_looks_back_past_a_binge_to_fill_distinct_titles(self):
        # Only look at the 3 most-recent RAW watches and you'd see one show; distinct_recent looks
        # deeper to reach the requested number of distinct titles.
        history = [make_watched("Suits", days_ago=i, media_type=MediaType.SHOW) for i in range(3)]
        history += [make_watched(f"Movie {n}", days_ago=10 + n, media_type=MediaType.MOVIE) for n in range(4)]
        got = distinct_recent(history, limit=4)
        assert len(got) == 4
        assert got[0].title == "Suits"  # most recent distinct title first
        assert {w.title for w in got[1:]} == {"Movie 0", "Movie 1", "Movie 2"}

    def test_a_movie_and_a_show_with_the_same_name_stay_separate(self):
        history = [
            make_watched("Fargo", days_ago=1, media_type=MediaType.SHOW),
            make_watched("Fargo", days_ago=2, media_type=MediaType.MOVIE),
        ]
        assert len(distinct_recent(history, limit=5)) == 2


class TestDeriveSeeds:
    def test_weight_is_pure_recency_so_a_recent_watch_outranks_an_old_favorite(self):
        # Weight is recency-only: a title watched once yesterday must outrank an old favourite
        # rewatched many times years ago (seen on a large production server — The Girl on the Train, 18x but
        # ~8.7 years ago, dominated the seeds over titles watched this week).
        history = [
            make_watched("Old Favorite", days_ago=3000, watch_count=18),
            make_watched("Watched Yesterday", days_ago=1, watch_count=1),
        ]
        ids = {("Old Favorite", MediaType.MOVIE): 1, ("Watched Yesterday", MediaType.MOVIE): 2}
        seeds = derive_seeds(history, lambda w: ids.get((w.title, w.media_type)))
        assert seeds[0].title == "Watched Yesterday"
        assert seeds[0].weight > seeds[1].weight

    def test_seed_order_matches_recency_regardless_of_watch_count(self):
        # Because weight is strictly monotonic in recency, the seed ORDER is exactly the recent-watches
        # order — which is what makes the trace's "seeds" list match its "what they watched" panel. A
        # heavily-rewatched show does NOT jump ahead of a more-recent single watch.
        history = [
            make_watched("Binge", days_ago=10, media_type=MediaType.SHOW, watch_count=50),
            make_watched("One Movie", days_ago=2, media_type=MediaType.MOVIE, watch_count=1),
        ]
        ids = {("Binge", MediaType.SHOW): 1, ("One Movie", MediaType.MOVIE): 2}
        seeds = derive_seeds(history, lambda w: ids[(w.title, w.media_type)])
        # watch_count is still carried for display ("watched 50x"), just not scored.
        binge = next(s for s in seeds if s.title == "Binge")
        assert binge.watch_count == 50
        assert seeds[0].title == "One Movie"  # more recent wins despite the 50-episode binge

    def test_a_blocked_title_never_becomes_a_seed(self):
        """A blocked title stays in their history — it just stops shaping what they are recommended."""
        history = [
            make_watched("One-Off", days_ago=1, tmdb_id=111),
            make_watched("Actually Them", days_ago=5, tmdb_id=222),
        ]

        seeds = derive_seeds(history, lambda _w: None, blocked={111})

        assert [s.tmdb_id for s in seeds] == [222], "the blocked title was the most recent watch"

    def test_blocking_frees_the_budget_for_the_next_title(self):
        """Blocking must not just null out a slot — otherwise a person with three blocked recent
        watches gets a row built from two seeds instead of the three they asked for."""
        history = [make_watched(f"T{i}", days_ago=i + 1, tmdb_id=i) for i in range(5)]

        seeds = derive_seeds(history, lambda _w: None, max_seeds=2, blocked={0, 1})

        assert [s.tmdb_id for s in seeds] == [2, 3]

    def test_an_items_own_tmdb_id_wins_over_the_resolver(self):
        # The share-token source inlines the tmdb_id from the PMS GUID, so derive_seeds must use it
        # and never consult the (index/search) resolver for that item — the resolver here would fail.
        history = [make_watched("Heat", tmdb_id=949)]

        def resolver(_w):
            raise AssertionError("resolver must not be called when the item carries its own tmdb_id")

        seeds = derive_seeds(history, resolver)
        assert [s.tmdb_id for s in seeds] == [949]

    def test_unresolvable_titles_are_skipped(self):
        seeds = derive_seeds([make_watched("Unknown")], lambda w: None)
        assert seeds == []

    def test_max_seeds_cap(self):
        history = [make_watched(f"Movie {i}", days_ago=i) for i in range(10)]
        ids = {f"Movie {i}": i + 1 for i in range(10)}
        seeds = derive_seeds(history, lambda w: ids[w.title], max_seeds=4)
        assert len(seeds) == 4

    def test_a_budget_of_one_yields_a_single_media_type(self):
        # Not a defect — one seed cannot be both — but it is WHY the row editor steers a
        # movies-and-TV row to 2 rather than 1 for a `{top_seed}` name. A `media="both"` row seeded
        # by one show gathers no movie candidates at all, so its Movies collection never builds.
        history = [make_watched("Show", days_ago=1, media_type=MediaType.SHOW)]
        history += [make_watched("Movie", days_ago=2, media_type=MediaType.MOVIE)]
        ids = {"Show": 1, "Movie": 2}

        one = derive_seeds(history, lambda w: ids[w.title], max_seeds=1)
        two = derive_seeds(history, lambda w: ids[w.title], max_seeds=2)

        assert {s.media_type for s in one} == {MediaType.SHOW}
        assert {s.media_type for s in two} == {MediaType.SHOW, MediaType.MOVIE}

    def test_a_window_of_one_is_always_the_most_recent_watch(self):
        """The default, and every caller's behaviour before cycling existed."""
        history = [make_watched(f"Movie {i}", days_ago=i) for i in range(5)]
        ids = {f"Movie {i}": i + 1 for i in range(5)}

        for offset in range(4):  # the offset is inert at window 1 — no accidental rotation
            seeds = derive_seeds(history, lambda w: ids[w.title], max_seeds=1, window=1, cycle_offset=offset)
            assert [s.title for s in seeds] == ["Movie 0"]

    def test_a_window_cycles_one_step_per_offset_and_covers_every_watch(self):
        """The point of the feature: consecutive runs never repeat, and each watch in the window gets
        its turn. A random pick would satisfy neither, and a repeat looks exactly like the stuck row
        this exists to fix (issue #57).

        Deliberately gives the seeds a TMDB-ID order that contradicts their recency order. The step is
        taken over the ID order, so a fixture where the two agree (ids ascending with recency, the
        obvious way to write this) passes whichever ordering the code actually uses and cannot tell a
        correct implementation from the one that shipped this bug.
        """
        history = [make_watched(f"Movie {i}", days_ago=i) for i in range(5)]
        ids = {"Movie 0": 903, "Movie 1": 105, "Movie 2": 511, "Movie 3": 42, "Movie 4": 777}

        led_by = [
            derive_seeds(history, lambda w: ids[w.title], max_seeds=1, window=3, cycle_offset=day)[0].title
            for day in range(6)
        ]

        assert set(led_by) == {"Movie 0", "Movie 1", "Movie 2"}, "the window is covered, not sampled"
        assert all(a != b for a, b in pairwise(led_by)), "consecutive runs must differ"
        assert led_by[:3] == led_by[3:], "the cycle repeats with the window's period, so nothing is skipped"

    def test_cycling_keeps_moving_for_someone_who_watches_every_night(self):
        """Stepping over the recency order would cancel against their history: that list's head shifts by
        one each time they finish something, and the offset advances by one a night, so the same seed
        would lead for `window` nights running while their newer watches never led at all.
        """
        titles = [f"Movie {i}" for i in range(8)]
        ids = {t: i + 1 for i, t in enumerate(titles)}

        led_by = []
        for night in range(6):
            watched = titles[: night + 3]  # one more finished film every night
            history = [make_watched(t, days_ago=len(watched) - 1 - i) for i, t in enumerate(watched)]
            led_by.append(
                derive_seeds(history, lambda w: ids[w.title], max_seeds=1, window=3, cycle_offset=night)[0].title
            )

        assert all(a != b for a, b in pairwise(led_by)), f"a nightly watcher's row must keep moving, got {led_by}"
        assert len(set(led_by)) >= 4, f"and must not orbit two titles while they watch six, got {led_by}"

    def test_cycling_a_movies_and_tv_row_follows_the_more_recent_type(self):
        """A one-seed `media=both` row keeps only the strongest lead, so the two media types' leads
        have to compete on recency: listing movies first would make a TV watcher's row announce a film
        from a month ago."""
        history = [make_watched(f"Show {i}", days_ago=i, media_type=MediaType.SHOW) for i in range(3)]
        history += [make_watched(f"Film {i}", days_ago=30 + i, media_type=MediaType.MOVIE) for i in range(3)]
        ids = {f"Show {i}": 10 + i for i in range(3)} | {f"Film {i}": 50 + i for i in range(3)}

        led_by = [
            derive_seeds(history, lambda w: ids[w.title], max_seeds=1, window=3, cycle_offset=day)[0]
            for day in range(3)
        ]

        assert all(s.media_type is MediaType.SHOW for s in led_by), f"got {[(s.title) for s in led_by]}"

    def test_a_window_wider_than_the_history_degrades_to_what_they_watched(self):
        """Someone with two watches and a window of five cycles between the two, rather than
        returning nothing on the days the window points past the end of their history."""
        history = [make_watched(f"Movie {i}", days_ago=i) for i in range(2)]
        ids = {f"Movie {i}": i + 1 for i in range(2)}

        led_by = [
            derive_seeds(history, lambda w: ids[w.title], max_seeds=1, window=5, cycle_offset=day)[0].title
            for day in range(4)
        ]

        assert led_by == ["Movie 0", "Movie 1", "Movie 0", "Movie 1"]

    def test_cycling_advances_both_media_types_of_a_movies_and_tv_row(self):
        """Cycling is per media type, not across the flat list. A `media=both` row seeds one movie and
        one show, so rotating the flat list would spend the whole window on whichever type this person
        watches more of and pin the other half to its newest title for ever."""
        history = [make_watched(f"Show {i}", days_ago=i, media_type=MediaType.SHOW) for i in range(3)]
        history += [make_watched(f"Movie {i}", days_ago=i, media_type=MediaType.MOVIE) for i in range(3)]
        ids = {f"Show {i}": i + 1 for i in range(3)} | {f"Movie {i}": 100 + i for i in range(3)}

        def led_by(day: int) -> dict:
            seeds = derive_seeds(history, lambda w: ids[w.title], max_seeds=2, window=3, cycle_offset=day)
            return {s.media_type: s.title for s in seeds}

        day0, day1 = led_by(0), led_by(1)

        assert day0 == {MediaType.MOVIE: "Movie 0", MediaType.SHOW: "Show 0"}
        assert day1 == {MediaType.MOVIE: "Movie 1", MediaType.SHOW: "Show 1"}, "both halves advance, not just one"

    def test_reserves_seed_budget_for_the_minority_media_type(self):
        # A TV-heavy watcher: 20 recent shows + 3 older movies. The movies must still seed, or a
        # media=both row's Movies half starves (a large production server: 58 of her last 60 watches were TV).
        history = [make_watched(f"Show {i}", days_ago=i, media_type=MediaType.SHOW) for i in range(20)]
        history += [make_watched(f"Movie {i}", days_ago=40 + i, media_type=MediaType.MOVIE) for i in range(3)]
        ids = {f"Show {i}": i + 1 for i in range(20)}
        ids |= {f"Movie {i}": 100 + i for i in range(3)}
        seeds = derive_seeds(history, lambda w: ids[w.title], max_seeds=10)
        assert len(seeds) == 10
        # All 3 movies survive the cap despite ranking below every show by weight — without the
        # per-media reserve the top 10 would be all shows and the movie row would get no candidates.
        assert sum(1 for s in seeds if s.media_type is MediaType.MOVIE) == 3

    def test_a_future_dated_watch_does_not_decide_the_newest_watch(self):
        history = [
            make_watched("Yesterday", days_ago=1),
            make_watched("Mis-stamped", days_ago=-3650),
        ]
        ids = {"Yesterday": 1, "Mis-stamped": 2}
        seeds = derive_seeds(history, lambda w: ids[w.title], now=NOW)
        assert [s.title for s in seeds] == ["Yesterday", "Mis-stamped"]
        assert seeds[0].recency_days == 0
        assert seeds[0].weight == 1.0
        assert seeds[1].weight < seeds[0].weight

    def test_a_watch_twelve_hours_ahead_is_still_trusted(self):
        history = [
            make_watched("Yesterday", days_ago=1),
            replace(make_watched("Slightly ahead"), watched_at=NOW + timedelta(hours=12)),
        ]
        ids = {"Yesterday": 1, "Slightly ahead": 2}
        seeds = derive_seeds(history, lambda w: ids[w.title], now=NOW)
        assert seeds[0].title == "Slightly ahead"

    def test_a_watch_just_past_the_one_day_tolerance_is_undated(self):
        history = [
            make_watched("Yesterday", days_ago=1),
            replace(make_watched("Too far ahead"), watched_at=NOW + timedelta(hours=25)),
        ]
        ids = {"Yesterday": 1, "Too far ahead": 2}
        seeds = derive_seeds(history, lambda w: ids[w.title], now=NOW)
        assert [s.title for s in seeds] == ["Yesterday", "Too far ahead"]

    def test_a_future_watch_without_a_timezone_is_undated_too(self):
        naive_future = (NOW + timedelta(days=30)).replace(tzinfo=None)
        naive_yesterday = (NOW - timedelta(days=1)).replace(tzinfo=None)
        history = [
            replace(make_watched("Yesterday"), watched_at=naive_yesterday),
            replace(make_watched("Naive"), watched_at=naive_future),
        ]
        ids = {"Yesterday": 1, "Naive": 2}
        seeds = derive_seeds(history, lambda w: ids[w.title], now=NOW)
        assert [s.title for s in seeds] == ["Yesterday", "Naive"]

    def test_a_future_copy_of_a_title_does_not_hide_its_real_watch(self):
        history = [
            make_watched("Fargo", days_ago=5),
            make_watched("Fargo", days_ago=-3650),
            make_watched("Other", days_ago=2),
        ]
        ids = {"Fargo": 1, "Other": 2}
        seeds = derive_seeds(history, lambda w: ids[w.title], now=NOW)
        fargo = next(s for s in seeds if s.title == "Fargo")
        assert fargo.recency_days == 3
        assert seeds[0].title == "Other"

    def test_without_now_every_date_is_trusted(self):
        history = [
            make_watched("Yesterday", days_ago=1),
            make_watched("Mis-stamped", days_ago=-3650),
        ]
        ids = {"Yesterday": 1, "Mis-stamped": 2}
        seeds = derive_seeds(history, lambda w: ids[w.title])
        assert seeds[0].title == "Mis-stamped"


class TestRatingsAreTrustworthy:
    """The account-level guard: whose ratings are opinions, and whose were written by a tool.

    The case this exists for is real and was measured, not imagined — see
    `tests/fixtures/pms_watched_user_rating.xml.txt`.
    """

    def test_an_account_with_no_ratings_is_trusted(self):
        """Nothing to disbelieve. Matters because it is the state ~70% of real people are in, and a
        guard that failed closed here would switch the feature off for almost everyone."""
        assert ratings_are_trustworthy([]) is True

    def test_a_handful_of_whole_ratings_is_trusted(self):
        assert ratings_are_trustworthy([10.0, 8.0, 2.0, 6.0, 10.0]) is True

    def test_an_account_of_mostly_fractional_ratings_is_not(self):
        """The Kometa shape: scores copied off IMDb, which land on decimals."""
        assert ratings_are_trustworthy([7.9, 8.8, 6.2, 5.4, 6.0, 9.1]) is False

    def test_it_abstains_below_five_ratings(self):
        """One stray fractional value must not condemn a real rater. A tool writes thousands, so a
        tiny sample is never evidence of one — and real raters are sparse (a median of 2 titles each
        across the 14 people on a live server who had rated anything at all)."""
        assert ratings_are_trustworthy([7.9]) is True
        assert ratings_are_trustworthy([7.9, 10.0, 8.0]) is True

    def test_a_mostly_human_account_survives_a_few_stray_values(self):
        """8 whole of 10 is at the floor — an owner who rates things AND once ran a sync script."""
        assert ratings_are_trustworthy([10.0] * 8 + [7.9, 6.2]) is True

    def test_nones_are_ignored_rather_than_counted_as_ratings(self):
        """`user_rating` is None for almost every watch. Counting those would put every account
        under the floor and disable the feature server-wide."""
        assert ratings_are_trustworthy([None] * 50 + [10.0, 8.0, 2.0, 6.0, 4.0]) is True


class TestDislikedSeedKeys:
    """Which watched titles stop seeding — the matrix of rating x trust x threshold."""

    def _rated(self, *pairs) -> list:
        """Watched items as (tmdb_id, rating) pairs. Distinct titles so nothing collapses."""
        return [make_watched(f"Title {tid}", days_ago=1, tmdb_id=tid, user_rating=rating) for tid, rating in pairs]

    def test_a_title_rated_below_the_threshold_stops_seeding(self):
        history = self._rated((1, 2.0), (2, 10.0), (3, 8.0), (4, 6.0), (5, 4.0))

        assert disliked_seed_keys(history, 2.0) == {(1, MediaType.MOVIE)}

    def test_the_threshold_is_inclusive(self):
        """ "2 stars and below" has to include 2 stars, or the setting reads off by one."""
        history = self._rated((1, 4.0), (2, 6.0), (3, 8.0), (4, 10.0), (5, 10.0))

        assert disliked_seed_keys(history, 4.0) == {(1, MediaType.MOVIE)}

    def test_an_unrated_title_is_never_suppressed(self):
        """The 99.7% case. `None` must not compare as low."""
        history = [
            make_watched("Unrated", tmdb_id=9, user_rating=None),
            *self._rated((1, 10.0), (2, 8.0), (3, 6.0), (4, 4.0), (5, 2.0)),
        ]

        assert (9, MediaType.MOVIE) not in disliked_seed_keys(history, 2.0)

    def test_a_zero_rating_is_a_rating(self):
        """0.0 is what Plex writes for the lowest possible rating, and is NOT "unrated"."""
        history = self._rated((1, 0.0), (2, 10.0), (3, 8.0), (4, 6.0), (5, 4.0))

        assert disliked_seed_keys(history, 2.0) == {(1, MediaType.MOVIE)}

    def test_no_threshold_suppresses_nothing(self):
        """The feature switched off — and the state every SHARED row is built in."""
        history = self._rated((1, 0.0), (2, 2.0), (3, 10.0), (4, 8.0), (5, 6.0))

        assert disliked_seed_keys(history, None) == set()

    def test_a_tool_written_rating_is_not_an_opinion(self):
        """A fractional value below the threshold changes nothing — nobody typed it."""
        history = self._rated((1, 1.6), (2, 10.0), (3, 8.0), (4, 6.0), (5, 4.0))

        assert disliked_seed_keys(history, 2.0) == set()

    def test_a_distrusted_account_suppresses_nothing_even_where_the_value_is_whole(self):
        """Both layers. The 2.0 here is indistinguishable from an opinion on its own; the account it
        sits in is what disqualifies it."""
        history = self._rated((1, 2.0), (2, 7.9), (3, 8.8), (4, 6.2), (5, 5.4), (6, 9.1))

        assert disliked_seed_keys(history, 2.0) == set()

    def test_a_title_with_no_tmdb_id_cannot_be_suppressed(self):
        """Seeds are keyed on TMDB id, so a watch without one has nothing to exclude BY. It must be
        skipped rather than contributing a None to the set, which would be silently unmatchable."""
        history = [
            make_watched("No guid", tmdb_id=None, user_rating=2.0),
            *self._rated((1, 10.0), (2, 8.0), (3, 6.0), (4, 4.0)),
        ]

        assert disliked_seed_keys(history, 2.0) == set()


class TestDeriveSeedsHonoursRatings:
    """`derive_seeds` end to end — the suppression has to reach the seed list, not just the helper."""

    def _history(self) -> list:
        return [
            make_watched("Loved It", days_ago=1, tmdb_id=1, user_rating=10.0),
            make_watched("Hated It", days_ago=2, tmdb_id=2, user_rating=2.0),
            make_watched("Unrated", days_ago=3, tmdb_id=3),
            make_watched("Fine", days_ago=4, tmdb_id=4, user_rating=6.0),
            make_watched("Also Fine", days_ago=5, tmdb_id=5, user_rating=8.0),
        ]

    def test_a_disliked_title_does_not_become_a_seed(self):
        seeds = derive_seeds(self._history(), lambda _i: None, disliked=disliked_seed_keys(self._history(), 2.0))

        assert {s.tmdb_id for s in seeds} == {1, 3, 4, 5}

    def test_without_a_threshold_every_watch_still_seeds(self):
        """The default, and what a shared row always gets — one person's rating must never reshape
        a row everyone can see (the same rule `blocked_shared_seeds` exists for)."""
        seeds = derive_seeds(self._history(), lambda _i: None)

        assert {s.tmdb_id for s in seeds} == {1, 2, 3, 4, 5}

    def test_ratings_and_explicit_blocks_both_apply(self):
        """Two independent reasons a title stops seeding; neither may cancel the other."""
        history = self._history()

        seeds = derive_seeds(history, lambda _i: None, blocked={4}, disliked=disliked_seed_keys(history, 2.0))

        assert {s.tmdb_id for s in seeds} == {1, 3, 5}


class TestTheTmdbNamespaceCollision:
    """TMDB numbers movies and shows separately, so 1399 is both a film and Game of Thrones.

    An exclusion held as a bare `set[int]` and unioned into `blocked` lets one
    person's 1-star on a MOVIE silently delete the identically-numbered SHOW from their seeds — a
    title they had never rated and could not have. Nobody types these ids, so nobody would ever have
    spotted the row and questioned it. Same key-space mismatch class this repo has shipped before.
    """

    def _history(self) -> list:
        return [
            make_watched("Hated Film", days_ago=1, tmdb_id=1399, user_rating=2.0),
            make_watched("Innocent Show", days_ago=2, tmdb_id=1399, media_type=MediaType.SHOW),
            # Filler so the account-level guard has a judgeable sample and does not abstain.
            *[make_watched(f"Fine {n}", days_ago=3 + n, tmdb_id=500 + n, user_rating=10.0) for n in range(5)],
        ]

    def test_the_key_carries_the_media_type(self):
        assert disliked_seed_keys(self._history(), 2.0) == {(1399, MediaType.MOVIE)}

    def test_a_disliked_movie_does_not_suppress_the_show_sharing_its_id(self):
        history = self._history()

        seeds = derive_seeds(history, lambda _i: None, disliked=disliked_seed_keys(history, 2.0))

        kept = {(s.tmdb_id, s.media_type) for s in seeds}
        assert (1399, MediaType.SHOW) in kept, "the show was never rated — it must still seed"
        assert (1399, MediaType.MOVIE) not in kept, "the film they rated 1 star must not seed"


class TestWatchStampsRecordedFromARealServer:
    """`pms_placeholder_watch_stamps.json`: a recorded show read as the client parses it."""

    @staticmethod
    def _item(kind: str):
        recorded = json.loads(
            (Path(__file__).parents[3] / "fixtures" / "pms_placeholder_watch_stamps.json").read_text()
        )
        attrs = dict(recorded[kind])
        el = ET.Element("Directory" if kind == "show" else "Video", {**attrs, "title": "T"})
        ET.SubElement(el, "Guid", {"id": "tmdb://603"})
        media_type = MediaType.SHOW if kind == "show" else MediaType.MOVIE
        return PlexClient._watched_item(el, media_type)

    def test_the_show_reads_as_only_played_earlier(self):
        item = self._item("show")
        assert item is not None and item.only_played_earlier


def _film(title: str, tmdb_id: int | None, year: int, days_ago: int = 1, **kw):
    return make_watched(title, days_ago=days_ago, tmdb_id=tmdb_id, year=year, **kw)


class TestOneTitleIsOneTmdbId:
    """Two films can share a name, and one film can carry two names: the TMDB id says which is which."""

    def test_two_same_named_films_are_two_seeds_and_two_recent_watches(self):
        history = [_film("Dune", 438631, 2021, 1), _film("Dune", 841, 1984, 2)]

        assert [s.tmdb_id for s in derive_seeds(history, lambda w: None)] == [438631, 841]
        assert [w.tmdb_id for w in distinct_recent(history, limit=5)] == [438631, 841]

    @pytest.mark.parametrize("ruled_out", ["blocked", "disliked"])
    def test_ruling_one_same_named_film_out_leaves_the_other_seeding(self, ruled_out):
        history = [_film("Dune", 438631, 2021, 1), _film("Dune", 841, 1984, 2)]
        kwargs = {"blocked": {438631}} if ruled_out == "blocked" else {"disliked": {(438631, MediaType.MOVIE)}}

        assert [s.tmdb_id for s in derive_seeds(history, lambda w: None, **kwargs)] == [841]

    def test_one_film_under_two_library_titles_is_one_seed_named_by_its_newest_watch(self):
        history = [_film("Amelie", 194, 2001, 9), _film("Amélie", 194, 2001, 1)]

        [seed] = derive_seeds(history, lambda w: None)

        assert (seed.title, seed.watch_count, seed.recency_days) == ("Amélie", 2, 0)
        assert [w.title for w in distinct_recent(history, limit=5)] == ["Amélie"]

    def test_a_copy_with_no_id_joins_the_copy_with_the_same_title_and_year(self):
        history = [_film("Heat", None, 1995, 1), _film("Heat", 949, 1995, 2), _film("Heat", None, 1986, 3)]

        seeds = derive_seeds(history, lambda w: None)

        assert [(s.tmdb_id, s.watch_count) for s in seeds] == [(949, 2)]
        assert [(w.tmdb_id, w.year) for w in distinct_recent(history, limit=5)] == [(None, 1995), (None, 1986)]

    def test_a_copy_the_resolver_places_on_a_known_id_is_counted_with_it(self):
        history = [_film("Heat", 949, 1995, 2), _film("Heat (Director's Cut)", None, 1995, 1)]

        [seed] = derive_seeds(history, lambda w: 949)

        assert (seed.watch_count, seed.title) == (2, "Heat (Director's Cut)")


class TestAReadThatCouldNotFinishSaysSo:
    """ "Watched nothing" and "could not be read" have to stay apart: a run acts on the first."""

    def _fetch(self, mock_plex, mock_plextv, *, read=None, user_type=UserType.SHARED, shared=None):
        mock_plex._server.library.sections.return_value = [_section("1", "movie")]
        mock_plex.watched_titles = MagicMock(side_effect=read, return_value=WatchedRead(items=[], covers_window=True))
        mock_plextv.shared_server_tokens.return_value = {100: "TOK"} if shared is None else shared
        profile = make_profile(username="sarah", account_id=100, user_type=user_type)
        profile.history_read_failed = True
        ShareTokenWatchSource(mock_plex, mock_plextv, owner_token="OWNER").fetch(profile)
        return profile.history_read_failed

    def test_a_complete_read_clears_the_mark(self, mock_plex, mock_plextv):
        assert self._fetch(mock_plex, mock_plextv) is False

    def test_a_library_that_raises_is_a_failed_read(self, mock_plex, mock_plextv):
        assert self._fetch(mock_plex, mock_plextv, read=TimeoutError("slow")) is True

    def test_a_library_not_shared_with_them_is_not(self, mock_plex, mock_plextv):
        assert self._fetch(mock_plex, mock_plextv, read=SectionNotShared("403")) is False

    @pytest.mark.parametrize(
        ("error", "failed"),
        [(PermissionError("PIN"), False), (LookupError("not a Home user"), False), (TimeoutError("plex.tv"), True)],
        ids=["pin-protected", "not-a-home-user", "plex-tv-down"],
    )
    def test_no_token_is_a_failed_read_only_when_plex_tv_did_not_answer(self, mock_plex, mock_plextv, error, failed):
        mock_plextv.home_user_server_token.side_effect = error

        assert self._fetch(mock_plex, mock_plextv, user_type=UserType.MANAGED, shared={}) is failed
