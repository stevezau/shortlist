"""Remove erases what was recorded about a departed person, and keeps what Plex and uninstall still need."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi.testclient import TestClient

from shortlist.server.api.users import ERASED_BY_USER_ID, KEPT_BY_USER_ID
from shortlist.server.db.models import (
    AgentRun,
    Base,
    Collection,
    CollectionUserOverride,
    Event,
    Job,
    PickOffer,
    RequestCandidate,
    RestrictionSnapshotRow,
    RowRefresh,
    Run,
    RunLogLine,
    ThemeHistory,
    User,
    WatchedTitle,
    WatchEvent,
    WatchlistTitle,
    WatchSession,
    WatchSyncState,
)
from shortlist.server.settings_store import WATCHLIST_STATE_KEY, SettingsStore

SARAH = 555000100
MIKE = 555000200


def _record(client: TestClient) -> int:
    """Something of sarah's in every store Remove erases, and of mike's beside it."""
    now = datetime.now(UTC)
    with client.app.state.sessions() as session:
        run = Run(trigger="manual", status="ok")
        session.add(run)
        session.flush()
        collection_id = 1  # the seeded default row
        ids = {}
        for account, slug in ((SARAH, "sarah"), (MIKE, "mike")):
            user = session.query(User).filter(User.slug == slug).one()
            ids[slug] = user.id
            session.add_all(
                [
                    WatchedTitle(user_id=user.id, section_key="1", rating_key=1, media_type="movie", title="Heat"),
                    WatchSyncState(user_id=user.id, section_key="1"),
                    ThemeHistory(
                        collection_id=collection_id,
                        user_id=user.id,
                        theme_name="Heists",
                        state="past",
                        started_at=now,
                    ),
                    CollectionUserOverride(user_id=user.id, collection_id=collection_id, muted=True),
                    WatchEvent(
                        plex_account_id=account, rating_key=1, media_type="movie", viewed_at=now, source="history"
                    ),
                    WatchSession(
                        plex_account_id=account,
                        rating_key=1,
                        media_type="movie",
                        session_key=str(account),
                        started_at=now,
                        last_seen_at=now,
                    ),
                    RunLogLine(run_id=run.id, user_slug=slug, seq=account, stage="built"),
                    AgentRun(collection_id=collection_id, user_id=user.id, status="ok", cause="schedule"),
                    PickOffer(user_id=user.id, tmdb_id=1, media="movie", channel="email"),
                    RowRefresh(collection_id=collection_id, user_id=user.id, status="ok"),
                    WatchlistTitle(user_id=user.id, tmdb_id=1, media="movie"),
                    RestrictionSnapshotRow(user_id=user.id, reason="initial", filters_before={}),
                ]
            )
        sarah = session.get(User, ids["sarah"])
        sarah.departed_at = now
        sarah.nickname, sarah.friendly_name, sarah.avatar_url = "Saz", "Sarah K", "http://plex.invalid/a.png"
        sarah.prefs, sarah.seerr_user_id = {"blocked_seeds": [1]}, 7
        sarah.seerr_identity = {"plex_id": SARAH}
        sarah.group_code, sarah.manage_sharing = 5, False
        session.add(
            RequestCandidate(
                tmdb_id=9,
                media_type="movie",
                title="Dune",
                demand=2,
                wanters=["mike", "sarah"],
                why=[{"user": "sarah", "row": "Picked"}, {"user": "mike", "row": "Picked"}],
            )
        )
        session.commit()
        return ids["sarah"]


def _remaining(session, model, user_id: int, account: int, slug: str) -> int:
    if hasattr(model, "plex_account_id"):
        return session.query(model).filter(model.plex_account_id == account).count()
    if model is RunLogLine:
        return session.query(model).filter(model.user_slug == slug).count()
    return session.query(model).filter(model.user_id == user_id).count()


def _remove_sarah_from(client: TestClient, wanters: list[str], why: list[dict], *, mike_is_called: str = "mike"):
    """Remove sarah (departed) with one waiting title, and answer what is left on it."""
    with client.app.state.sessions() as session:
        sarah = session.query(User).filter(User.slug == "sarah").one()
        sarah.departed_at = datetime.now(UTC)
        session.query(User).filter(User.slug == "mike").one().username = mike_is_called
        session.add(RequestCandidate(tmdb_id=9, media_type="movie", title="Dune", demand=2, wanters=wanters, why=why))
        session.commit()
        uid = sarah.id

    assert client.delete(f"/api/users/{uid}").status_code == 200

    with client.app.state.sessions() as session:
        return session.query(RequestCandidate).one()


def _why(user: str, account: int | None = None) -> dict:
    return {"user": user, "row": "Picked"} | ({"account_id": account} if account else {})


class TestRemoveTakesOnlyThatPersonOffWaitingRequests:
    def test_someone_else_with_the_same_name_stays_on(self, client: TestClient):
        left = _remove_sarah_from(
            client, ["sarah"], [_why("sarah", SARAH), _why("sarah", MIKE)], mike_is_called="sarah"
        )

        assert left.wanters == ["sarah"]
        assert left.why == [_why("sarah", MIKE)]

    def test_a_record_under_their_earlier_name_is_matched_by_account(self, client: TestClient):
        left = _remove_sarah_from(client, ["mike", "old-name"], [_why("old-name", SARAH), _why("mike", MIKE)])

        assert (left.wanters, left.demand) == (["mike"], 1)
        assert left.why == [_why("mike", MIKE)]

    def test_an_old_record_is_left_when_the_name_is_also_someone_elses(self, client: TestClient):
        left = _remove_sarah_from(client, ["sarah"], [_why("sarah")], mike_is_called="sarah")

        assert left.wanters == ["sarah"]
        assert left.why == [_why("sarah")]


class TestRemoveClearsWhatTheyFinishedFromSharedRows:
    def test_their_titles_leave_shared_refresh_records_and_queued_jobs(self, client: TestClient):
        def finished(user_id: int, title: str) -> dict:
            return {"user_id": user_id, "title": title, "year": 2020, "rating_key": 1, "at": "2026-12-26T10:00:00Z"}

        with client.app.state.sessions() as session:
            sarah = session.query(User).filter(User.slug == "sarah").one()
            mike = session.query(User).filter(User.slug == "mike").one()
            sarah.departed_at = datetime.now(UTC)
            uid = sarah.id
            row_id = session.query(Collection.id).first()[0]
            both = {"finishes": [finished(mike.id, "Heat"), finished(uid, "Dune")], "title": "Dune", "year": 2020}
            only = {"finishes": [finished(uid, "Dune")], "title": "Dune", "year": 2020}
            session.add_all(RowRefresh(collection_id=row_id, status="done", cause=cause) for cause in (both, only))
            session.add_all(
                Job(kind="rows.watch_refresh", status="done", payload={"account_id": account, "rating_key": 1})
                for account in (SARAH, MIKE)
            )
            session.commit()

        assert client.delete(f"/api/users/{uid}").status_code == 200

        with client.app.state.sessions() as session:
            left = session.query(RowRefresh).one()
            assert (left.cause["title"], len(left.cause["finishes"])) == ("Heat", 1)
            jobs = session.query(Job).filter(Job.kind == "rows.watch_refresh")
            assert [job.payload["account_id"] for job in jobs] == [MIKE]


class TestRemoveErasesWhatWasRecordedAboutAPerson:
    ERASED = (
        WatchedTitle,
        WatchSyncState,
        ThemeHistory,
        CollectionUserOverride,
        WatchEvent,
        WatchSession,
        RunLogLine,
        AgentRun,
        PickOffer,
        RowRefresh,
        WatchlistTitle,
    )

    def test_their_watching_and_personal_details_go_and_nobody_elses_do(self, client: TestClient):
        uid = _record(client)

        assert client.delete(f"/api/users/{uid}").status_code == 200

        with client.app.state.sessions() as session:
            mike = session.query(User).filter(User.slug == "mike").one()
            for model in self.ERASED:
                assert _remaining(session, model, uid, SARAH, "sarah") == 0, model.__name__
                assert _remaining(session, model, mike.id, MIKE, "mike") == 1, model.__name__
            user = session.get(User, uid)
            assert (user.nickname, user.friendly_name, user.avatar_url, user.prefs) == ("", "", "", {})
            assert (user.seerr_user_id, user.seerr_identity) == (0, None)
            candidate = session.query(RequestCandidate).one()
            assert (candidate.wanters, candidate.demand) == (["mike"], 1)
            assert [w["user"] for w in candidate.why] == ["mike"]

    def test_what_their_rows_and_an_uninstall_need_is_kept(self, client: TestClient):
        uid = _record(client)

        client.delete(f"/api/users/{uid}")

        with client.app.state.sessions() as session:
            user = session.get(User, uid)
            assert (user.slug, user.plex_account_id, user.group_code, user.manage_sharing) == ("sarah", SARAH, 5, False)
            assert session.query(RestrictionSnapshotRow).filter_by(user_id=uid).count() == 1


def test_every_table_keyed_to_a_person_says_whether_remove_keeps_it():
    """A new table with a foreign key to users.id must be put in one list or the other."""
    keyed = {
        table.name
        for table in Base.metadata.tables.values()
        if any(fk.column.table.name == "users" for fk in table.foreign_keys)
    }

    assert keyed == {model.__tablename__ for model in ERASED_BY_USER_ID + KEPT_BY_USER_ID}


def test_blocking_and_unblocking_a_title_are_both_on_the_audit_log(client: TestClient):
    with client.app.state.sessions() as session:
        uid = session.query(User).filter(User.slug == "sarah").one().id

    client.post(f"/api/users/{uid}/blocked-seeds", json={"tmdb_id": 949, "title": "Heat", "media_type": "movie"})
    client.delete(f"/api/users/{uid}/blocked-seeds/949")

    with client.app.state.sessions() as session:
        changes = [e.message for e in session.query(Event).filter_by(scope="users.update").order_by(Event.id)]
    entry = {"tmdb_id": 949, "title": "Heat", "media_type": "movie", "year": None}
    assert [(c["field"], c["before"], c["after"]) for c in changes] == [
        ("prefs.blocked_seeds", None, [entry]),
        ("prefs.blocked_seeds", [entry], []),
    ]


def test_removing_someone_takes_them_out_of_the_watchlist_state(client: TestClient):
    with client.app.state.sessions() as session:
        sarah = session.query(User).filter(User.slug == "sarah").one()
        sarah.departed_at = datetime.now(UTC)
        uid = sarah.id
        saved = {"baselined": {str(uid): "plex"}, "people": {str(uid): "private"}}
        SettingsStore(session, client.app.state.secrets).set(WATCHLIST_STATE_KEY, saved)
        session.commit()

    assert client.delete(f"/api/users/{uid}").status_code == 200

    with client.app.state.sessions() as session:
        left = SettingsStore(session, client.app.state.secrets).get(WATCHLIST_STATE_KEY)
    assert left == {"baselined": {}, "people": {}}
