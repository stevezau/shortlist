"""Exports carry no address of any configured service, and no credential either scrubber knows."""

from __future__ import annotations

import pytest

from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.redaction import known_identifiers, redact_all, scrub_secrets
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import disposing_engine


def _identifiers(tmp_path, values: dict[str, str]) -> dict[str, str]:
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine, make_session_factory(engine)() as session:
        store = SettingsStore(session)
        for key, value in values.items():
            store.set(key, value)
        return known_identifiers(session)


class TestConfiguredServiceAddresses:
    def test_a_dotted_host_from_any_service_url_is_redacted_wherever_it_appears(self, tmp_path):
        found = _identifiers(tmp_path, {"requests.radarr.url": "https://films.example.test/radarr"})

        cleaned = redact_all("GET films.example.test -> 200; films.example.test timed out", found)

        assert cleaned == "GET <host> -> 200; <host> timed out"

    def test_a_one_word_host_is_redacted_only_where_a_request_log_names_it(self, tmp_path):
        found = _identifiers(tmp_path, {"requests.radarr.url": "http://radarr:7878"})

        cleaned = redact_all("GET radarr → 200; radarr unreachable", found)

        assert cleaned == "GET <host> → 200; radarr unreachable"

    def test_a_loopback_default_is_left_readable(self, tmp_path):
        found = _identifiers(tmp_path, {"curator.openai_base_url": "http://localhost:11434"})

        assert redact_all("GET localhost → 200", found) == "GET localhost → 200"

    def test_a_plex_address_changed_in_settings_is_redacted(self, tmp_path):
        found = _identifiers(tmp_path, {"plex.url": "https://media.example.test:32400"})

        assert redact_all("could not reach media.example.test", found) == "could not reach <host>"


class TestScrubSecrets:
    @pytest.mark.parametrize(
        "secret_text",
        [
            "Authorization: Bearer abcdefgh12345678",
            "Authorization: Basic dXNlcjpwYXNzd29yZA==",
            "failed with sk-proj-abcdefghij1234567890abcd",
            "failed with AIzaabcdefghij1234567890abcd",
            "http://someone:hunter2hunter2@search.example.test",
        ],
    )
    def test_shapes_the_log_scrubber_knows_are_removed_here_too(self, secret_text: str):
        cleaned = scrub_secrets(secret_text)

        for secret in ("abcdefgh12345678", "dXNlcjpwYXNzd29yZA", "abcdefghij1234567890abcd", "hunter2hunter2"):
            assert secret not in cleaned

    @pytest.mark.parametrize("text", ["?token=deadbeef", "api-key=deadbeef", "secret=deadbeef"])
    def test_labelled_values_are_still_removed(self, text: str):
        assert "deadbeef" not in scrub_secrets(text)
