"""Addresses an export must not keep: IPv6, and anything that ends a sentence."""

from __future__ import annotations

import pytest
from sqlalchemy.orm import sessionmaker

from shortlist.server.services.redaction import known_identifiers, redact_all, shape_hosts
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("PMS at 192.168.1.10.", "PMS at <host>."),
        ("GET fe80::1 -> 200", "GET <host> -> 200"),
        ("host='fe80::1', port=32400", "host='<host>', port=32400"),
        ("host=fe80::1", "host=<host>"),
        ("GET fd12:3456::10 → 200", "GET <host> → 200"),
        ("cannot reach fd00::12.", "cannot reach <host>."),
        ("fe80::1: connection refused", "<host>: connection refused"),
        ("link fe80::1%eth0 down", "link <host> down"),
        ("2001:db8:0:0:0:0:0:1 timed out", "<host> timed out"),
        ("mapped ::ffff:192.168.1.10 ok", "mapped <host> ok"),
    ],
)
def test_addresses_are_replaced(text: str, expected: str):
    assert shape_hosts(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "started 19:06:47",
        "shortlist.engine.rows.personal:_build:214 - built",
        "PMS 1.43.3.10861 ok",
        "v1.2.3.4.5",
        "a :: b",
        "Module::add",
        "mac aa:bb:cc:dd:ee:ff",
    ],
)
def test_text_that_only_looks_like_an_address_is_left(text: str):
    assert shape_hosts(text) == text


def test_a_known_host_that_ends_a_sentence_is_replaced_and_longer_names_are_not(
    seeded_sessions: sessionmaker, tmp_path
):
    with seeded_sessions() as session:
        store = SettingsStore(session)
        store.set("plex.url", "http://plexbox:32400")
        store.set("sso.issuer", "https://login.example.test/realm")
        store.set("email.overseerr_url", "https://requests.example.test/base")
        store.set("assistant.address", "https://films.example.test")
        found = known_identifiers(session, SecretBox(tmp_path))

    assert redact_all("cannot reach login.example.test.", found) == "cannot reach <host>."
    assert redact_all("opens requests.example.test/base", found) == "opens <host>/base"
    assert redact_all("sent to films.example.test/mcp", found) == "sent to <host>/mcp"
    literals = {"plexbox": "<host>"}
    assert redact_all("down: plexbox.", literals) == "down: <host>."
    assert redact_all("plexbox.tv and clients.plexbox_pms", literals) == "plexbox.tv and clients.plexbox_pms"
