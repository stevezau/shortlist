"""The facts "Choose your rows" suggests rows from."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients.plex_pms import PlayEvent
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.server.db.models import Server, User, WatchedTitle, WatchlistTitle
from shortlist.server.services.chatgpt import tokens
from shortlist.server.services.rows.wizard_facts import read_wizard_facts
from shortlist.server.services.runs import context_builder
from shortlist.server.settings_store import WATCHLIST_STATE_KEY
from tests.unit.server.services import chatgpt_support

OWNER_ACCOUNT = 500
MACHINE_ID = "machine-1"


@pytest.fixture
def plex() -> MagicMock:
    server = MagicMock()
    server.machine_id = MACHINE_ID
    server.play_history.return_value = []
    return server


@pytest.fixture
def state(sessions, tmp_path, plex) -> SimpleNamespace:
    state = chatgpt_support.app_state(sessions, tmp_path)
    state.run_service = SimpleNamespace(
        library_table=LibraryTable(tmp_path / "library.db"), build_plex_reader=lambda: plex
    )
    return state


def _person(state, account: int, **fields) -> int:
    with state.sessions() as session:
        fields = {"enabled": True, "user_type": "shared", **fields}
        user = User(plex_account_id=account, username=f"person{account}", slug=f"person{account}", **fields)
        session.add(user)
        session.commit()
        return user.id


def _watch(state, user_id: int, tmdb_id: int, *, days_ago: int = 1) -> None:
    with state.sessions() as session:
        session.add(
            WatchedTitle(
                user_id=user_id,
                section_key="1",
                rating_key=tmdb_id,
                tmdb_id=tmdb_id,
                media_type="movie",
                title=f"Title {tmdb_id}",
                viewed_at=datetime.now(UTC) - timedelta(days=days_ago),
            )
        )
        session.commit()


def _play(account: int, rating_key: int, *, show: int | None = None) -> PlayEvent:
    kind = "movie" if show is None else "episode"
    return PlayEvent(account, rating_key, show, kind, datetime.now(UTC), f"h{account}-{rating_key}")


def _left_out(state) -> list[int]:
    """One of each kind of account a run builds no row for."""
    now = datetime.now(UTC)
    return [
        _person(state, 90, enabled=False),
        _person(state, 91, departed_at=now),
        _person(state, 92, removed_at=now),
        _person(state, 93, prefs={"paused": True}),
        _person(state, 94, user_type="managed", restricted=True, restriction_profile="little_kid"),
    ]


class TestPeople:
    def test_only_people_who_get_rows_are_counted(self, state):
        _person(state, 1)
        _left_out(state)

        facts = read_wizard_facts(state)

        assert (facts["people"], facts["home_people"]) == (1, 0)

    def test_the_owner_managed_and_restricted_accounts_are_home_people(self, state):
        _person(state, OWNER_ACCOUNT, user_type="owner")
        _person(state, 1, user_type="managed")
        _person(state, 2, restricted=True)
        _person(state, 3)

        facts = read_wizard_facts(state)

        assert (facts["people"], facts["home_people"]) == (4, 3)


class TestWatchedTogether:
    def test_stored_history_counts_titles_by_how_many_people_watched_them(self, state, plex):
        one, two, three = (_person(state, n) for n in (1, 2, 3))
        for user_id in (one, two, three):
            _watch(state, user_id, 10)
        for user_id in (one, two):
            _watch(state, user_id, 11)
        _watch(state, one, 12)

        facts = read_wizard_facts(state)

        assert (facts["watched_by_two"], facts["watched_by_three"]) == (2, 1)
        plex.play_history.assert_not_called()

    def test_old_watches_and_people_without_rows_do_not_count(self, state):
        one = _person(state, 1)
        _watch(state, one, 10)
        for user_id in _left_out(state):
            _watch(state, user_id, 10)
        two = _person(state, 2)
        _watch(state, two, 10, days_ago=40)

        assert read_wizard_facts(state)["watched_by_two"] == 0

    def test_with_no_history_stored_the_play_log_is_read_for_30_days(self, state, plex):
        for account in (1, 2, 3):
            _person(state, account)
        _left_out(state)
        plex.play_history.return_value = [
            # Three people on different episodes of one show.
            _play(1, 101, show=100),
            _play(2, 102, show=100),
            _play(3, 103, show=100),
            _play(1, 7),
            _play(2, 7),
            # One person twice, plus accounts without rows.
            _play(1, 8),
            _play(1, 8),
            _play(90, 8),
            _play(999, 8),
        ]

        facts = read_wizard_facts(state)

        assert (facts["watched_by_two"], facts["watched_by_three"]) == (2, 1)
        since = plex.play_history.call_args.kwargs["since"]
        assert timedelta(days=29, hours=23) < datetime.now(UTC) - since < timedelta(days=30, hours=1)

    def test_the_owners_plays_under_account_id_1_count_as_the_owner(self, state, plex):
        _person(state, OWNER_ACCOUNT, user_type="owner")
        _person(state, 2)
        with state.sessions() as session:
            session.add(Server(machine_id=MACHINE_ID, url="http://plex.invalid", owner_account_id=OWNER_ACCOUNT))
            session.commit()
        plex.play_history.return_value = [_play(1, 7), _play(2, 7)]

        assert read_wizard_facts(state)["watched_by_two"] == 1

    def test_playing_a_clip_of_ours_is_not_watching_its_title(self, state, plex):
        _person(state, 1)
        _person(state, 2)
        plex.clips.return_value = frozenset({7, 100})
        plex.play_history.return_value = [_play(1, 7), _play(2, 7), _play(1, 101, show=100), _play(2, 101, show=100)]

        assert read_wizard_facts(state)["watched_by_two"] == 0

    def test_an_unconnected_plex_gives_no_counts(self, state):
        state.run_service.build_plex_reader = lambda: None

        facts = read_wizard_facts(state)

        assert (facts["watched_by_two"], facts["watched_by_three"]) == (None, None)

    @pytest.mark.parametrize("failing", ["connect", "read"])
    def test_a_failed_plex_read_gives_no_counts(self, state, plex, failing):
        if failing == "connect":
            state.run_service.build_plex_reader = MagicMock(side_effect=RuntimeError("unreachable"))
        else:
            plex.play_history.side_effect = OSError("timed out")

        facts = read_wizard_facts(state)

        assert (facts["watched_by_two"], facts["watched_by_three"]) == (None, None)


class TestLibraryCounts:
    def test_there_are_no_counts_until_the_libraries_have_been_read(self, state):
        facts = read_wizard_facts(state)

        assert (facts["films"], facts["shows"]) == (None, None)

    def test_there_are_no_counts_without_a_library_copy(self, state):
        state.run_service.library_table = None

        facts = read_wizard_facts(state)

        assert (facts["films"], facts["shows"]) == (None, None)

    def test_films_and_shows_are_counted_from_the_library_copy(self, state):
        rows = [TitleRow("1", key, key, MediaType.MOVIE, f"Film {key}") for key in (1, 2)]
        state.run_service.library_table.replace_section("1", "sig", rows)

        facts = read_wizard_facts(state)

        assert (facts["films"], facts["shows"]) == (2, 0)


class TestWatchlists:
    def _list(self, state, user_id: int, tmdb_id: int, *, gone: bool = False) -> None:
        now = datetime.now(UTC)
        with state.sessions() as session:
            session.add(
                WatchlistTitle(
                    user_id=user_id, tmdb_id=tmdb_id, media="movie", first_seen_at=now, gone_at=now if gone else None
                )
            )
            session.commit()

    def _read(self, state) -> None:
        chatgpt_support.put(state, WATCHLIST_STATE_KEY, {"read_at": "2026-12-28T00:00:00Z"})

    def test_null_until_a_watchlist_has_been_read(self, state):
        _person(state, 1)

        assert read_wizard_facts(state)["watchlists"] is None

    def test_zero_once_read_and_nobody_lists_anything(self, state):
        _person(state, 1)
        self._read(state)

        assert read_wizard_facts(state)["watchlists"] == 0

    def test_counts_people_with_a_title_on_their_list_now(self, state):
        self._read(state)
        one, two = _person(state, 1), _person(state, 2)
        self._list(state, one, 10)
        self._list(state, one, 11)
        self._list(state, two, 10, gone=True)
        for user_id in _left_out(state):
            self._list(state, user_id, 10)

        assert read_wizard_facts(state)["watchlists"] == 1


class TestNextSeason:
    @pytest.mark.parametrize(
        ("today", "name", "starts", "day"),
        [
            (date(2026, 9, 30), "Halloween", date(2026, 10, 1), date(2026, 10, 31)),
            (date(2026, 10, 1), "Halloween", date(2026, 10, 1), date(2026, 10, 31)),
            (date(2026, 10, 31), "Halloween", date(2026, 10, 1), date(2026, 10, 31)),
            (date(2026, 11, 1), "Christmas", date(2026, 11, 25), date(2026, 12, 25)),
            (date(2026, 12, 28), "Valentine's Day", date(2027, 1, 15), date(2027, 2, 14)),
        ],
    )
    def test_the_season_showing_now_or_the_next_to_open(self, state, monkeypatch, today, name, starts, day):
        monkeypatch.setattr(context_builder, "local_now", lambda: datetime(today.year, today.month, today.day, 12))

        season = read_wizard_facts(state)["next_season"]

        assert (season["name"], season["starts"], season["day"]) == (name, starts, day)
        assert season["emoji"]


class TestAi:
    def test_no_provider_and_no_sign_in(self, state):
        assert read_wizard_facts(state)["ai"] is False

    @pytest.mark.parametrize(("provider", "expected"), [("anthropic", True), ("none", False)])
    def test_a_configured_provider(self, state, provider, expected):
        chatgpt_support.put(state, "curator.provider", provider)

        assert read_wizard_facts(state)["ai"] is expected

    @pytest.mark.parametrize("in_use", [True, False])
    def test_a_plan_counts_only_when_it_is_the_ai(self, state, in_use):
        chatgpt_support.connect(state, in_use=in_use)

        assert read_wizard_facts(state)["ai"] is in_use

    def test_an_ended_sign_in_is_not_an_ai(self, state):
        chatgpt_support.connect(state)
        chatgpt_support.put(state, tokens.CONNECTION_KEY, "{}")

        assert read_wizard_facts(state)["ai"] is False
