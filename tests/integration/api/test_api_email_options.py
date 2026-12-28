"""A person's typed address and the "Stop these emails" link, through the API."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from shortlist.server.assistant.discovery import DiscoveryService
from shortlist.server.assistant_auth import Capability
from shortlist.server.db.models import Event, User
from shortlist.server.services.email import stop
from tests.unit.server.assistant.assistant_discovery_support import principal  # noqa: F401

ADDRESS = "sarah.typed@example.net"


def person(client, username: str = "sarah") -> dict:
    return next(u for u in client.get("/api/users").json() if u["username"] == username)


def events(client) -> list[tuple[str, dict]]:
    with client.app.state.sessions() as session:
        return [(event.scope, event.message) for event in session.query(Event)]


def change_user(client, user_id: int, **values) -> None:
    with client.app.state.sessions() as session:
        session.query(User).filter_by(id=user_id).update(values)
        session.commit()


def test_a_typed_address_is_saved_shown_to_the_owner_and_cleared(client):
    uid = person(client)["id"]

    assert client.patch(f"/api/users/{uid}", json={"email_address": f" {ADDRESS} "}).json()["email_address"] == ADDRESS
    assert person(client)["email_address"] == ADDRESS
    assert client.patch(f"/api/users/{uid}", json={"email_address": ""}).json()["email_address"] == ""


def test_something_that_is_not_an_address_is_refused(client):
    uid = person(client)["id"]

    response = client.patch(f"/api/users/{uid}", json={"email_address": "sarah, mike@example.com"})

    assert response.status_code == 422
    assert response.json()["detail"] == "That doesn't look like an email address."
    assert person(client)["email_address"] == ""


def test_the_audit_entry_says_an_address_was_set_and_not_which(client):
    uid = person(client)["id"]

    client.patch(f"/api/users/{uid}", json={"email_address": ADDRESS})

    entry = next(message for scope, message in events(client) if scope == "users.update")
    assert (entry["field"], entry["before"], entry["after"]) == ("email_address", False, True)
    assert ADDRESS not in str(events(client))


def test_the_assistants_people_list_holds_no_address(client, principal):  # noqa: F811
    client.patch(f"/api/users/{person(client)['id']}", json={"email_address": ADDRESS})
    allowed = replace(principal, capabilities=frozenset({Capability.PEOPLE_READ}))

    result = DiscoveryService(client.app.state).people(allowed)

    assert result.data["items"]
    assert ADDRESS not in result.model_dump_json()


def test_removing_a_person_clears_their_address(client):
    uid = person(client)["id"]
    change_user(client, uid, email_address=ADDRESS, departed_at=datetime.now(UTC))

    assert client.delete(f"/api/users/{uid}").status_code == 200

    with client.app.state.sessions() as session:
        assert session.get(User, uid).email_address is None


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("email.public_url", "ftp://shortlist.example.com"),
        ("email.public_url", "https://me:pw@shortlist.example.com"),
        ("email.public_url", "https://shortlist.example.com/?a=1"),
        ("email.public_url", "https://shortlist.example.com/#top"),
        ("email.public_url", "https://shortlist.example.com/a b"),
        ("email.public_url", "https://shortlist.example.com:port"),
        ("email.subject", "a\nb"),
        ("email.subject", "x" * 151),
        ("email.note", "x" * 601),
    ],
)
def test_an_unusable_value_is_refused(client, key, value):
    assert client.put("/api/settings", json={"values": {key: value}}).status_code == 422


def test_the_public_address_is_saved_without_its_trailing_slash(client):
    response = client.put("/api/settings", json={"values": {"email.public_url": "https://example.com/shortlist/"}})

    assert response.json()["email.public_url"] == "https://example.com/shortlist"


def test_the_preview_takes_a_typed_subject_and_message(client):
    uid = person(client)["id"]

    body = client.post("/api/email/preview", json={"user_id": uid, "subject": "Mine", "note": "Hi\nall"}).json()

    assert (body["subject"], body["note"]) == ("Mine", "Hi\nall")
    assert client.post("/api/email/preview", json={"user_id": uid, "note": "x" * 601}).status_code == 422


def _stop_path(client, user_id: int) -> str:
    with client.app.state.sessions() as session:
        account = session.get(User, user_id).plex_account_id
    return stop.stop_url(client.app.state, "http://testserver", account)


def test_opening_the_link_changes_nothing(client):
    uid = person(client)["id"]

    response = TestClient(client.app).get(_stop_path(client, uid))

    assert response.status_code == 200
    assert '<form method="post">' in response.text and "Stop the emails" in response.text
    assert "<script" not in response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Robots-Tag"] == "noindex"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert person(client)["email_picks"] is None
    assert events(client) == []


def test_pressing_it_switches_the_email_off_once_with_no_sign_in(client):
    sarah = person(client)
    anonymous = TestClient(client.app)
    path = _stop_path(client, sarah["id"])

    first = anonymous.post(path, data={"List-Unsubscribe": "One-Click"})
    second = anonymous.post(path)

    assert first.status_code == second.status_code == 200
    assert first.text == second.text
    assert "You won't get these emails any more." in first.text
    assert person(client)["email_picks"] is False
    stopped = [message for scope, message in events(client) if scope == "email.stopped"]
    assert stopped == [{"user_id": sarah["id"], "slug": "sarah"}]


def _stopped(client, uid: int) -> bool:
    return next(p for p in client.get("/api/email").json()["people"] if p["user_id"] == uid)["stopped"]


def test_the_owner_sees_who_stopped_it_until_the_owner_decides_again(client):
    uid = person(client)["id"]
    TestClient(client.app).post(_stop_path(client, uid))
    with client.app.state.sessions() as session:
        session.query(Event).delete()  # as the audit trail's own time limit does
        session.commit()
    assert _stopped(client, uid) is True

    for on in (True, False):
        assert client.patch(f"/api/users/{uid}", json={"email_picks": on}).status_code == 200
        assert _stopped(client, uid) is False


def test_a_stop_by_someone_the_owner_had_already_switched_off_is_still_seen(client):
    uid = person(client)["id"]
    client.patch(f"/api/users/{uid}", json={"email_picks": False})
    assert _stopped(client, uid) is False

    TestClient(client.app).post(_stop_path(client, uid))

    assert _stopped(client, uid) is True
    # Switching them on again is audited as that alone.
    client.patch(f"/api/users/{uid}", json={"email_picks": True})
    assert "email_stopped_at" not in str(events(client))


@pytest.mark.parametrize(
    "url", ["https://shortlist.example.com/settings/email", "https://shortlist.example.com/settings/"]
)
def test_an_address_copied_from_the_settings_page_loses_the_page(client, url):
    assert client.put("/api/settings", json={"values": {"email.public_url": url}}).status_code == 200

    assert client.get("/api/settings").json()["email.public_url"] == "https://shortlist.example.com"


@pytest.mark.parametrize("case", ["bad token", "removed", "unknown"])
def test_a_link_that_names_nobody_says_the_same_and_changes_nothing(client, case):
    uid = person(client)["id"]
    path = stop.stop_url(client.app.state, "http://testserver", 9999) if case == "unknown" else _stop_path(client, uid)
    if case == "bad token":
        path += "x"
    if case == "removed":
        change_user(client, uid, removed_at=datetime.now(UTC))
    anonymous = TestClient(client.app)

    for response in (anonymous.get(path), anonymous.post(path)):
        assert response.status_code == 400
        assert "This link doesn't work. Reply to the email and ask instead." in response.text

    assert events(client) == []
    with client.app.state.sessions() as session:
        assert session.get(User, uid).email_picks is None


def test_the_stop_token_is_kept_out_of_the_access_log():
    import logging

    from shortlist.server.main import _RedactSsoCallback

    args = ("client", "POST", "/base/api/email/stop?t=secret", "1.1", 200)
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "%s %s %s %s %s", args, None)

    _RedactSsoCallback().filter(record)

    assert record.args[2] == "/base/api/email/stop"


def test_a_server_named_settings_keeps_its_name(client):
    assert client.put("/api/settings", json={"values": {"email.public_url": "http://settings"}}).status_code == 200

    assert client.get("/api/settings").json()["email.public_url"] == "http://settings"
