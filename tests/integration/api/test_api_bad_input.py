"""Input no page sends is the caller's mistake, never a 500."""

from __future__ import annotations

import sqlite3

import pytest
from loguru import logger
from sqlalchemy.exc import OperationalError

from shortlist.engine.clients.http_retry import DISK_FULL
from shortlist.server.settings_store import SettingsStore

JSON = {"content-type": "application/json"}


def test_a_body_with_nan_is_refused(client):
    response = client.post("/api/collections", content=b'{"size": NaN}', headers=JSON)

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][0] == "body"


def test_an_id_the_database_cannot_hold_is_refused(client):
    lines: list[str] = []
    sink = logger.add(lines.append, level="WARNING", diagnose=False)
    try:
        response = client.patch(f"/api/collections/{10**24}", json={"name": "a"})
    finally:
        logger.remove(sink)

    assert response.status_code == 422
    assert "a number too large" in "".join(lines) and "Traceback" in "".join(lines)
    assert response.json() == {"detail": "That number is too large. Enter a smaller one."}


def test_an_id_the_database_cannot_hold_is_refused_by_a_page_that_reads_plex(client):
    assert client.put(f"/api/collections/{10**24}/up-next", json={"theme_id": 1, "user_id": 1}).status_code == 422


def test_a_blocked_title_no_database_could_look_up_is_never_saved(client):
    """It would be looked up again on every run for that person."""
    user = client.get("/api/users").json()[0]["id"]

    assert client.post(f"/api/users/{user}/blocked-seeds", json={"tmdb_id": 2**63}).status_code == 422
    assert client.get(f"/api/users/{user}/history-mix").status_code != 500


def test_half_an_emoji_is_never_saved(client):
    """Once saved, it would stop the settings page from opening."""
    response = client.put(
        "/api/settings",
        content=b'{"values": {"email.note": "Hi \\ud83d"}}',
        headers=JSON,
    )

    assert response.status_code == 422
    assert "half a character" in response.json()["detail"][0]["msg"]
    assert client.get("/api/settings").status_code == 200


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/collections", b'{"name": "Films \\ud83d"}'),
        ("/api/users/1/blocked-seeds", b'{"tmdb_id": 1, "title": "Films \\ud83d"}'),
        ("/api/settings/curator/models", b'{"provider": "\\ud83d"}'),
    ],
)
def test_half_an_emoji_is_refused_everywhere(client, path, body):
    assert client.post(path, content=body, headers=JSON).status_code == 422


def test_a_row_name_too_long_to_edit_is_too_long_to_rename(client):
    row = client.get("/api/collections").json()[0]["id"]

    response = client.post(f"/api/collections/{row}/rename", json={"name_template": "a" * 5000})

    assert response.status_code == 422


def test_a_default_row_title_too_long_to_rename_is_refused(client):
    response = client.put("/api/settings", json={"values": {"row.name_template": "a" * 5000}})

    assert response.status_code == 422
    assert "at most 512 characters" in response.json()["detail"]


def test_a_backup_name_no_disk_could_hold_is_refused(client):
    assert client.post("/api/system/backups/restore", json={"name": "a" * 5000}).status_code in (400, 404, 422)


def test_a_change_the_disk_has_no_room_for_says_so(client, monkeypatch):
    def full(*_args, **_kwargs):
        raise OperationalError("UPDATE settings", ("a value",), sqlite3.OperationalError("database or disk is full"))

    monkeypatch.setattr(SettingsStore, "set_in_transaction", full)

    response = client.put("/api/settings", json={"values": {"row.size": 12}})

    assert (response.status_code, response.json()) == (507, {"detail": DISK_FULL})
