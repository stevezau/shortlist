"""Which mail server an address uses, and the limits on asking Mozilla."""

from __future__ import annotations

import httpx
import pytest
import respx

from shortlist.server import net_guard
from shortlist.server.services.email import lookup, microsoft

URL = f"{lookup.AUTOCONFIG_URL}example.com"


@pytest.fixture(autouse=True)
def no_dns(monkeypatch):
    def unresolved(*args, **kwargs):
        raise OSError

    monkeypatch.setattr(net_guard.socket, "getaddrinfo", unresolved)


def config(*servers: str, doctype: str = "") -> str:
    body = f"<clientConfig><emailProvider>{''.join(servers)}</emailProvider></clientConfig>"
    return f"<?xml version='1.0'?>{doctype}{body}"


def server(host: str = "smtp.example.com", socket: str = "STARTTLS", auth: str = "password-cleartext") -> str:
    return (
        f"<outgoingServer type='smtp'><hostname>{host}</hostname><port>587</port><socketType>{socket}</socketType>"
        f"<username>%EMAILLOCALPART%</username><authentication>{auth}</authentication></outgoingServer>"
    )


@pytest.mark.parametrize(
    ("domain", "host"),
    [
        ("gmail.com", "smtp.gmail.com"),
        ("googlemail.com", "smtp.gmail.com"),
        ("yahoo.com.au", "smtp.mail.yahoo.com"),
        ("ymail.com", "smtp.mail.yahoo.com"),
        ("me.com", "smtp.mail.me.com"),
        ("mac.com", "smtp.mail.me.com"),
        ("aol.com", "smtp.aol.com"),
    ],
)
@respx.mock
def test_a_known_domain_is_answered_without_asking_anyone(domain, host):
    assert lookup.server_for(f"alex@{domain}")["server"] == host
    assert not respx.calls


@respx.mock
def test_an_outlook_address_has_no_server_to_type_a_password_for(monkeypatch):
    monkeypatch.setattr(microsoft, "CLIENT_ID", "an-id")

    assert lookup.server_for("alex@hotmail.com") is None


@respx.mock
@pytest.mark.parametrize("domain", ["outlook.com", "hotmail.com", "live.com", "msn.com"])
def test_while_outlook_sign_in_is_not_offered_the_answer_names_it_with_no_server(monkeypatch, domain):
    monkeypatch.setattr(microsoft, "CLIENT_ID", "")

    assert lookup.server_for(f"alex@{domain}") == {
        "server": "",
        "port": 0,
        "security": "",
        "username": "",
        "provider": "outlook",
    }
    assert not respx.calls


@respx.mock
@pytest.mark.parametrize(
    ("domain", "provider"),
    [("googlemail.com", "gmail"), ("ymail.com", "yahoo"), ("me.com", "icloud"), ("aim.com", "aol")],
)
def test_an_address_of_a_provider_with_its_own_form_says_which(domain, provider):
    assert lookup.server_for(f"alex@{domain}")["provider"] == provider


@respx.mock
def test_only_the_domain_is_sent_and_the_first_encrypted_password_server_wins():
    respx.get(URL).respond(text=config(server(socket="plain"), server(auth="OAuth2"), server("out.example.com", "SSL")))

    found = lookup.server_for("alex.address@Example.com")

    assert found == {"server": "out.example.com", "port": 587, "security": "tls", "username": "alex.address"}
    assert str(respx.calls.last.request.url) == URL


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(302, headers={"location": "https://elsewhere.example.com"}),
        httpx.Response(404),
        httpx.Response(200, text=config(server()) + " " * lookup.MAX_BYTES),
        httpx.Response(200, text=config(server(), doctype="<!DOCTYPE x [<!ENTITY a 'b'>]>")),
        httpx.Response(200, text=config(server(socket="plain"))),
        httpx.Response(200, text=config(server("169.254.169.254"))),
        httpx.Response(200, text="not xml"),
    ],
    ids=["redirect", "missing", "huge", "entity", "plain text only", "metadata host", "not xml"],
)
@respx.mock
def test_anything_wrong_with_the_answer_is_no_answer(response):
    respx.get(URL).mock(return_value=response)

    assert lookup.server_for("alex@example.com") is None
    assert len(respx.calls) == 1


@pytest.mark.parametrize("address", ["alex", "alex@localhost", "alex@-bad.com", "alex@a..com", "alex@10.0.0.1"])
@respx.mock
def test_a_wrong_domain_is_never_sent_anywhere(address):
    assert lookup.server_for(address) is None
    assert not respx.calls
