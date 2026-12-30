"""The "Test connection" wiring: which saved setting reaches which client, and what the owner is told."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shortlist.engine.curator.null import NullCurator
from shortlist.server.api import settings as settings_api
from shortlist.server.services.settings.connection_checks import (
    OWNER_ONLY_PROBES,
    READ_ONLY_PROBES,
    TESTABLE_SERVICES,
    app_address,
    probe_connection,
    probe_read_only_connection,
)
from shortlist.server.settings_store import SettingsStore

SAVED = {
    "plex.url": "http://plex.example:32400",
    "plex.token": "plex-key",
    "tautulli.url": "http://tautulli.example",
    "tautulli.apikey": "tautulli-key",
    "tmdb.apikey": "tmdb-key",
    "requests.radarr.url": " http://radarr.example ",
    "requests.radarr.apikey": "radarr-key",
    "requests.sonarr.url": "http://sonarr.example",
    "requests.sonarr.apikey": "sonarr-key",
    "requests.overseerr.url": "http://seerr.example",
    "requests.overseerr.apikey": "seerr-key",
    "requests.mdblist.apikey": "mdblist-key",
    "trakt.client_id": "trakt-key",
}


def _plex(url, token):
    return ("plex", url, token)


def _arr(service, target):
    return (service, target.url, target.api_key)


#: service -> (what to patch, how to read the credentials it was built with, the credentials expected)
CASES = {
    "plex": ("plex_pms.PlexClient", _plex, ("plex", "http://plex.example:32400", "plex-key")),
    "tautulli": ("tautulli.TautulliClient", lambda url, key: (url, key), ("http://tautulli.example", "tautulli-key")),
    "tmdb": ("tmdb.TmdbClient", lambda key: (key,), ("tmdb-key",)),
    "radarr": ("arr.make_arr_client", _arr, ("radarr", "http://radarr.example", "radarr-key")),
    "sonarr": ("arr.make_arr_client", _arr, ("sonarr", "http://sonarr.example", "sonarr-key")),
    "overseerr": ("seerr.SeerrClient", lambda t: (t.url, t.api_key), ("http://seerr.example", "seerr-key")),
    "mdblist": ("mdblist.MdbListClient", lambda key: (key,), ("mdblist-key",)),
    "trakt": ("trakt.TraktClient", lambda key: (key,), ("trakt-key",)),
}


def _fake_client(monkeypatch: pytest.MonkeyPatch, service: str, ping: MagicMock) -> list[tuple]:
    target, credentials, _expected = CASES[service]
    seen: list[tuple] = []

    def build(*args):
        seen.append(credentials(*args))
        return SimpleNamespace(ping=ping, server_name="Den", version="1.0")

    monkeypatch.setattr(f"shortlist.engine.clients.{target}", build)
    return seen


@pytest.mark.parametrize("service", CASES)
class TestEveryProbe:
    def test_the_client_is_given_the_saved_values(self, monkeypatch: pytest.MonkeyPatch, service: str):
        seen = _fake_client(monkeypatch, service, MagicMock(return_value="all good"))

        message = probe_read_only_connection(service, SAVED.get)

        assert seen == [CASES[service][2]]
        expected = {
            "plex": "Connected to Den (Plex Media Server 1.0)",
            "tautulli": "Tautulli responded",
        }
        assert message == expected.get(service, "all good")

    def test_a_refusal_reaches_the_caller(self, monkeypatch: pytest.MonkeyPatch, service: str):
        refused = RuntimeError("rejected the key")
        target = CASES[service][0]
        if service == "plex":
            monkeypatch.setattr(f"shortlist.engine.clients.{target}", MagicMock(side_effect=refused))
        else:
            _fake_client(monkeypatch, service, MagicMock(side_effect=refused))

        with pytest.raises(RuntimeError, match="rejected the key"):
            probe_read_only_connection(service, SAVED.get)


@pytest.mark.parametrize(
    ("service", "message"),
    [
        ("radarr", "Radarr URL and API key are both required"),
        ("sonarr", "Sonarr URL and API key are both required"),
        ("overseerr", "Overseerr URL and API key are both required"),
        ("mdblist", "An MDBList API key is required"),
        ("trakt", "A Trakt API key"),
    ],
)
def test_an_unconfigured_service_says_what_is_missing(service: str, message: str):
    with pytest.raises(RuntimeError, match=message):
        probe_read_only_connection(service, lambda _key: None)


def test_an_app_address_is_trimmed_and_blank_when_unset():
    saved = {"requests.radarr.url": "  http://radarr.example/  ", "requests.radarr.apikey": "k"}

    assert app_address(saved.get, "requests.radarr") == ("http://radarr.example/", "k")
    assert app_address({}.get, "requests.radarr") == ("", "")


def test_no_probe_that_spends_or_sends_is_one_the_assistant_may_run():
    assert not READ_ONLY_PROBES & set(OWNER_ONLY_PROBES)
    assert set(TESTABLE_SERVICES) == READ_ONLY_PROBES | set(OWNER_ONLY_PROBES)


def test_a_name_with_no_probe_of_its_own_is_not_taken_for_the_ai_provider():
    with pytest.raises(KeyError):
        probe_connection("something-new", MagicMock())


class TestTheAiProbe:
    def _test_llm(self, app_sessions, monkeypatch: pytest.MonkeyPatch, curator: object) -> dict:
        monkeypatch.setattr("shortlist.server.services.runs.context_builder.make_curator", lambda *_a, **_k: curator)
        with app_sessions() as session:
            SettingsStore(session).set("curator.provider", "openai_compatible")
        state = SimpleNamespace(sessions=app_sessions, secrets=MagicMock())
        request = SimpleNamespace(app=SimpleNamespace(state=state))
        return asyncio.run(settings_api.test_connection("llm", request))

    def test_a_provider_that_answers_is_reported_as_connected(self, app_sessions, monkeypatch: pytest.MonkeyPatch):
        result = self._test_llm(
            app_sessions, monkeypatch, SimpleNamespace(can_complete=True, ping_is_status=False, ping=lambda: "pong")
        )

        assert result == {"ok": True, "message": "The AI server is connected."}

    def test_an_agent_model_of_its_own_is_pinged_too(self, app_sessions, monkeypatch: pytest.MonkeyPatch):
        with app_sessions() as session:
            SettingsStore(session).set("curator.agent_model", "bigger")
        result = self._test_llm(
            app_sessions, monkeypatch, SimpleNamespace(can_complete=True, ping_is_status=False, ping=lambda: "pong")
        )

        assert result == {
            "ok": True,
            "message": "The AI server is connected. The model for AI rows that make new lists works too.",
        }

    def test_a_status_sentence_is_shown_as_it_is(self, app_sessions, monkeypatch: pytest.MonkeyPatch):
        status = "Connected. 1 model available."
        curator = SimpleNamespace(can_complete=True, ping_is_status=True, ping=lambda: status)
        with app_sessions() as session:
            SettingsStore(session).set("curator.agent_model", "bigger")

        assert self._test_llm(app_sessions, monkeypatch, curator) == {"ok": True, "message": status}

    def test_the_built_in_picker_has_nothing_to_test(self, app_sessions, monkeypatch: pytest.MonkeyPatch):
        result = self._test_llm(app_sessions, monkeypatch, NullCurator())

        assert result == {"ok": True, "message": "Built-in picker. There is no AI to test."}
