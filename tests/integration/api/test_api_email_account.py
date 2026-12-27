"""Connecting and disconnecting the email account through the API."""

from __future__ import annotations

import ssl

import pytest
from loguru import logger

from shortlist.server.db.models import Event
from shortlist.server.services.email import microsoft, transport
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services.email.account_support import Server, patch_smtp

ADDRESS = "alex.address@example.com"
APP_PASSWORD = "abcdefghijklmnop"


@pytest.fixture
def mail(monkeypatch) -> Server:
    monkeypatch.delenv("SHORTLIST_DRY_RUN", raising=False)
    return patch_smtp(monkeypatch, Server())


def stored(client, key: str):
    with client.app.state.sessions() as session:
        return SettingsStore(session, client.app.state.secrets).get(key)


def put(client, **values):
    return client.put("/api/settings", json={"values": values})


def connect(client, **body):
    return client.post(
        "/api/email/connect", json={"provider": "gmail", "address": ADDRESS, "password": APP_PASSWORD, **body}
    ).json()


@pytest.mark.parametrize(
    ("provider", "server"),
    [
        ("gmail", ("smtp.gmail.com", 465, "tls")),
        ("yahoo", ("smtp.mail.yahoo.com", 465, "tls")),
        ("icloud", ("smtp.mail.me.com", 587, "starttls")),
        ("aol", ("smtp.aol.com", 465, "tls")),
    ],
)
def test_each_provider_signs_in_to_its_own_server_with_the_whole_address(client, mail, provider, server):
    assert connect(client, provider=provider) == {"ok": True, "message": "Connected."}

    assert mail.opened == [server]
    assert mail.logins == [(ADDRESS, APP_PASSWORD)]
    status = client.get("/api/email").json()
    assert (status["provider"], status["connected_as"]) == (provider, ADDRESS)


def test_the_gaps_a_copy_brings_are_taken_out_of_an_app_password(client, mail):
    assert connect(client, password=" abcd efgh\u00a0ijkl-mnop\n")["ok"]

    assert stored(client, "email.password") == APP_PASSWORD


def test_apples_hyphens_are_part_of_its_password(client, mail):
    mail.password = "abcd-efgh-ijkl-mnop"

    assert connect(client, provider="icloud", password="abcd-efgh-ijkl-mnop ")["ok"]


def test_a_normal_gmail_password_is_refused_before_connecting(client, mail):
    result = connect(client, password="Summer2024!")

    assert not result["ok"] and result["message"].startswith("That looks like your normal password.")
    assert mail.opened == []


def test_a_refused_sign_in_names_the_fix_and_saves_nothing(client, mail):
    mail.password = "something else"

    result = connect(client)

    assert result == {"ok": False, "message": "Gmail refused the app password. Make a new one and paste it again."}
    assert not stored(client, "email.password")
    assert (stored(client, "email.provider"), stored(client, "email.from_address")) == ("", "")


def test_no_password_or_address_reaches_a_response_log_or_audit(client, mail):
    lines: list[str] = []
    sink = logger.add(lines.append, level="TRACE", diagnose=False)
    try:
        mail.password = "nope"
        refused = client.post(
            "/api/email/connect", json={"provider": "gmail", "address": ADDRESS, "password": APP_PASSWORD}
        )
        mail.password = APP_PASSWORD
        connect(client)
    finally:
        logger.remove(sink)

    assert APP_PASSWORD not in refused.text and ADDRESS not in refused.text
    assert APP_PASSWORD not in "".join(lines) and ADDRESS not in "".join(lines)
    assert APP_PASSWORD not in client.get("/api/email").text + client.get("/api/settings").text
    with client.app.state.sessions() as session:
        events = [e.message for e in session.query(Event).filter_by(scope="email.connect")]
    assert events == [{"provider": "gmail"}]


def test_a_blank_password_keeps_the_saved_one_for_the_same_account_only(client, mail):
    connect(client)

    assert connect(client, password="")["ok"]
    assert connect(client, password="", address="sam.address@example.com") == {
        "ok": False,
        "message": "Paste the app password.",
    }
    assert connect(client, password="", provider="yahoo")["ok"] is False


def test_a_saved_password_is_never_sent_to_another_server_typed_by_the_owner(client, mail):
    typed = {"provider": "other", "server": "mail.example.com", "port": 587, "security": "starttls"}
    mail.password = "secret pass"
    assert connect(client, **typed, username="alex", password="secret pass")["ok"]
    mail.logins.clear()

    connect(client, **{**typed, "server": "elsewhere.example.com"}, username="alex", password="")

    assert mail.logins == [("alex", "")]


def test_a_kept_password_is_signed_in_with_even_when_the_user_name_was_cleared(client, mail):
    typed = {"provider": "other", "server": "mail.example.com", "port": 587, "security": "starttls"}
    mail.password = "secret pass"
    assert connect(client, **typed, password="secret pass")["ok"]
    mail.logins.clear()

    assert connect(client, **typed, username="", password="")["ok"]

    assert mail.logins == [(ADDRESS, "secret pass")]
    assert stored(client, "email.username") == ADDRESS


