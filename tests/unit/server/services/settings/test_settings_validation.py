"""What `PUT /api/settings` and the assistant accept for each setting, and saving over an unreadable secret."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException

from shortlist.engine.clients.mdblist import KNOWN_SOURCES as RATING_SOURCES
from shortlist.engine.picking.candidates import EXTERNAL_SEARCH_MODES
from shortlist.server.services.settings.mutations import apply_settings_in_session, prepare_settings_in_session
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.settings.validation import VALIDATORS, validate_values
from shortlist.server.settings_store import DEFAULTS, KNOWN_KEYS, SECRET_KEYS, SettingsStore

#: A value no setting may hold: a list holding an object is neither a scalar, a list of ids or names, nor a map.
_NEVER_VALID = [{"a": 1}]


def _refused(key: str, value: object) -> bool:
    try:
        validate_values({key: value})
    except HTTPException as error:
        assert error.status_code == 422
        return True
    return False


class TestEveryKeyIsChecked:
    def test_every_settable_key_has_a_check(self):
        assert KNOWN_KEYS - set(VALIDATORS) == set()

    @pytest.mark.parametrize("key", sorted(KNOWN_KEYS))
    def test_a_wrong_type_is_refused(self, key: str):
        assert _refused(key, _NEVER_VALID)

    @pytest.mark.parametrize("key", sorted(k for k in KNOWN_KEYS if k in DEFAULTS))
    def test_the_built_in_default_is_accepted(self, key: str):
        assert not _refused(key, DEFAULTS[key])

    @pytest.mark.parametrize("key", sorted(k for k, v in DEFAULTS.items() if isinstance(v, bool) and k in KNOWN_KEYS))
    def test_a_switch_refuses_the_string_false(self, key: str):
        assert _refused(key, "false")

    @pytest.mark.parametrize("key", sorted(k for k, v in DEFAULTS.items() if type(v) is int and k in KNOWN_KEYS))
    @pytest.mark.parametrize("value", [True, 5.7, 5.0, "5", float("inf")])
    def test_a_whole_number_refuses_anything_int_would_convert(self, key: str, value: object):
        assert _refused(key, value)

    @pytest.mark.parametrize("value", [0, 101])
    def test_backups_to_keep_is_bounded(self, value: int):
        assert _refused("backup.max_keep", value)

    def test_a_number_too_large_for_a_float_is_refused(self):
        assert _refused("plextv.throttle_s", 10**400)


class TestSchedules:
    @pytest.mark.parametrize("value", [None, "", "  ", "0 4 * * *", "*/30 * * * *", "0 4 * * sat-sun"])
    def test_a_cron_a_blank_and_a_reset_are_accepted(self, value: object):
        assert not _refused("backup.cron", value)

    @pytest.mark.parametrize("value", ["daily", "0 4 * *", "0 25 * * *", 4])
    def test_anything_the_scheduler_cannot_read_is_refused(self, value: object):
        assert _refused("sync.watch_cron", value)


class TestChoicesComeFromTheEngine:
    @pytest.mark.parametrize("backend", ["native", *EXTERNAL_SEARCH_MODES])
    def test_every_search_backend_is_accepted(self, backend: str):
        assert not _refused("llm_web.search_provider", backend)

    @pytest.mark.parametrize("source", RATING_SOURCES)
    def test_every_rating_source_is_accepted(self, source: str):
        assert not _refused("requests.rating_source", source)
        assert not _refused("recommendations.rating_source", source)


class TestAValueSentBackUnchanged:
    def test_it_is_accepted_even_when_it_would_not_be_saved_today(self):
        validate_values({"row.size": "15"}, stored={"row.size": "15"})

    @pytest.mark.parametrize("stored", ["15", 15.0, 16])
    def test_a_different_value_or_type_is_still_checked(self, stored: object):
        with pytest.raises(HTTPException):
            validate_values({"row.size": 15.0 if stored != 15.0 else "15"}, stored={"row.size": stored})

    @pytest.mark.parametrize(("key", "stored", "sent"), [("row.size", 15, 15.0), ("paused_all", True, 1)])
    def test_a_value_that_only_compares_equal_to_the_stored_one_is_still_checked(self, key, stored, sent):
        with pytest.raises(HTTPException):
            validate_values({key: sent}, stored={key: stored})

    def test_a_save_echoing_a_stored_bad_value_goes_through(self, tmp_path, seeded_sessions):
        with seeded_sessions() as session:
            SettingsStore(session, SecretBox(tmp_path)).set("rows.manage_shelf_order", "false")

            mutation = prepare_settings_in_session(
                session, SecretBox(tmp_path), {"rows.manage_shelf_order": "false", "row.size": 20}
            )

        assert set(mutation.changed) == {"row.size"}


class TestAfterTheSecretKeyIsLost:
    # The webhook address is the one secret that is also a URL, so the new value has to be one.
    @pytest.mark.parametrize("new", ["https://example.test/a-new-value", ""])
    def test_every_stored_secret_can_be_saved_over(self, tmp_path, seeded_sessions, new: str):
        keys = sorted(SECRET_KEYS & KNOWN_KEYS)
        with seeded_sessions() as session:
            old = SettingsStore(session, SecretBox(tmp_path))
            for key in keys:
                old.set(key, "stored-under-the-old-key")
            (tmp_path / "secret.key").write_bytes(Fernet.generate_key())
            box = SecretBox(tmp_path)

            mutation = prepare_settings_in_session(session, box, dict.fromkeys(keys, new))
            apply_settings_in_session(session, box, mutation)
            session.commit()

            assert SettingsStore(session, box).undecryptable_secrets() == []
            assert set(mutation.changed) == set(keys)
            assert "stored-under-the-old-key" not in repr(mutation.changed)

    def test_a_secret_can_be_reset(self, tmp_path, seeded_sessions):
        with seeded_sessions() as session:
            SettingsStore(session, SecretBox(tmp_path)).set("tmdb.apikey", "stored-under-the-old-key")
            (tmp_path / "secret.key").write_bytes(Fernet.generate_key())

            mutation = prepare_settings_in_session(session, SecretBox(tmp_path), {}, resets=("tmdb.apikey",))

        assert mutation.changed["tmdb.apikey"]["from"] == "<redacted>"


class TestValuesThatWereLetThrough:
    @pytest.mark.parametrize("expr", ["0 0 31 2 *", "0 0 30,31 2 *", "0 0 31 4,6,9,11 *", "0 0 31 2 */2"])
    def test_a_schedule_naming_no_real_date_is_refused(self, expr):
        with pytest.raises(HTTPException, match="never runs: that day doesn't exist in that month"):
            validate_values({"sync.watch_cron": expr})

    @pytest.mark.parametrize("expr", ["0 0 29 2 *", "0 0 31 2 1", "0 0 31 1-12/2 *", "0 0 last 2 *"])
    def test_a_schedule_with_a_date_it_can_reach_is_accepted(self, expr):
        assert not _refused("sync.watch_cron", expr)

    @pytest.mark.parametrize("value", [True, "0.5"])
    def test_a_number_setting_takes_only_a_json_number(self, value):
        assert _refused("recommendations.watched_pct", value)

    def test_a_null_searxng_address_is_refused(self):
        assert _refused("searxng.url", None)

    def test_a_choice_that_may_be_blank_says_so(self):
        with pytest.raises(HTTPException) as caught:
            validate_values({"email.provider": "hotmail"})
        assert "must be one of gmail" in caught.value.detail
        assert caught.value.detail.endswith(", or leave it blank")

    @pytest.mark.parametrize(
        ("value", "message"),
        [
            (1, "Enter a folder path as text"),
            ("films", "Enter the folder's full path, or leave it blank"),
            ("/" + "x" * 500, "A folder path can be at most 500 characters"),
        ],
    )
    def test_a_folder_refusal_is_a_sentence(self, value, message):
        with pytest.raises(HTTPException, match=message):
            validate_values({"trailers.movie_path": value})
