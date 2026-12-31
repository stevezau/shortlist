"""A person's typed address and the "Stop these emails" link, through the API."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.clients.plextv import MailContact
from shortlist.server.assistant.discovery import DiscoveryService
from shortlist.server.assistant_auth import Capability
from shortlist.server.db.models import Event, User
from shortlist.server.services.email import recipients, sender, stop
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


@pytest.mark.parametrize(
    ("typed", "detail"),
    [
        ("sarah", "That doesn't look like an email address."),
        (
            "sarah, mike@example.com",
            "One of those doesn't look like an email address. Use up to 5, with ; between them.",
        ),
        (
            "a@example.com;\r\nBcc: b@example.com",
            "One of those doesn't look like an email address. Use up to 5, with ; between them.",
        ),
        (
            "; ".join(f"p{n}@example.com" for n in range(6)),
            "One of those doesn't look like an email address. Use up to 5, with ; between them.",
        ),
    ],
)
def test_something_that_is_not_an_address_is_refused(client, typed, detail):
    uid = person(client)["id"]

    response = client.patch(f"/api/users/{uid}", json={"email_address": typed})

    assert response.status_code == 422
    assert response.json()["detail"] == detail
    assert "example.com" not in response.json()["detail"]
    assert person(client)["email_address"] == ""


def test_several_addresses_are_saved_as_one_tidy_list_and_masked_on_the_email_page(client, monkeypatch):
    uid = person(client)["id"]
    typed = " joe@example.com ,debra@example.com; JOE@example.com;"

    saved = client.patch(f"/api/users/{uid}", json={"email_address": typed})

    assert saved.json()["email_address"] == "joe@example.com; debra@example.com"
    assert person(client)["email_address"] == "joe@example.com; debra@example.com"
    monkeypatch.setattr(
        recipients,
        "PlexTvClient",
        lambda *args, **kwargs: SimpleNamespace(mail_contacts=lambda **_: {555000100: MailContact("")}),
    )
    client.put("/api/settings", json={"values": {"plex.token": "tok"}})
    listed = next(p for p in client.get("/api/email").json()["people"] if p["user_id"] == uid)
    assert listed["address"] == "j***@example.com, d***@example.com"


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
        ("email.note", "x" * 1501),
        ("email.intro", "x" * 601),
    ],
)
def test_an_unusable_value_is_refused(client, key, value):
    assert client.put("/api/settings", json={"values": {key: value}}).status_code == 422


def test_the_public_address_is_saved_without_its_trailing_slash(client):
    response = client.put("/api/settings", json={"values": {"email.public_url": "https://example.com/shortlist/"}})

    assert response.json()["email.public_url"] == "https://example.com/shortlist"


def test_the_preview_shows_the_stop_link_a_typed_web_address_adds_and_links_it_nowhere(client):
    uid = person(client)["id"]

    def page(**typed) -> str:
        return client.post("/api/email/preview", json={"user_id": uid, **typed}).json()["html"]

    assert "Stop these emails" not in page()
    assert '<a href="#"' in page(public_url="https://shortlist.example.com")
    assert "shortlist.example.com" not in page(public_url="https://shortlist.example.com")


def test_the_preview_takes_a_typed_subject_and_message(client):
    uid = person(client)["id"]

    body = client.post("/api/email/preview", json={"user_id": uid, "subject": "Mine", "note": "Hi\nall"}).json()

    assert body["subject"] == "Mine"
    assert ">Hi</p>" in body["html"] and ">all</p>" in body["html"]
    assert client.post("/api/email/preview", json={"user_id": uid, "note": "x" * 1501}).status_code == 422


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


def test_sending_now_queues_one_send_to_known_people(client, monkeypatch):
    uid = person(client)["id"]
    assert client.post("/api/email/send", json={"user_ids": [uid]}).json()["detail"].startswith("Connect your email")

    monkeypatch.setattr(sender.EmailConfig, "connected_as", "films@example.org")
    assert client.post("/api/email/send", json={"user_ids": []}).status_code == 422
    assert client.post("/api/email/send", json={"user_ids": [uid, 9999]}).status_code == 409
    queued = []

    async def run_now(state, kind, payload, *, background):
        queued.append((kind, payload["user_ids"], bool(payload["send"]), background))
        return SimpleNamespace(id=7)

    monkeypatch.setattr("shortlist.server.api.email.run_now", run_now)
    sent = client.post("/api/email/send", json={"user_ids": [uid, uid]})
    assert sent.status_code == 202 and sent.json() == {"job_id": 7}
    assert queued == [("email.send", [uid], True, True)]


def test_a_shown_name_is_saved_trimmed_and_cleared(client):
    uid = person(client)["id"]

    saved = client.patch(f"/api/users/{uid}", json={"shown_name": " Kate "}).json()

    assert saved["shown_name"] == "Kate"
    assert person(client)["shown_name"] == "Kate"
    assert client.patch(f"/api/users/{uid}", json={"shown_name": ""}).json()["shown_name"] == ""


@pytest.mark.parametrize("typed", ["Kate\r\nBcc: someone", "Kate\x00", "K" * 61])
def test_a_name_that_cannot_go_in_a_title_or_a_mail_header_is_refused(client, typed):
    uid = person(client)["id"]

    assert client.patch(f"/api/users/{uid}", json={"shown_name": typed}).status_code == 422
    assert person(client)["shown_name"] == ""


def test_the_audit_entry_says_a_name_was_set_and_not_which(client):
    uid = person(client)["id"]

    client.patch(f"/api/users/{uid}", json={"shown_name": "Katherine"})

    entry = next(message for scope, message in events(client) if scope == "users.update")
    assert (entry["field"], entry["before"], entry["after"]) == ("shown_name", False, True)
    assert "Katherine" not in str(events(client))


def test_removing_a_person_clears_their_shown_name(client):
    uid = person(client)["id"]
    change_user(client, uid, shown_name="Kate", departed_at=datetime.now(UTC))

    assert client.delete(f"/api/users/{uid}").status_code == 200

    with client.app.state.sessions() as session:
        assert session.get(User, uid).shown_name is None


def test_the_list_says_what_each_person_is_called_where(client):
    uid = person(client)["id"]
    change_user(client, uid, nickname="Sal")
    client.put("/api/settings", json={"values": {"email.user_name": "shortlist", "row.user_name": "username"}})

    called = person(client)["called"]

    assert (called["screens"]["name"], called["screens"]["source"]) == ("Sal", "nickname")
    assert (called["rows"]["name"], called["rows"]["order"]) == ("sarah", ["shown_name", "username"])
    assert (called["emails"]["name"], called["emails"]["source"]) == ("Sal", "nickname")
