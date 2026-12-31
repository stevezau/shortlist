"""What replacing the Plex server retires in the database, and what it must leave alone.

The new server numbers its items and libraries afresh, so the old and new keys used here collide on purpose.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from shortlist.server.db.models import (
    AgentRun,
    Base,
    CacheRow,
    Collection,
    Delivery,
    Job,
    PickRow,
    RestrictionSnapshotRow,
    RowDeliverySnapshot,
    RowRefresh,
    Run,
    RunSharedRow,
    RunUser,
    SeasonDef,
    Setting,
    Theme,
    TrailerFile,
    User,
    WatchedTitle,
    WatchEvent,
    WatchSession,
    WatchStateSnapshot,
    WatchSyncState,
)
from shortlist.server.services import jobs
from shortlist.server.services.setup.old_server_records import (
    _OLD_SERVER_JOBS,
    configured_library_keys,
    retire_old_server,
    retired,
    rows_switched_off,
)
from shortlist.server.settings_store import TRAILERS_STATE_KEY, SettingsStore

WHEN = datetime(2026, 1, 2, 3, 4, tzinfo=UTC)
LATER = datetime(2026, 2, 2, 3, 4, tzinfo=UTC)
#: Old section 1 (films) is the new server's 2 and the reverse: a mapping that swaps must not chain.
SWAPPED = {"1": "2", "2": "1"}


def _person(session: Session, name: str = "ann", **fields) -> User:
    user = User(plex_account_id=100 + len(session.query(User).all()), username=name, slug=name, **fields)
    session.add(user)
    session.flush()
    return user


def _pick(session: Session, user: User, rating_key: int) -> PickRow:
    pick = PickRow(user_id=user.id, tmdb_id=7, media_type="movie", rating_key=rating_key, rank=1)
    session.add(pick)
    session.flush()
    return pick


def _watched(session: Session, user: User, rating_key: int, **fields) -> None:
    values = {"section_key": "1", "tmdb_id": 7, "media_type": "movie", "viewed_at": WHEN, "title": "Heat"}
    session.add(WatchedTitle(user_id=user.id, rating_key=rating_key, **(values | fields)))
    session.flush()


def _retire(session: Session, libraries: dict[str, str] | None = None, **kwargs) -> None:
    retire_old_server(session, "old-machine", SWAPPED if libraries is None else libraries, **kwargs)
    session.flush()
    session.expire_all()


class TestRetired:
    def test_no_key_stays_no_key_and_a_second_retirement_cannot_land_on_the_first(self):
        assert (retired(None), retired(0), retired(101)) == (None, 0, -101)
        assert retired(retired(101)) == -101 - 10**9


class TestProofsAndOldState:
    def test_no_one_keeps_a_verified_group_code(self, session: Session):
        _person(session, group_code=3, group_verified_code=3)

        _retire(session)

        user = session.query(User).one()
        assert (user.group_code, user.group_verified_code) == (3, None)

    def test_ledger_sync_state_undo_snapshots_and_library_indexes_are_deleted(self, session: Session):
        user = _person(session)
        session.add_all(
            [
                Delivery(collection_slug="picked", user_slug="ann", library_key="1", rating_key=5),
                WatchSyncState(user_id=user.id, section_key="1"),
                WatchStateSnapshot(user_id=user.id, state=[[5, 1, 0, "movie", None]]),
                CacheRow(kind="library_index", key="1", value={}, expires_at=1.0),
                CacheRow(kind="tmdb", key="x", value={}, expires_at=1.0),
                Setting(key="sync.history_cursor", value={"v": "1"}),
                Setting(key="uninstall.started_at", value={"v": "x"}),
                Setting(key="privacy.filter_flush_owed", value={"v": True}),
                RestrictionSnapshotRow(user_id=user.id, filters_before={"filterMovies": "label!=x"}),
            ]
        )

        _retire(session)

        assert session.query(Delivery).count() == 0
        assert session.query(WatchSyncState).count() == 0
        assert session.query(WatchStateSnapshot).count() == 0
        assert [row.kind for row in session.query(CacheRow)] == ["tmdb"]
        assert {s.key for s in session.query(Setting)} == {"uninstall.started_at", "privacy.filter_flush_owed"}
        assert session.query(RestrictionSnapshotRow).one().filters_before == {"filterMovies": "label!=x"}


class TestOwedAndWaiting:
    def test_a_filter_flush_is_owed(self, session: Session):
        _retire(session)

        assert SettingsStore(session).get("privacy.filter_flush_owed") is True

    def test_waiting_row_refreshes_are_ended_and_old_keys_retired(self, session: Session):
        row = Collection(slug="a", name="A")
        session.add(row)
        session.flush()
        cause = {"finishes": [{"rating_key": 101, "tmdb_id": 7}]}
        session.add(RowRefresh(collection_id=row.id, status="waiting", cause=cause))
        session.add(RowRefresh(collection_id=row.id, status="done", cause=cause))

        _retire(session)

        owed, done = session.query(RowRefresh).order_by(RowRefresh.id)
        assert (owed.status, owed.cause["reason"]) == ("skipped", "Cancelled: the Plex server was replaced")
        assert (done.status, "reason" in done.cause) == ("done", False)
        assert [f["rating_key"] for entry in (owed, done) for f in entry.cause["finishes"]] == [-101, -101]


class TestItemKeys:
    def test_columns_are_retired_and_history_still_matches_itself(self, session: Session):
        user = _person(session)
        _pick(session, user, 101)
        _pick(session, user, 0)
        session.add(
            WatchEvent(plex_account_id=1, rating_key=101, show_rating_key=None, media_type="movie", viewed_at=WHEN)
        )
        session.add(
            WatchSession(
                plex_account_id=1,
                session_key="1",
                rating_key=101,
                show_rating_key=55,
                media_type="episode",
                started_at=WHEN,
                last_seen_at=LATER,
            )
        )

        _retire(session)

        assert [p.rating_key for p in session.query(PickRow).order_by(PickRow.id)] == [-101, 0]
        event = session.query(WatchEvent).one()
        assert (event.rating_key, event.show_rating_key) == (-101, None)
        played = session.query(WatchSession).one()
        assert (played.rating_key, played.show_rating_key) == (-101, -55)
        assert (played.ended_at, played.end_reason) == (LATER, "orphaned")

    def test_a_second_replacement_cannot_collide_with_the_first(self, session: Session):
        user = _person(session)
        _pick(session, user, 101)
        _retire(session)
        _pick(session, user, 101)

        _retire(session)

        assert [p.rating_key for p in session.query(PickRow).order_by(PickRow.id)] == [-101 - 10**9, -101]

    def test_the_play_log_of_a_new_server_is_not_taken_for_the_old_one(self, session: Session):
        session.add(WatchEvent(plex_account_id=1, rating_key=1, media_type="movie", viewed_at=WHEN, history_key="/h/1"))
        session.add(WatchEvent(plex_account_id=1, rating_key=2, media_type="movie", viewed_at=WHEN))

        _retire(session)

        keys = [e.history_key for e in session.query(WatchEvent).order_by(WatchEvent.id)]
        assert keys == ["old-machine:/h/1", None]

    def test_keys_inside_run_records_are_retired_and_nothing_else(self, session: Session):
        user = _person(session)
        run = Run(trigger="manual")
        session.add(run)
        session.flush()
        breakdown = [{"rating_key": 9, "added_keys": [101, 0], "library_key": "1", "picks": [{"rating_key": 101}]}]
        diff = {"delivered_keys": None, "added": ["Heat"], "rating_key": 9}
        session.add(RunUser(run_id=run.id, user_id=user.id, breakdown=breakdown, diff=diff, trace={"rating_key": 1}))
        session.add(
            RunSharedRow(
                run_id=run.id,
                collection_slug="s",
                breakdown=[],
                diff={"delivered_keys": [101]},
                picks=[{"rating_key": 101, "tmdb_id": 7}],
            )
        )
        session.add(
            AgentRun(status="ok", cause="owner", steps=[{"tool": "build_row", "titles": [{"rating_key": 101}]}])
        )

        _retire(session)

        person = session.query(RunUser).one()
        assert person.breakdown == [
            {"rating_key": -9, "added_keys": [-101, 0], "library_key": "1", "picks": [{"rating_key": -101}]}
        ]
        assert person.diff == {"delivered_keys": None, "added": ["Heat"], "rating_key": -9}
        shared = session.query(RunSharedRow).one()
        assert (shared.diff, shared.picks) == ({"delivered_keys": [-101]}, [{"rating_key": -101, "tmdb_id": 7}])
        assert session.query(AgentRun).one().steps[0]["titles"] == [{"rating_key": -101}]

    def test_delivery_snapshots_are_retired_and_ended(self, session: Session):
        for source, ended in (("a", None), ("b", LATER)):
            session.add(
                RowDeliverySnapshot(
                    source_key=source,
                    collection_slug="picked",
                    user_slug="ann",
                    library_key="1",
                    rating_key=9,
                    delivered_at=WHEN,
                    ended_at=ended,
                    picks=[{"rating_key": 101, "tmdb_id": 7}],
                )
            )

        _retire(session)

        first, second = session.query(RowDeliverySnapshot).order_by(RowDeliverySnapshot.source_key)
        assert (first.rating_key, first.picks) == (-9, [{"rating_key": -101, "tmdb_id": 7}])
        assert first.ended_at is not None
        assert second.ended_at == LATER


class TestWatchedTitles:
    def test_each_library_keeps_its_own_history_even_when_their_keys_swap(self, session: Session):
        user = _person(session)
        _watched(session, user, 101, library="Movies")
        _watched(session, user, 201, section_key="2", library="4K")
        _watched(session, user, 301, section_key="3", library="Gone")

        _retire(session)
        _retire(session)  # the second time every kept row already holds the key the other one is bound for
        _retire(session)

        rows = session.query(WatchedTitle).order_by(WatchedTitle.library).all()
        assert [(r.library, r.section_key, r.rating_key) for r in rows] == [
            ("4K", "1", -7),
            ("Gone", "previous-movie", -7),
            ("Movies", "2", -7),
        ]

    def test_copies_merged_into_one_add_up_a_films_plays_and_keep_a_shows_furthest_progress(self, session: Session):
        user = _person(session)
        _watched(session, user, 101, watch_count=2)
        _watched(session, user, 102, section_key="3", watch_count=1, viewed_at=LATER)
        show = {"tmdb_id": 8, "media_type": "show", "leaf_count": 40}
        _watched(session, user, 201, watch_count=40, viewed_leaf_count=40, **show)
        _watched(session, user, 202, section_key="3", watch_count=1, viewed_leaf_count=1, viewed_at=LATER, **show)

        _retire(session, {})

        film, series = session.query(WatchedTitle).order_by(WatchedTitle.tmdb_id)
        assert (film.watch_count, film.viewed_at) == (3, LATER)
        assert (series.watch_count, series.viewed_leaf_count, series.leaf_count) == (40, 40, 40)
        assert series.viewed_at == LATER

    def test_one_copy_per_title_survives_as_a_watch_no_sync_deletes(self, session: Session):
        user = _person(session)
        _watched(session, user, 101, viewed_at=WHEN, user_rating=4.0, library="Movies")
        _watched(session, user, 101, section_key="3", viewed_at=LATER, user_rating=8.0, library="4K")
        _watched(session, user, 102, tmdb_id=None)

        _retire(session, {})

        row = session.query(WatchedTitle).one()
        assert (row.section_key, row.rating_key, row.library) == ("previous-movie", -7, "4K")
        assert row.viewed_at == row.source_viewed_at == LATER
        assert row.user_rating == 4.0

    def test_the_true_watch_date_of_a_copied_watch_is_the_one_kept(self, session: Session):
        user = _person(session)
        _watched(session, user, 101, viewed_at=LATER, source_viewed_at=WHEN)

        _retire(session)

        row = session.query(WatchedTitle).one()
        assert row.viewed_at == row.source_viewed_at == WHEN

    def test_a_second_replacement_merges_with_what_the_first_kept(self, session: Session):
        user = _person(session)
        _watched(session, user, 101)
        _retire(session, {})
        _watched(session, user, 101, viewed_at=LATER)

        _retire(session, {})

        row = session.query(WatchedTitle).one()
        assert (row.section_key, row.rating_key, row.viewed_at) == ("previous-movie", -7, LATER)


class TestLibrariesInTheConfiguration:
    def _row(self, session: Session, slug: str, **fields) -> Collection:
        row = Collection(slug=slug, name=slug.title(), **fields)
        session.add(row)
        session.flush()
        return row

    def test_row_settings_follow_the_library_by_name(self, session: Session):
        anchors = {"1": {"top": True}, "2": {"anchor": "custom.collection.2.9"}, "3": {"top": True}}
        self._row(
            session,
            "a",
            library_keys=["1", "3"],
            hub_anchor=anchors,
            req_skip_library_keys=["2", "3"],
            triggers=[
                {"event": "finished_film", "libraries": ["1"]},
                {"event": "finished_show", "libraries": ["3"]},
                {"event": "finished_season", "libraries": []},
            ],
        )

        assert configured_library_keys(session) == {"1", "2", "3"}
        _retire(session)

        row = session.query(Collection).filter_by(slug="a").one()
        assert row.enabled
        assert row.library_keys == ["2"]
        assert row.hub_anchor == {"2": {"top": True}}
        assert row.req_skip_library_keys == ["1"]
        assert row.triggers == [
            {"event": "finished_film", "libraries": ["2"]},
            {"event": "finished_season", "libraries": []},
        ]

    def test_two_old_libraries_of_one_name_become_one(self, session: Session):
        self._row(session, "a", library_keys=["1", "3"])

        _retire(session, {"1": "2", "3": "2"})

        assert session.query(Collection).one().library_keys == ["2"]

    def test_a_row_left_with_no_library_is_switched_off_not_opened_to_every_library(self, session: Session):
        self._row(session, "gone", library_keys=["3"])
        self._row(session, "every", library_keys=[], req_skip_library_keys=None)

        assert rows_switched_off(session, SWAPPED) == ["Gone"]
        _retire(session)

        gone = session.query(Collection).filter_by(slug="gone").one()
        assert (gone.enabled, gone.library_keys) == (False, [])
        every = session.query(Collection).filter_by(slug="every").one()
        assert (every.enabled, every.req_skip_library_keys) == (True, None)

    def test_seasons_and_themes_name_the_new_library(self, session: Session):
        named = [{"section_key": "1", "title": "Xmas"}, {"section_key": "3", "title": "Gone"}]
        session.add(SeasonDef(slug="s", name="S", emoji="x", rule_kind="fixed", collections=named))
        session.add(Theme(slug="t", name="T", collections=named))

        _retire(session)

        for model in (SeasonDef, Theme):
            record = session.query(model).filter_by(slug=(model is SeasonDef and "s") or "t").one()
            assert record.collections == [{"section_key": "2", "title": "Xmas"}]


class TestTrailersAndJobs:
    def test_row_in_plex_is_turned_off_and_its_clips_forget_the_old_server(self, session: Session):
        for tmdb_id, media, state in ((1, "movie", "ready"), (2, "show", "new"), (3, "movie", "gone")):
            session.add(
                TrailerFile(tmdb_id=tmdb_id, media=media, section_key="4", folder="f", rating_key=101, state=state)
            )
        session.add(Collection(slug="ask", name="Ask", trailer_row=True))
        session.add(Collection(slug="plain", name="Plain"))
        folder = {"local": "/media/.shortlist-clips", "plex": "/data/.shortlist-clips"}
        SettingsStore(session).set_in_transaction(
            TRAILERS_STATE_KEY, {"on": True, "folder": folder, "libraries": {"movie": "4"}, "waiting": 2, "other": 1}
        )

        _retire(session)

        clips = session.query(TrailerFile).order_by(TrailerFile.tmdb_id).all()
        assert [(c.rating_key, c.state, c.section_key) for c in clips] == [
            (None, "ready", ""),
            (None, "new", ""),
            (None, "gone", ""),
        ]
        # The folder stays on record: the next pass deletes it.
        assert SettingsStore(session).get(TRAILERS_STATE_KEY) == {
            "on": False,
            "folder": folder,
            "libraries": {},
            "waiting": 0,
            "other": 1,
        }
        assert {row.slug: row.enabled for row in session.query(Collection)} == {"ask": False, "plain": True}

    def test_a_row_of_clips_is_listed_as_going_off_though_its_libraries_are_all_there(self, session: Session):
        session.add(Collection(slug="ask", name="Ask", trailer_row=True, library_keys=[]))
        session.add(Collection(slug="plain", name="Plain", library_keys=["1"]))
        session.flush()

        assert rows_switched_off(session, SWAPPED) == ["Ask"]

    def test_only_queued_jobs_that_name_the_old_server_are_cancelled(self, session: Session):
        for kind, status in (
            ("row.reconcile", "queued"),
            ("run.promote", "queued"),
            ("library.index", "queued"),
            ("privacy.sync", "queued"),
            ("row.reconcile", "failed"),
        ):
            session.add(Job(kind=kind, status=status))

        _retire(session)

        jobs = [(j.kind, j.status, j.detail) for j in session.query(Job).order_by(Job.id)]
        cancelled = "Cancelled: the Plex server was replaced"
        assert jobs == [
            ("row.reconcile", "done", cancelled),
            ("run.promote", "done", cancelled),
            ("library.index", "done", cancelled),
            ("privacy.sync", "queued", ""),
            ("row.reconcile", "failed", ""),
        ]


#: Every row deleted, or (`caches`) the old server's part of it.
CLEARED = {"caches", "deliveries", "watch_state_snapshots", "watch_sync_state"}
#: Kept, with what named the old server rewritten. `server` is rewritten by `server_replace`.
RETIRED = {
    "agent_runs",
    "collections",
    "jobs",
    "picks",
    "row_delivery_snapshots",
    "row_refreshes",
    "run_shared_rows",
    "run_users",
    "seasons",
    "server",
    "settings",
    "themes",
    "trailer_files",
    "users",
    "watch_events",
    "watch_sessions",
    "watched_titles",
}
#: Holds nothing of one Plex server, or (`restriction_snapshots`) must never be touched.
KEPT = {
    "ai_similar_lists",
    "assistant_changes",
    "assistant_consent_flows",
    "assistant_grants",
    "assistant_local_credentials",
    "assistant_oauth_clients",
    "assistant_oauth_codes",
    "assistant_oauth_revoked_families",
    "assistant_oauth_tokens",
    "assistant_operation_keys",
    "assistant_operations",
    "assistant_request_dispatches",
    "assistant_run_calls",
    "collection_audience",
    "collection_user_overrides",
    "events",
    "missing_picks",
    "pick_offers",
    "poster_assets",
    "request_candidates",
    "restriction_snapshots",
    "run_log_lines",
    "runs",
    "shared_row_watches",
    "suggestions",
    "theme_history",
    "trailer_choices",
    "trailer_picks",
    "watchlist_titles",
}


def test_every_table_has_a_decided_fate_when_the_server_is_replaced():
    """A new table lands here until somebody decides whether it names anything on the old server."""
    assert set(Base.metadata.tables) == CLEARED | RETIRED | KEPT
    assert len(CLEARED) + len(RETIRED) + len(KEPT) == len(Base.metadata.tables)


#: Job kinds whose queued work names nothing of one server, so it still runs after a replacement.
JOBS_LEFT_ALONE = {
    "assistant.converge",
    "assistant.request_send",
    "assistant.run",
    "backup.take",
    "email.requests",
    "email.send",
    "maintenance.prune",
    "movie_night.end",
    "notify.send",
    "privacy.sync",
    "requests.card_text",
    "rows.suggest",
    "rows.visibility",
    "rows.watchlist",
    "sync.check",
    "sync.history",
    "sync.users",
    "themes.rotate",
    "trailers.choose",
    "trailers.prepare",
    "user.cleanup",
    "user.hide",
    "user.restore",
    "watch.reconcile",
    "watchlists.read",
}


def test_every_job_kind_is_either_cancelled_or_left_alone():
    assert set(jobs._HANDLERS) == set(_OLD_SERVER_JOBS) | JOBS_LEFT_ALONE
    assert not set(_OLD_SERVER_JOBS) & JOBS_LEFT_ALONE


#: Columns naming an item, library or machine that the replacement retires, rewrites or deletes.
COLUMNS_HANDLED = {
    "deliveries.library_key",
    "deliveries.rating_key",
    "picks.rating_key",
    "row_delivery_snapshots.rating_key",
    "server.machine_id",
    "trailer_files.rating_key",
    "trailer_files.section_key",
    "watch_events.rating_key",
    "watch_events.show_rating_key",
    "watch_sessions.rating_key",
    "watch_sessions.show_rating_key",
    "watch_sync_state.section_key",
    "watched_titles.rating_key",
    "watched_titles.section_key",
}
#: History only: nothing looks these up on a server.
COLUMNS_LEFT_ALONE = {"picks.section_key", "row_delivery_snapshots.library_key"}


def test_every_column_naming_something_on_a_server_is_handled_or_left_alone():
    named = ("rating_key", "section_key", "library_key", "machine_id")
    columns = {f"{t.name}.{c.name}" for t in Base.metadata.tables.values() for c in t.columns if c.name.endswith(named)}

    assert columns == COLUMNS_HANDLED | COLUMNS_LEFT_ALONE
