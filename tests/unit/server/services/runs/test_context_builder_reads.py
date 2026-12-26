"""ContextBuilder: how every Plex read connects, and what `build()` reads from the database."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from sqlalchemy import event
from sqlalchemy.orm import sessionmaker

import shortlist.server.services.runs.context_builder as cb
from shortlist.server.db.models import RequestCandidate, Server, User, WatchedTitle, WatchSyncState
from shortlist.server.services.requests import watchlists
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.setup.plex_reachability import PlexUnreachable
from shortlist.server.services.sse import EventBus
from shortlist.server.settings_store import DEFAULTS, SettingsStore

SYNCED_AT = datetime(2026, 8, 4, 10, 0, tzinfo=UTC)


@pytest.fixture
def box(seeded_sessions: sessionmaker, tmp_path: Path) -> SecretBox:
    box = SecretBox(tmp_path)
    with seeded_sessions() as session:
        store = SettingsStore(session, box)
        store.set("plex.url", "http://pms:32400")
        store.set("plex.token", "tok")
        store.set("tmdb.apikey", "k")
        session.add(User(id=1, plex_account_id=100, username="sarah", slug="sarah", user_type="shared"))
        session.commit()
    return box


@pytest.fixture
def builder(seeded_sessions: sessionmaker, box: SecretBox) -> ContextBuilder:
    return ContextBuilder(seeded_sessions, box, EventBus())


@pytest.fixture
def timeouts(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Stub the vendor clients and record the timeout of every PMS connection opened."""
    opened: list[float] = []

    def make_plex(url: str, token: str, timeout: float = 20) -> MagicMock:
        opened.append(timeout)
        return MagicMock(machine_id="m1")

    history = MagicMock()
    history.fetch.return_value = []
    monkeypatch.setattr(cb, "PlexClient", make_plex)
    monkeypatch.setattr(cb, "PlexTvClient", lambda *a, **k: MagicMock())
    monkeypatch.setattr(cb, "TmdbClient", lambda *a, **k: MagicMock())
    monkeypatch.setattr(cb, "ShareTokenWatchSource", lambda *a, **k: history)
    return opened


def _read_profile(builder: ContextBuilder, sessions: sessionmaker) -> None:
    with sessions() as session:
        builder.profile_with_history(session, 1)


READS = {
    "profile_with_history": _read_profile,
    "user_history": lambda builder, sessions: builder.user_history(1),
    "build_plex_only": lambda builder, sessions: builder.build_plex_only(dry_run=True),
}


class TestEveryPlexReadConnectsTheSameWay:
    @pytest.mark.parametrize("read", READS)
    def test_it_waits_as_long_as_the_plex_timeout_setting_says(self, builder, seeded_sessions, box, timeouts, read):
        with seeded_sessions() as session:
            SettingsStore(session, box).set("plex.timeout_s", 90)

        READS[read](builder, seeded_sessions)

        assert timeouts == [90]

    @pytest.mark.parametrize("read", [*READS, "build_plex_reader"])
    def test_it_refuses_a_server_other_than_the_linked_one(self, builder, seeded_sessions, timeouts, read):
        with seeded_sessions() as session:
            session.add(Server(machine_id="linked", url="http://pms:32400"))
            session.commit()
        call = READS.get(read, lambda builder, seeded_sessions: builder.build_plex_reader())

        with pytest.raises(RuntimeError, match="different server"):
            call(builder, seeded_sessions)

    @pytest.mark.parametrize("read", READS)
    def test_an_unreachable_plex_is_explained(self, builder, seeded_sessions, timeouts, monkeypatch, read):
        def refuse(url: str, token: str, timeout: float = 20) -> None:
            raise requests.exceptions.ConnectionError(
                "[Errno 111] Connection refused", request=requests.Request("GET", url).prepare()
            )

        monkeypatch.setattr(cb, "PlexClient", refuse)

        with pytest.raises(PlexUnreachable, match="could not reach Plex at http://pms:32400"):
            READS[read](builder, seeded_sessions)

    def test_the_season_editor_keeps_its_short_timeout(self, builder, timeouts):
        builder.build_plex_reader()

        assert timeouts == [cb.EDITOR_PLEX_TIMEOUT_S]

    def test_the_season_editor_gets_no_reader_before_setup(self, seeded_sessions, tmp_path, timeouts):
        assert ContextBuilder(seeded_sessions, SecretBox(tmp_path), EventBus()).build_plex_reader() is None
        assert timeouts == []


class TestBuildReadsTheUsersTableOnce:
    def test_every_set_of_accounts_comes_from_one_read(self, builder, seeded_sessions, timeouts):
        with seeded_sessions() as session:
            session.add_all(
                [
                    User(plex_account_id=1, username="owner", slug="owner", user_type="owner", enabled=True),
                    User(plex_account_id=2, username="off", slug="off", user_type="shared", enabled=False),
                    User(
                        plex_account_id=3,
                        username="hands",
                        slug="hands",
                        user_type="shared",
                        enabled=True,
                        manage_sharing=False,
                    ),
                    User(
                        plex_account_id=4,
                        username="gone",
                        slug="gone",
                        user_type="shared",
                        enabled=True,
                        departed_at=SYNCED_AT,
                    ),
                    User(
                        plex_account_id=5,
                        username="filed",
                        slug="filed",
                        user_type="shared",
                        enabled=True,
                        removed_at=SYNCED_AT,
                    ),
                    User(
                        plex_account_id=6,
                        username="rest",
                        slug="rest",
                        user_type="shared",
                        enabled=True,
                        prefs={"paused": True},
                    ),
                    User(
                        plex_account_id=7,
                        username="coded",
                        slug="coded",
                        user_type="shared",
                        enabled=True,
                        group_code=9,
                        group_verified_code=9,
                    ),
                ]
            )
            session.commit()
        statements: list[str] = []
        event.listen(seeded_sessions.kw["bind"], "before_cursor_execute", lambda *a: statements.append(a[2]))

        ctx = builder.build(dry_run=True)

        assert ctx.disabled_account_ids == {2, 100}
        assert ctx.unmanaged_account_ids == {3}
        assert ctx.departed_slugs == {"gone", "filed"}
        assert ctx.paused_slugs == {"rest"}
        assert ctx.owner_slug == "owner"
        assert ctx.known_slugs[7] == "coded" and len(ctx.known_slugs) == 8
        assert ctx.group_codes[7] == 9
        assert ctx.group_verified == {7: 9}
        # One read for the account sets; the other five belong to the row specs, last run's picks and the tag
        # roster. A set read by its own query would raise this.
        assert len([s for s in statements if "FROM users" in s]) == 6


