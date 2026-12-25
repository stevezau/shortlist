"""Rule 10: an audit row for something a person did says who did it."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import Event, User
from tests.integration.conftest import OWNER_ID

pytestmark = pytest.mark.integration

OWNER_IN_A_BROWSER = ("browser", OWNER_ID)


def _actors(client: TestClient, scope: str) -> list[tuple]:
    with client.app.state.sessions() as session:
        messages = [e.message for e in session.query(Event).filter_by(scope=scope)]
    return [(m.get("actor", {}).get("via"), m.get("actor", {}).get("account_id")) for m in messages]


def _user_id(client: TestClient, slug: str) -> int:
    with client.app.state.sessions() as session:
        return session.query(User).filter_by(slug=slug).one().id


def test_changing_a_person_records_who(client: TestClient):
    assert client.patch(f"/api/users/{_user_id(client, 'sarah')}", json={"nickname": "Sal"}).status_code == 200

    assert _actors(client, "users.update") == [OWNER_IN_A_BROWSER]


def test_turning_everyone_off_records_who(client: TestClient):
    assert client.post("/api/users/set-enabled", json={"enabled": False}).status_code == 200

    assert set(_actors(client, "users.update")) == {OWNER_IN_A_BROWSER}


def test_blocking_a_title_records_who(client: TestClient):
    path = f"/api/users/{_user_id(client, 'sarah')}/blocked-seeds"
    body = {"tmdb_id": 949, "title": "Heat", "media_type": "movie"}
    assert client.post(path, json=body).status_code == 200
    assert client.delete(f"{path}/949").status_code == 200

    assert _actors(client, "users.update") == [OWNER_IN_A_BROWSER] * 2


def test_removing_a_person_records_who(client: TestClient):
    uid = _user_id(client, "sarah")
    with client.app.state.sessions() as session:
        session.get(User, uid).departed_at = datetime.now(UTC)
        session.commit()

    assert client.delete(f"/api/users/{uid}").status_code == 200

    assert _actors(client, "user.removed") == [OWNER_IN_A_BROWSER]


def test_changing_a_rows_poster_and_ai_instructions_records_who(client: TestClient):
    rid = client.post("/api/collections", json={"name": "Audited Row"}).json()["id"]
    patch = {
        "name": "Audited Row",
        "poster": {"mode": ""},
        "ai_instructions": {"mode": "add", "text": "No kids films."},
    }

    assert client.patch(f"/api/collections/{rid}", json=patch).status_code == 200

    assert _actors(client, "collection.poster") == [OWNER_IN_A_BROWSER]
    assert _actors(client, "collection.ai_instructions") == [OWNER_IN_A_BROWSER]
