"""`/api/users` routes where the person's state matters: who bulk enabling reaches, what an edit answers with,
and how a failed people sync is reported."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime

from fastapi.testclient import TestClient

from shortlist.server.db.models import PickRow, Run, RunUser, User
from shortlist.server.services.people.user_sync import PlexNotConnected
from tests.integration.conftest import post_user_sync


def _add_gone_people(client: TestClient, *, enabled: bool) -> None:
    """One person who left the Plex share and one the owner removed."""
    now = datetime.now(UTC)
    with client.app.state.sessions() as session:
        session.add(
            User(plex_account_id=555000300, username="departed", slug="departed", enabled=enabled, departed_at=now)
        )
        session.add(
            User(
                plex_account_id=555000400,
                username="removed",
                slug="removed",
                enabled=enabled,
                departed_at=now,
                removed_at=now,
            )
        )
        session.commit()


def _enabled(client: TestClient) -> dict[str, bool]:
    with client.app.state.sessions() as session:
        return {user.username: user.enabled for user in session.query(User)}


class TestBulkEnable:
    def test_enabling_everyone_leaves_departed_and_removed_people_off(self, client: TestClient):
        _add_gone_people(client, enabled=False)

        r = client.post("/api/users/set-enabled", json={"enabled": True})

        assert r.status_code == 200
        assert r.json()["updated"] == 2
        assert _enabled(client) == {"sarah": True, "mike": True, "departed": False, "removed": False}

    def test_disabling_everyone_still_reaches_someone_who_left_while_enabled(self, client: TestClient):
        _add_gone_people(client, enabled=True)

        r = client.post("/api/users/set-enabled", json={"enabled": False})

        assert r.status_code == 200
        # sarah, departed and removed were on; each has rows to remove.
        assert r.json()["cleaned"] == 3
        assert not any(_enabled(client).values())


class TestPatchAnswer:
    def test_an_edit_answers_with_the_same_activity_the_list_shows(self, client: TestClient):
        now = datetime.now(UTC)
        with client.app.state.sessions() as session:
            user = session.query(User).filter_by(username="sarah").one()
            run = Run(trigger="manual", status="ok", finished_at=now)
            session.add(run)
            session.flush()
            session.add(RunUser(run_id=run.id, user_id=user.id, status="ok"))
            session.add(
                PickRow(
                    user_id=user.id,
                    run_id=run.id,
                    tmdb_id=1,
                    media_type="movie",
                    rating_key=1,
                    rank=1,
                    title="Arrival",
                    collection_slug="picked",
                    watched_at=now,
                )
            )
            session.commit()
            user_id = user.id
        listed = next(u for u in client.get("/api/users").json() if u["id"] == user_id)

        patched = client.patch(f"/api/users/{user_id}", json={"nickname": ""}).json()

        assert listed["picks_watched_30d"] == 1
        assert patched == {**listed, "queued": False}


class TestFailedSync:
    def test_a_failed_plextv_read_is_reported_as_the_error_it_was(self, client: TestClient, monkeypatch):
        async def refuse(_state):
            raise RuntimeError("plex.tv said no")

        monkeypatch.setattr("shortlist.server.services.people.user_sync.sync_users_from_state", refuse)

        r = post_user_sync(client)

        assert r.status_code == 502
        assert "plex.tv said no" in r.json()["detail"]
        assert r.json()["detail"].endswith("Shortlist will try again.")

    def test_a_sync_with_no_plex_connected_is_not_reported_as_everyone_up_to_date(
        self, client: TestClient, monkeypatch
    ):
        async def not_connected(_state):
            raise PlexNotConnected("Plex is not connected yet")

        monkeypatch.setattr("shortlist.server.services.people.user_sync.sync_users_from_state", not_connected)

        r = post_user_sync(client)

        assert r.status_code == 409
        assert "Plex is not connected" in r.json()["detail"]


class TestAChangeThatHasNotReachedPlex:
    """The page words its toast from `queued`, so it must be true exactly while the job is still waiting."""

    def test_an_edit_and_turning_everyone_off_say_queued_while_a_run_holds_plex(self, client: TestClient, monkeypatch):
        sarah = next(u["id"] for u in client.get("/api/users").json() if u["username"] == "sarah")
        client.patch(f"/api/users/{sarah}", json={"enabled": True})

        async def busy(*_args, **_kwargs):
            return None

        monkeypatch.setattr("shortlist.server.services.jobs.drain_now", busy)

        patched = client.patch(f"/api/users/{sarah}", json={"enabled": False}).json()
        client.patch(f"/api/users/{sarah}", json={"enabled": True})
        everyone = client.post("/api/users/set-enabled", json={"enabled": False}).json()

        assert patched["queued"] is True
        assert everyone["queued"] is True

    def test_a_slow_plex_does_not_hold_the_page_and_the_work_still_finishes(self, client: TestClient, monkeypatch):
        """A reverse proxy gives up at 60 seconds, and the page then calls a saved change a failure."""
        from shortlist.server.services import jobs

        sarah = next(u["id"] for u in client.get("/api/users").json() if u["username"] == "sarah")
        client.patch(f"/api/users/{sarah}", json={"enabled": True})
        answered, finished = threading.Event(), threading.Event()

        async def slow(*_args, **_kwargs):
            await asyncio.to_thread(answered.wait, 30)
            finished.set()

        monkeypatch.setattr(jobs, "drain_now", slow)
        monkeypatch.setattr(jobs, "_ANSWER_WITHIN_S", 0.1)

        patched = client.patch(f"/api/users/{sarah}", json={"enabled": False})

        assert patched.status_code == 200
        assert patched.json()["queued"] is True
        assert not finished.is_set()
        answered.set()
        assert finished.wait(10)

    def test_an_edit_with_nothing_to_do_on_plex_is_not_queued(self, client: TestClient):
        sarah = next(u["id"] for u in client.get("/api/users").json() if u["username"] == "sarah")

        assert client.patch(f"/api/users/{sarah}", json={"request_tag": "x"}).json()["queued"] is False
