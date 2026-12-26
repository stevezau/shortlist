"""Outlook: the code sign-in in every state, and sending with its tokens."""

from __future__ import annotations

import json
import smtplib
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
import respx
from loguru import logger

from shortlist.server.services.email import account, microsoft, sender
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services.email.account_support import Server, id_token, patch_smtp
from tests.unit.server.services.email.email_support import world

ADDRESS = "alex.address@example.com"
DEVICE = f"{microsoft.AUTHORITY}/devicecode"
TOKEN = f"{microsoft.AUTHORITY}/token"


@pytest.fixture
def clock(monkeypatch):
    now = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(microsoft, "monotonic", lambda: now.t)
    monkeypatch.setattr(microsoft, "CLIENT_ID", "app-id")
    return now


@pytest.fixture
def state(sessions, secrets):
    return SimpleNamespace(sessions=sessions, secrets=secrets)


@pytest.fixture
def mail(monkeypatch) -> Server:
    return patch_smtp(monkeypatch, Server())


def setting(state, key):
    with state.sessions() as session:
        return SettingsStore(session, state.secrets).get(key)


def tokens(**extra):
    body = {"access_token": "access-1", "refresh_token": "refresh-1", "id_token": id_token(email=ADDRESS)}
    return httpx.Response(200, json={**body, **extra})


def started(state, clock) -> dict:
    respx.post(DEVICE).respond(
        json={
            "device_code": "device-secret",
            "user_code": "ABCD1234",
            "verification_uri": "https://www.microsoft.com/link",
            "expires_in": 900,
            "interval": 5,
        }
    )
    answer = microsoft.start(state)
    clock.t += 5
    return answer


@respx.mock
def test_the_browser_gets_the_code_to_type_and_never_the_device_code(state, clock):
    answer = started(state, clock)

    assert answer == {"user_code": "ABCD1234", "verification_uri": "https://www.microsoft.com/link", "expires_in": 900}
    sent = parse_qs(respx.calls.last.request.content.decode())
    assert sent["scope"] == ["offline_access openid email https://outlook.office.com/SMTP.Send"]


@respx.mock
def test_a_finished_sign_in_is_tried_on_the_mail_server_and_saved(state, clock, mail):
    with state.sessions() as session:
        SettingsStore(session, state.secrets).set("email.server", "mail.example.com")
    started(state, clock)
    respx.post(TOKEN).mock(return_value=tokens())

    assert microsoft.check(state) == ("connected", "Connected.")

    assert mail.opened == [("smtp-mail.outlook.com", 587, "starttls")]
    assert mail.answers == [f"user={ADDRESS}\x01auth=Bearer access-1\x01\x01"]
    assert (setting(state, "email.provider"), setting(state, "email.from_address")) == ("outlook", ADDRESS)
    assert setting(state, "email.server") == ""
    assert json.loads(setting(state, account.MICROSOFT_KEY))["refresh_token"] == "refresh-1"
    assert microsoft.check(state)[0] == "failed"


@respx.mock
def test_the_address_falls_back_to_the_preferred_username(state, clock, mail):
    started(state, clock)
    respx.post(TOKEN).mock(return_value=tokens(id_token=id_token(preferred_username=ADDRESS)))

    assert microsoft.check(state)[0] == "connected"


@respx.mock
def test_no_address_from_microsoft_saves_nothing(state, clock, mail):
    started(state, clock)
    respx.post(TOKEN).mock(return_value=tokens(id_token="nonsense"))

    assert microsoft.check(state) == ("failed", "Microsoft didn't say which address this is. Try again.")
    assert setting(state, account.MICROSOFT_KEY) is None


@respx.mock
def test_a_mail_server_refusing_the_first_sign_in_saves_nothing_and_quotes_no_token(state, clock, mail):
    mail.token = "another"
    started(state, clock)
    respx.post(TOKEN).mock(return_value=tokens())
    lines: list[str] = []
    sink = logger.add(lines.append, level="TRACE", diagnose=False)
    try:
        status, message = microsoft.check(state)
    finally:
        logger.remove(sink)

    assert status == "failed"
    assert mail.answers[-1] == ""  # the 334 challenge is answered with an empty line
    assert "access-1" not in message + "".join(lines) and ADDRESS not in message + "".join(lines)
    assert setting(state, account.MICROSOFT_KEY) is None


