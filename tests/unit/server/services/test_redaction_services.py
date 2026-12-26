"""Exports carry no address of any configured service, and no credential either scrubber knows."""

from __future__ import annotations

from sqlalchemy.orm import sessionmaker

from shortlist.server.services.redaction import known_identifiers, redact_all
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore


def _identifiers(seeded_sessions: sessionmaker, tmp_path, values: dict[str, str]) -> dict[str, str]:
    box = SecretBox(tmp_path)
    with seeded_sessions() as session:
        store = SettingsStore(session, box)
        for key, value in values.items():
            store.set(key, value)
        return known_identifiers(session, box)


class TestConfiguredServiceAddresses:
    def test_a_dotted_host_from_any_service_url_is_redacted_wherever_it_appears(
        self, seeded_sessions: sessionmaker, tmp_path
    ):
        found = _identifiers(seeded_sessions, tmp_path, {"requests.radarr.url": "https://films.example.test/radarr"})

        cleaned = redact_all("GET films.example.test -> 200; films.example.test timed out", found)

        assert cleaned == "GET <host> -> 200; <host> timed out"

    def test_a_one_word_host_is_redacted_only_where_a_request_log_names_it(
        self, seeded_sessions: sessionmaker, tmp_path
    ):
        found = _identifiers(seeded_sessions, tmp_path, {"requests.radarr.url": "http://radarr:7878"})

        cleaned = redact_all("GET radarr → 200; radarr unreachable", found)

        assert cleaned == "GET <host> → 200; radarr unreachable"

    def test_a_loopback_default_is_left_readable(self, seeded_sessions: sessionmaker, tmp_path):
        found = _identifiers(seeded_sessions, tmp_path, {"curator.openai_base_url": "http://localhost:11434"})

        assert redact_all("GET localhost → 200", found) == "GET localhost → 200"

    def test_a_plex_address_changed_in_settings_is_redacted(self, seeded_sessions: sessionmaker, tmp_path):
        found = _identifiers(seeded_sessions, tmp_path, {"plex.url": "https://media.example.test:32400"})

        assert redact_all("could not reach media.example.test", found) == "could not reach <host>"

    def test_the_webhooks_host_is_redacted_though_its_url_is_stored_encrypted(
        self, seeded_sessions: sessionmaker, tmp_path
    ):
        found = _identifiers(
            seeded_sessions, tmp_path, {"notify.webhook.url": "https://hooks.example.test/services/T0/B0"}
        )

        assert redact_all("could not reach hooks.example.test", found) == "could not reach <host>"

    def test_a_webhook_url_another_secret_key_encrypted_does_not_stop_the_export(
        self, seeded_sessions: sessionmaker, tmp_path
    ):
        (tmp_path / "other").mkdir()
        with seeded_sessions() as session:
            SettingsStore(session, SecretBox(tmp_path / "other")).set("notify.webhook.url", "https://h.example.test/x")
            SettingsStore(session).set("plex.url", "https://media.example.test:32400")

            found = known_identifiers(session, SecretBox(tmp_path))

        assert redact_all("could not reach media.example.test", found) == "could not reach <host>"
