"""`/api/users` routes where the person's state matters: who bulk enabling reaches, what an edit answers with,
and how a failed people sync is reported."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import PickRow, Run, RunUser, User
from tests.integration.conftest import sync_users

pytestmark = pytest.mark.integration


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
        assert patched == listed


class TestFailedSync:
    def test_a_failed_plextv_read_is_reported_as_the_error_it_was(self, client: TestClient, monkeypatch):
        async def refuse(_state):
            raise RuntimeError("plex.tv said no")

        monkeypatch.setattr("shortlist.server.services.user_sync.sync_users_from_state", refuse)

        r = sync_users(client)

        assert r.status_code == 502
        assert "plex.tv said no" in r.json()["detail"]