@pytest.mark.parametrize(
    ("error", "status"),
    [
        ("authorization_pending", "waiting"),
        ("slow_down", "waiting"),
        ("expired_token", "failed"),
        ("authorization_declined", "failed"),
        ("bad_verification_code", "failed"),
    ],
)
@respx.mock
def test_each_answer_while_waiting(state, clock, error, status):
    started(state, clock)
    respx.post(TOKEN).respond(400, json={"error": error})

    assert microsoft.check(state)[0] == status
    assert (state.microsoft_code is not None) == (status == "waiting")


@respx.mock
def test_microsoft_is_not_asked_again_before_the_interval_and_slow_down_lengthens_it(state, clock):
    started(state, clock)
    route = respx.post(TOKEN).respond(400, json={"error": "slow_down"})

    microsoft.check(state)
    clock.t += 6
    microsoft.check(state)

    assert route.call_count == 1
    clock.t += 5
    microsoft.check(state)
    assert route.call_count == 2


@respx.mock
def test_an_expired_code_is_dropped_without_asking(state, clock):
    started(state, clock)
    route = respx.post(TOKEN)
    clock.t += 900

    assert microsoft.check(state)[0] == "failed"
    assert state.microsoft_code is None and not route.called


@respx.mock
def test_a_disconnect_while_microsoft_answers_is_not_undone(state, clock, mail):
    started(state, clock)

    def answer(request):
        account.disconnect(state)
        return tokens()

    respx.post(TOKEN).mock(side_effect=answer)

    assert microsoft.check(state)[0] == "failed"
    assert setting(state, account.MICROSOFT_KEY) is None


def outlook_world(sessions, secrets, monkeypatch):
    """The sender's world, connected through Outlook."""
    box = world(sessions, secrets, monkeypatch)
    mail = patch_smtp(monkeypatch, Server())
    with sessions() as session:
        account.save_microsoft_in_session(session, secrets, address=ADDRESS, refresh_token="refresh-0")
        session.commit()
    return box, mail


@respx.mock
def test_the_email_goes_through_outlooks_server_with_a_fresh_token(sessions, secrets, monkeypatch, clock):
    box, mail = outlook_world(sessions, secrets, monkeypatch)
    route = respx.post(TOKEN).mock(return_value=tokens())

    sender.run_email(box.state)

    assert len(mail.sent) == 2 and mail.logins == []
    assert parse_qs(route.calls.last.request.content.decode())["refresh_token"] == ["refresh-0"]


@respx.mock
def test_a_new_refresh_token_is_kept_even_when_the_send_then_fails(sessions, secrets, monkeypatch, clock):
    box, mail = outlook_world(sessions, secrets, monkeypatch)
    respx.post(TOKEN).mock(return_value=tokens(refresh_token="refresh-2"))

    def drop(message):
        raise smtplib.SMTPServerDisconnected("gone")

    mail.on_send = drop
    with pytest.raises(RuntimeError, match="broke while sending"):
        sender.run_email(box.state)

    assert json.loads(setting(box.state, account.MICROSOFT_KEY))["refresh_token"] == "refresh-2"


@pytest.mark.parametrize(
    ("response", "said"),
    [
        (httpx.Response(400, json={"error": "invalid_grant"}), "Microsoft signed Shortlist out."),
        (httpx.Response(401, json={}), "Microsoft signed Shortlist out."),
        (httpx.Response(503), "Couldn't reach Microsoft to sign in."),
        (httpx.Response(429), "Couldn't reach Microsoft to sign in."),
        (httpx.Response(400, json={"error": "invalid_client"}), "Microsoft refused the sign-in."),
    ],
)
@respx.mock
def test_no_access_token_stops_the_pass_and_records_nothing(sessions, secrets, monkeypatch, clock, response, said):
    box, mail = outlook_world(sessions, secrets, monkeypatch)
    respx.post(TOKEN).mock(return_value=response)

    with pytest.raises(RuntimeError, match=said):
        sender.run_email(box.state)

    assert mail.opened == [] and mail.sent == []


@respx.mock
def test_microsoft_unreachable_stops_the_pass(sessions, secrets, monkeypatch, clock):
    box, _ = outlook_world(sessions, secrets, monkeypatch)
    respx.post(TOKEN).mock(side_effect=httpx.ConnectError("refused"))

    with pytest.raises(RuntimeError, match="Couldn't reach Microsoft"):
        sender.run_email(box.state)


@respx.mock
def test_the_mail_server_refusing_the_token_says_microsoft_signed_out(sessions, secrets, monkeypatch, clock):
    box, mail = outlook_world(sessions, secrets, monkeypatch)
    mail.token = "another"
    respx.post(TOKEN).mock(return_value=tokens())

    with pytest.raises(RuntimeError, match=r"Microsoft signed Shortlist out\."):
        sender.run_email(box.state)
