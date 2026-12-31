"""The email settings, its status and each person's switch, through the API."""

from __future__ import annotations

import httpx
import pytest

from shortlist.engine.clients.plextv import MailContact
from shortlist.server.services.email import recipients, sender
from shortlist.server.settings_store import SettingsStore

_READY = {
    "requests.enabled": True,
    "requests.watchlist_mode": "wait",
    "email.server": "127.0.0.1",
    "email.from_address": "films@example.org",
}


def save(client, **values):
    return client.put("/api/settings", json={"values": values})


def stored(client, key: str):
    with client.app.state.sessions() as session:
        return SettingsStore(session, client.app.state.secrets).get(key)


def test_the_email_cannot_be_switched_on_while_watchlist_requests_are_off(client):
    response = save(client, **{**_READY, "requests.watchlist_mode": "off", "email.enabled": True})

    assert response.status_code == 422
    assert "First choose what happens under Watchlist requests" in response.json()["detail"]


def test_it_cannot_be_switched_on_without_a_server(client):
    response = save(client, **{**_READY, "email.server": "", "email.enabled": True})

    assert response.status_code == 422


def test_the_password_is_redacted_and_cleared_when_the_server_moves(client):
    assert save(client, **{**_READY, "email.password": "hunter2"}).json()["email.password"] != "hunter2"

    save(client, **{"email.password": "•••••", "email.from_name": "Films"})
    assert stored(client, "email.password") == "hunter2"

    save(client, **{"email.password": "•••••", "email.server": "127.0.0.2"})
    assert stored(client, "email.password") == ""


def test_the_page_opens_quickly_while_plex_tv_is_down(client, monkeypatch):
    asked = []

    class Down:
        def __init__(self, token, machine_id, **options):
            asked.append(options)

        def mail_contacts(self, **options):
            asked.append(options)
            raise httpx.ConnectTimeout("no answer")

    monkeypatch.setattr(recipients, "PlexTvClient", Down)
    save(client, **{"plex.token": "tok"})

    page = client.get("/api/email").json()

    assert page["addresses_read"] is False
    assert page["people"]
    assert asked == [{"timeout": recipients._PAGE_TIMEOUT_S}, {"attempts": 1}]


def test_a_metadata_address_is_refused(client):
    assert save(client, **{"email.server": "169.254.169.254"}).status_code == 422


def test_a_persons_switch_is_saved(client):
    person = client.get("/api/users").json()[0]
    assert person["email_picks"] is None

    response = client.patch(f"/api/users/{person['id']}", json={"email_picks": True})

    assert response.json()["email_picks"] is True
    assert client.patch(f"/api/users/{person['id']}", json={"email_picks": False}).json()["email_picks"] is False


def test_the_status_holds_no_whole_address(client, monkeypatch):
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("plex.token", "token")
    monkeypatch.setattr(
        recipients,
        "addresses",
        lambda state, token, wanted, **_: {p.account_id: MailContact("sarah.jane@example.com") for p in wanted},
    )

    response = client.get("/api/email")

    assert response.json()["people"][0]["address"] == "s***@example.com"
    assert "sarah.jane" not in response.text


@pytest.mark.parametrize("rated", [False, True])
def test_someone_without_an_address_has_none_and_keeps_their_age_limit(client, monkeypatch, rated):
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("plex.token", "token")
    monkeypatch.setattr(
        recipients,
        "addresses",
        lambda state, token, wanted, **_: {p.account_id: MailContact("", rated) for p in wanted},
    )

    person = client.get("/api/email").json()["people"][0]

    assert (person["address"], person["restricted"]) == (None, rated)


@pytest.mark.parametrize(("cron", "shown"), [("0 6 * * *", "06:00"), ("45 17 * * 1", "17:45")])
def test_the_status_says_what_time_the_email_goes(client, cron, shown):
    assert save(client, **{"email.send_cron": cron}).status_code == 200

    assert client.get("/api/email").json()["send_time"] == shown


