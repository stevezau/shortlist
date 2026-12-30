"""The address the owner types for AI assistants: what is saved, and what is refused in words they can act on."""

from __future__ import annotations

import pytest

from shortlist.server.assistant.address import AddressError, normalise_address, settings_for_address


@pytest.mark.parametrize(
    ("typed", "base_path", "saved"),
    [
        ("https://films.example.com", "", "https://films.example.com"),
        (" https://Films.Example.com/ ", "", "https://films.example.com"),
        ("https://films.example.com/mcp", "", "https://films.example.com"),
        ("https://films.example.com:443", "", "https://films.example.com"),
        ("https://films.example.com:8443", "", "https://films.example.com:8443"),
        ("https://films.example.com/shortlist/", "/shortlist", "https://films.example.com/shortlist"),
        ("http://192.168.1.20:5959", "", "http://192.168.1.20:5959"),
        ("http://100.101.102.103:5959", "", "http://100.101.102.103:5959"),
        ("http://tower:5959", "", "http://tower:5959"),
        ("http://tower.local", "", "http://tower.local"),
        ("http://[fd00::20]:5959", "", "http://[fd00::20]:5959"),
        ("http://localhost:5959", "", "http://localhost:5959"),
    ],
)
def test_saves_the_address_as_a_client_sends_it(typed, base_path, saved):
    assert normalise_address(typed, base_path=base_path) == saved
    settings = settings_for_address(saved, base_path=base_path)
    settings.validate()
    assert settings.resource == f"{saved}/mcp"
    assert settings.issuer == f"{saved}/assistant/oauth"


@pytest.mark.parametrize(
    ("typed", "base_path", "says"),
    [
        ("films.example.com", "", "Enter the address you open Shortlist at"),
        ("ftp://films.example.com", "", "Enter the address you open Shortlist at"),
        ("https://me:secret@films.example.com", "", "Enter the address you open Shortlist at"),
        ("https://films.example.com?next=1", "", "Enter the address you open Shortlist at"),
        ("https://films.example.com:port", "", "Enter the address you open Shortlist at"),
        ("https://192.168.1.300:5959", "", "Enter the address you open Shortlist at"),
        ("https://films.123", "", "Enter the address you open Shortlist at"),
        ("https://xn--a.com", "", "Enter the address you open Shortlist at"),
        ("http://134744072:5959", "", "Use an https:// address"),
        ("https://$(films).example.com", "", "Enter the address you open Shortlist at"),
        ("https://films .example.com", "", "Enter the address you open Shortlist at"),
        ("http://films.example.com", "", "Use an https:// address"),
        ("http://8.8.8.8:5959", "", "Use an https:// address"),
        ("http://local.example.com", "", "Use an https:// address"),
        ("https://films.example.com/settings", "", "nothing after the host name and port"),
        ("https://films.example.com", "/shortlist", "Shortlist runs under /shortlist"),
    ],
)
def test_refuses_an_address_assistants_cannot_use(typed, base_path, says):
    with pytest.raises(AddressError, match=says.replace("(", r"\(")):
        normalise_address(typed, base_path=base_path)


def test_no_saved_address_is_off():
    assert settings_for_address("", base_path="").enabled is False