def test_a_server_that_takes_no_sign_in_connects_without_the_password_saved_earlier(client, mail):
    typed = {"provider": "other", "server": "mail.example.com", "port": 587, "security": "starttls"}
    mail.password = "secret pass"
    assert connect(client, **typed, password="secret pass")["ok"]
    mail.offers_sign_in = False

    assert connect(client, **typed, username="", password="")["ok"]

    assert (stored(client, "email.username"), stored(client, "email.password")) == ("", "")


def test_a_password_typed_for_a_server_that_takes_none_is_an_error(client, mail):
    mail.offers_sign_in = False
    typed = {"provider": "other", "server": "mail.example.com", "port": 587, "security": "starttls"}

    answer = connect(client, **typed, username="alex", password="secret pass")

    assert not answer["ok"] and "user name" in answer["message"]


def test_a_provider_leaves_no_other_mail_server_beside_its_password(client, mail):
    mail.password = "secret pass"
    assert connect(client, provider="other", server="mail.example.com", password="secret pass")["ok"]
    mail.password = APP_PASSWORD

    assert connect(client)["ok"]

    assert (stored(client, "email.server"), stored(client, "email.username")) == ("", "")


def test_an_other_account_saves_what_the_owner_typed(client, mail):
    mail.password = "secret pass"

    result = connect(
        client, provider="other", server="mail.example.com", port=25, security="none", password="secret pass"
    )

    assert result["ok"]
    assert mail.opened == [("mail.example.com", 25, "none")]
    assert mail.logins == [(ADDRESS, "secret pass")]
    saved = [stored(client, f"email.{key}") for key in ("server", "port", "security", "username")]
    assert saved == ["mail.example.com", 25, "none", ADDRESS]


def test_a_server_typed_before_providers_reads_as_other_and_is_unchanged(client, mail):
    put(client, **{"email.server": "127.0.0.1", "email.from_address": ADDRESS})

    status = client.get("/api/email").json()

    assert (status["provider"], status["connected_as"]) == ("other", ADDRESS)
    assert stored(client, "email.server") == "127.0.0.1"


def test_outlook_is_offered_only_with_a_client_id(client, mail, monkeypatch):
    assert "outlook" not in [p["id"] for p in client.get("/api/email").json()["providers"]]
    assert client.post("/api/email/microsoft/start").status_code == 404

    monkeypatch.setattr(microsoft, "CLIENT_ID", "app-id")
    offered = {p["id"]: p for p in client.get("/api/email").json()["providers"]}
    assert offered["outlook"] == {"id": "outlook", "name": "Outlook or Hotmail", "how": "sign_in", "password_url": None}
    assert offered["other"]["how"] == "manual"


def test_connecting_works_in_safe_mode(client, mail, monkeypatch):
    monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")

    assert connect(client)["ok"]
    assert mail.sent == []


def test_the_email_can_be_switched_on_once_a_provider_is_connected(client, mail):
    wait = {"requests.enabled": True, "requests.watchlist_mode": "wait"}
    refused = put(client, **wait, **{"email.provider": "gmail", "email.enabled": True})
    assert refused.status_code == 422

    connect(client)

    assert put(client, **wait, **{"email.enabled": True}).status_code == 200


def test_the_email_stays_off_while_a_typed_server_is_missing_its_password(client, mail):
    wait = {"requests.enabled": True, "requests.watchlist_mode": "wait"}
    typed = {
        "email.provider": "other",
        "email.server": "mail.example.com",
        "email.from_address": ADDRESS,
        "email.username": "alex",
    }

    refused = put(client, **wait, **typed, **{"email.enabled": True})

    assert refused.status_code == 422
    assert put(client, **wait, **typed, **{"email.password": "p", "email.enabled": True}).status_code == 200


def test_moving_provider_through_settings_clears_the_app_password(client, mail):
    connect(client)

    put(client, **{"email.provider": "yahoo"})

    assert stored(client, "email.password") == ""


def test_disconnect_forgets_the_account_and_switches_the_email_off(client, mail):
    connect(client)
    put(client, **{"requests.enabled": True, "requests.watchlist_mode": "wait", "email.enabled": True})

    assert client.post("/api/email/disconnect").json()["ok"]

    status = client.get("/api/email").json()
    assert (status["provider"], status["connected_as"]) == ("", None)
    assert stored(client, "email.password") == ""
    assert stored(client, "email.enabled") is False
    with client.app.state.sessions() as session:
        assert session.query(Event).filter_by(scope="email.disconnect").count() == 1


def test_disconnecting_a_hand_typed_server_reads_as_not_connected(client, mail):
    mail.password = "p"
    connect(client, provider="other", server="mail.example.com", password="p")

    client.post("/api/email/disconnect")

    assert client.get("/api/email").json()["provider"] == ""


def test_an_untrusted_certificate_says_what_to_do(client, mail, monkeypatch):
    def refuse(*args, **kwargs):
        raise ssl.SSLCertVerificationError("certificate verify failed: self-signed certificate")

    monkeypatch.setattr(transport.smtplib, "SMTP_SSL", refuse)

    assert connect(client) == {
        "ok": False,
        "message": (
            "Shortlist doesn't trust the mail server's certificate. "
            "Check the server's name, or give it a certificate from a public authority."
        ),
    }