def test_the_status_names_the_sender_used_while_the_name_is_empty(client, monkeypatch):
    monkeypatch.setattr(sender, "server_name", lambda state, **_: "Den")
    assert client.get("/api/email").json()["default_sender_name"] == "Den"

    monkeypatch.setattr(sender, "server_name", lambda state, **_: "")
    assert client.get("/api/email").json()["default_sender_name"] == "Shortlist"


_CONNECTED = {**_READY, "email.provider": "other"}
_NO_REQUESTS = {**_CONNECTED, "requests.enabled": False, "requests.watchlist_mode": "off"}
_OVERSEERR = {"email.request_in": "overseerr", "requests.enabled": True}


@pytest.mark.parametrize(
    ("change", "refused"),
    [
        ({"email.ready_count": 3, "email.count": 0}, None),
        ({"email.ready_count": 0, "email.count": 0}, "Choose at least one title"),
        ({"email.ready_count": 3, "email.count": 3}, "Turn on Find missing titles first"),
        ({"email.request_in": "overseerr"}, "Turn on Find missing titles first"),
        (_OVERSEERR, "Enter the web address of Overseerr first"),
        ({**_OVERSEERR, "email.overseerr_url": "https://requests.example.com"}, None),
    ],
)
def test_what_switching_the_email_on_needs_follows_what_it_holds(client, change, refused):
    response = save(client, **{**_NO_REQUESTS, **change, "email.enabled": True})

    assert response.status_code == (422 if refused else 200)
    if refused:
        assert refused in response.json()["detail"]


def test_an_email_that_is_on_cannot_be_changed_to_one_that_could_not_be_sent(client):
    assert save(client, **{**_CONNECTED, "email.enabled": True}).status_code == 200

    refused = save(client, **{"email.request_in": "overseerr"})

    assert refused.status_code == 422 and "web address of Overseerr" in refused.json()["detail"]
    assert save(client, **{"email.count": 0}).status_code == 422
    assert save(client, **{"email.subject": "Films"}).status_code == 200


@pytest.mark.parametrize(
    ("pasted", "saved"),
    [
        ("https://requests.example.com/", "https://requests.example.com"),
        ("https://requests.example.com/login", "https://requests.example.com"),
        ("https://requests.example.com/base/discover/movies/", "https://requests.example.com/base"),
        ("https://requests.example.com/movie/949", "https://requests.example.com"),
        ("https://movie.example.com", "https://movie.example.com"),
        ("https://example.com/requests", "https://example.com/requests"),
        ("http://login", "http://login"),
        ("https://discover/movie/5", "https://discover"),
    ],
)
def test_an_overseerr_address_copied_from_one_of_its_pages_loses_the_page(client, pasted, saved):
    assert save(client, **{"email.overseerr_url": pasted}).json()["email.overseerr_url"] == saved


def test_the_preview_takes_the_choices_that_are_not_saved_yet(client):
    person = client.get("/api/users").json()[0]["id"]

    def preview(**chosen):
        return client.post("/api/email/preview", json={"user_id": person, **chosen})

    overseerr = preview(request_in="overseerr").json()
    assert "Request it</a>" in overseerr["html"] and overseerr["standard_ask_button"] == "Request it"
    ready_only = preview(count=0, ready_count=2).json()
    assert "Watch on Plex</a>" in ready_only["html"] and ready_only["standard_ready_button"] == "Watch on Plex"
    assert "Picked for you, and ready to play on" in ready_only["html"]
    assert (ready_only["standard_ready_heading"], ready_only["standard_ask_heading"]) == (
        "Ready to watch",
        "Request these",
    )
    typed = preview(count=0, ready_count=2, ready_heading="New here", ready_button="Play").json()["html"]
    assert ">New here</h2>" in typed and ">Play</a>" in typed
    assert preview(ready_count=9).status_code == preview(request_in="else").status_code == 422


@pytest.mark.parametrize("key", ["email.on_request", "email.on_ready"])
def test_an_email_about_requests_needs_an_account_and_not_the_picks_email(client, key):
    refused = save(client, **{key: True})
    assert refused.status_code == 422 and "Connect your email account first" in refused.json()["detail"]

    assert save(client, **{**_CONNECTED, key: True}).status_code == 200
    assert stored(client, key) is True and stored(client, "email.enabled") is False