class TestHandledRequests:
    def test_only_the_two_columns_that_are_used_are_loaded(self, builder, seeded_sessions):
        with seeded_sessions() as session:
            session.add(RequestCandidate(tmdb_id=5, media_type="movie", title="Sent", status="sent"))
            session.add(RequestCandidate(tmdb_id=6, media_type="show", title="Waiting", status="pending"))
            session.commit()
        statements: list[str] = []
        event.listen(seeded_sessions.kw["bind"], "before_cursor_execute", lambda *a: statements.append(a[2]))

        with seeded_sessions() as session:
            handled = builder._handled_requests(session)

        assert handled == {(5, "movie")}
        assert not any("request_candidates.title" in s for s in statements)


class TestWatchedPageTimestamps:
    def test_both_dates_say_they_are_utc(self, builder, seeded_sessions):
        with seeded_sessions() as session:
            session.add(
                WatchedTitle(
                    user_id=1,
                    section_key="1",
                    rating_key=10,
                    tmdb_id=603,
                    media_type="movie",
                    title="Heat",
                    viewed_at=SYNCED_AT,
                )
            )
            session.add(WatchSyncState(user_id=1, section_key="1", last_full_at=SYNCED_AT, item_count=1))
            session.commit()

        page = builder.user_watched(1)

        assert page["items"][0]["watched_at"] == "2026-08-04T10:00:00+00:00"
        assert page["last_full_sync_at"] == "2026-08-04T10:00:00+00:00"


class TestWatchedPageSearch:
    @pytest.mark.parametrize(("typed", "found"), [("élite", "Élite"), ("100%", "100% Wolf"), ("a_b", "a_b")])
    def test_it_folds_case_beyond_ascii_and_takes_wildcards_literally(self, builder, seeded_sessions, typed, found):
        with seeded_sessions() as session:
            session.add_all(
                WatchedTitle(
                    user_id=1,
                    section_key="1",
                    rating_key=key,
                    tmdb_id=key,
                    media_type="movie",
                    title=title,
                    viewed_at=SYNCED_AT,
                )
                for key, title in enumerate(["Élite", "100% Wolf", "1000 Wolves", "a_b", "axb"], start=1)
            )
            session.commit()

        page = builder.user_watched(1, q=typed)

        assert [item["title"] for item in page["items"]] == [found]


class TestAStoredBlankTakesTheStoresDefault:
    def test_concurrency_falls_back_to_the_same_number_as_an_unset_setting(
        self, builder, seeded_sessions, box, timeouts
    ):
        with seeded_sessions() as session:
            SettingsStore(session, box).set("run.concurrency", None)

        assert builder.build_plex_only(dry_run=True).concurrency == DEFAULTS["run.concurrency"]


@pytest.mark.parametrize("read", ["profile_with_history", "user_history"])
def test_a_partial_watch_read_is_an_error_not_a_short_history(builder, seeded_sessions, timeouts, monkeypatch, read):
    def fetch(profile):
        profile.history_read_failed = True
        return []

    monkeypatch.setattr(cb, "ShareTokenWatchSource", lambda *a, **k: MagicMock(fetch=fetch))

    with pytest.raises(RuntimeError, match="watch history"):
        READS[read](builder, seeded_sessions)


@pytest.mark.parametrize("build", ["build", "build_plex_only"])
def test_a_flush_owed_and_a_cleared_verification_are_kept_in_the_database(
    builder: ContextBuilder, seeded_sessions: sessionmaker, timeouts: list[float], build: str
):
    """A later pass, or a restarted app, has to find both: the next run builds a new context."""
    with seeded_sessions() as session:
        session.query(User).filter_by(id=1).update({User.group_verified_code: 3})
        session.commit()
    ctx = getattr(builder, build)(dry_run=False)

    ctx.plextv.before_filter_write()

    assert getattr(builder, build)(dry_run=False).flush_debt.owed()
    ctx.flush_debt.settle()
    assert not getattr(builder, build)(dry_run=False).flush_debt.owed()

    if build == "build":  # a plex-only pass trims nothing
        ctx.forget_group_verification(100)
        with seeded_sessions() as session:
            assert session.get(User, 1).group_verified_code is None


def test_a_run_shares_the_watchlist_jobs_looked_up_titles(builder, timeouts, monkeypatch):
    made: list[dict] = []
    monkeypatch.setattr(cb, "PlexWatchlistClient", lambda token, **kwargs: made.append(kwargs))

    builder.build(dry_run=True)

    assert len(made) == 1 and made[0]["known"] is watchlists.KNOWN
