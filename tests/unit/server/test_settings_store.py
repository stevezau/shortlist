"""SettingsStore: defaults, secrets and env seeding, healing of plaintext secrets, and its failure directions.

A row it cannot read must not raise, and a secret it cannot encrypt must not be stored in the clear.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from shortlist.server.db.models import Setting
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import DEFAULTS, SECRET_KEYS, SettingsStore


class TestSettingsStore:
    def test_defaults_and_set_get(self, sessions):
        with sessions() as session:
            store = SettingsStore(session)
            assert store.get("row.size") == 15
            store.set("row.size", 20)
            assert store.get("row.size") == 20

    def test_secrets_encrypted_at_rest_and_redacted_in_public_view(self, tmp_path: Path, sessions):
        box = SecretBox(tmp_path)
        with sessions() as session:
            store = SettingsStore(session, box)
            store.set("plex.token", "super-secret-token")
            raw = session.get(Setting, "plex.token").value["v"]
            assert "super-secret-token" not in raw  # Fernet ciphertext only
            assert store.get("plex.token") == "super-secret-token"
            assert store.all_public()["plex.token"] == "•••••"

    def test_env_seeding_happens_exactly_once(self, tmp_path: Path, sessions):
        box = SecretBox(tmp_path)
        with sessions() as session:
            store = SettingsStore(session, box)
            store.seed_from_env({"PLEX_URL": "http://pms:32400", "PLEX_TOKEN": "tok"})
            assert store.get("plex.url") == "http://pms:32400"
            assert store.get("plex.token") == "tok"
            # Second boot with different env values: DB wins, env ignored.
            store.seed_from_env({"PLEX_URL": "http://other:32400"})
            assert store.get("plex.url") == "http://pms:32400"


class TestAnUnreadableRowFallsBackInsteadOfRaising:
    """`get()` has always tolerated a row that isn't shaped `{"v": ...}` — a hand-edited database, a
    half-written migration — because it is read at boot and an exception there is a crash loop.
    `all_public()` did `row.value["v"]` unguarded, so the same row 500'd the entire Settings page,
    recoverable only by hand-editing SQLite."""

    def _plant_a_bad_row(self, session: Session, key: str) -> None:
        session.add(Setting(key=key, value={"wrong": "shape"}))
        session.commit()

    def test_get_returns_the_default(self, sessions):
        with sessions() as session:
            self._plant_a_bad_row(session, "row.size")

            assert SettingsStore(session).get("row.size") == DEFAULTS["row.size"]

    def test_all_public_returns_the_default_rather_than_raising(self, sessions):
        with sessions() as session:
            self._plant_a_bad_row(session, "row.size")

            values = SettingsStore(session).all_public()

        assert values["row.size"] == DEFAULTS["row.size"]

    def test_one_bad_row_does_not_hide_the_good_ones(self, sessions):
        """The Settings page is one response — a single unreadable row must cost only that key."""
        with sessions() as session:
            SettingsStore(session).set("row.size", 20)
            self._plant_a_bad_row(session, "log.level")

            values = SettingsStore(session).all_public()

        assert values["row.size"] == 20  # the row that IS readable still comes through
        assert values["log.level"] == DEFAULTS["log.level"]

    def test_a_bad_secret_row_still_redacts_rather_than_leaking_the_raw_value(self, tmp_path: Path, sessions):
        """A secret whose row is malformed must not fall through to being echoed — `all_public()`
        feeds `GET /api/settings`, which lands in the browser."""
        with sessions() as session:
            session.add(Setting(key="plex.token", value={"v_typo": "raw-token-value"}))
            session.commit()

            values = SettingsStore(session, SecretBox(tmp_path)).all_public()

        # Treated exactly like a key that was never set: reported as unset, never echoed.
        assert not values.get("plex.token")
        assert "raw-token-value" not in str(values)


class TestASecretNeedsASecretBox:
    """Without a box the crypto used to short-circuit silently, so `SettingsStore(session).set(
    "plex.token", ...)` wrote the owner's token to the database in the clear (plex-safety rule 9)."""

    def test_setting_a_secret_without_a_box_raises_instead_of_storing_plaintext(self, sessions):
        with sessions() as session:
            with pytest.raises(RuntimeError, match="secret"):
                SettingsStore(session).set("plex.token", "super-secret-token")

            assert session.get(Setting, "plex.token") is None  # nothing was written

    def test_reading_a_secret_without_a_box_raises_instead_of_handing_back_ciphertext(self, tmp_path: Path, sessions):
        with sessions() as session:
            SettingsStore(session, SecretBox(tmp_path)).set("plex.token", "super-secret-token")

            with pytest.raises(RuntimeError, match="secret"):
                SettingsStore(session).get("plex.token")

    @pytest.mark.parametrize("key", sorted(SECRET_KEYS))
    def test_every_secret_key_is_covered_not_just_plex_token(self, key: str, sessions):
        """`tmdb.apikey` was plaintext at rest for exactly this reason — the guard has to be the set,
        not a hand-listed subset of it."""
        with sessions() as session, pytest.raises(RuntimeError):
            SettingsStore(session).set(key, "value")

    def test_a_non_secret_key_still_works_without_a_box(self, sessions):
        """Half the server reads settings through a box-less store; only SECRET_KEYS may be refused."""
        with sessions() as session:
            store = SettingsStore(session)
            store.set("row.size", 22)

            assert store.get("row.size") == 22

    def test_all_public_still_works_without_a_box(self, tmp_path: Path, sessions):
        """It never decrypts — only the truthiness of a secret decides the redaction — so a box-less
        caller (the notifications and schedule endpoints) must not be locked out of it."""
        with sessions() as session:
            SettingsStore(session, SecretBox(tmp_path)).set("plex.token", "super-secret-token")

            values = SettingsStore(session).all_public()

        assert values["plex.token"] == "•••••"


class TestUnsetIsNotTheSameAsStoringABlank:
    """`unset_in_transaction` removes the row; `set(key, "")` writes one. For the crons the UI can switch off, those
    two states mean opposite things — off vs. run at the built-in default (`scheduler._OFF_ABLE`)."""

    def test_unset_removes_the_row_so_has_row_goes_back_to_false(self, sessions):
        with sessions() as session:
            store = SettingsStore(session)
            store.set("sync.check_cron", "")
            assert store.has_row("sync.check_cron") is True

            assert store.unset_in_transaction("sync.check_cron") is True

            assert store.has_row("sync.check_cron") is False
            # Back to the declared default, exactly as a key that was never written reads.
            assert store.get("sync.check_cron") == DEFAULTS["sync.check_cron"]

    def test_unsetting_a_key_with_no_row_is_a_no_op(self, sessions):
        with sessions() as session:
            store = SettingsStore(session)

            assert store.unset_in_transaction("sync.check_cron") is False
            assert store.has_row("sync.check_cron") is False


class TestTransactionOwnedSettings:
    def test_flush_only_write_rolls_back_with_its_caller(self, sessions):
        with sessions() as session:
            store = SettingsStore(session)
            store.set_in_transaction("row.size", 37)
            assert store.get("row.size") == 37
            session.rollback()
        with sessions() as session:
            assert SettingsStore(session).get("row.size") == DEFAULTS["row.size"]

    def test_unset_rolls_back_with_other_mutations(self, sessions):
        with sessions() as session:
            store = SettingsStore(session)
            store.set("sync.check_cron", "")
            assert store.unset_in_transaction("sync.check_cron") is True
            store.set_in_transaction("row.size", 37)
            session.rollback()
        with sessions() as session:
            store = SettingsStore(session)
            assert store.has_row("sync.check_cron") is True
            assert store.get("sync.check_cron") == ""
            assert store.get("row.size") == DEFAULTS["row.size"]

    def test_transactional_secret_remains_encrypted(self, sessions, tmp_path):
        with sessions() as session:
            store = SettingsStore(session, SecretBox(tmp_path))
            store.set_in_transaction("tmdb.apikey", "transaction-secret")
            assert "transaction-secret" not in str(session.get(Setting, "tmdb.apikey").value)
            session.commit()
        with sessions() as session:
            assert SettingsStore(session, SecretBox(tmp_path)).get("tmdb.apikey") == "transaction-secret"


class TestADroppedSecretStaysInLegacyKeys:
    """Removing a key from SECRET_KEYS while a row for it survives LEAKS it.

    `all_public()` iterates the settings ROWS and redacts by looking each key up in SECRET_KEYS, so
    a key dropped from that set is no longer recognised as a secret and comes back in the clear —
    the exact opposite of what retiring it was meant to do (plex-safety rule 9). Migration 0067
    deletes the two agregarr rows, but a database restored from an older backup, or one that
    downgraded, still carries them; `purge_legacy()` at boot is what makes the guarantee independent
    of whether any particular migration ran.

    Written against agregarr because that is the removal that exposed it, but the property is about
    LEGACY_KEYS as a rule: this test should be extended, not replaced, the next time a secret goes.
    """

    @staticmethod
    def _orphan(session: Session, key: str, value: str) -> None:
        """A row for a key the code no longer declares — what an upgraded database actually holds."""
        session.add(Setting(key=key, value={"v": value}))
        session.commit()

    def test_an_orphaned_agregarr_key_is_purged_at_boot(self, sessions, tmp_path: Path):
        with sessions() as session:
            store = SettingsStore(session, SecretBox(tmp_path))
            self._orphan(session, "agregarr.apikey", "ag-key-1")
            self._orphan(session, "agregarr.url", "http://ag:7171")

            store.purge_legacy()

            public = store.all_public()
            assert "agregarr.apikey" not in public
            assert "agregarr.url" not in public

    def test_the_purge_takes_the_retired_credential_out_of_the_database(self, sessions, tmp_path: Path):
        with sessions() as session:
            store = SettingsStore(session, SecretBox(tmp_path))
            self._orphan(session, "agregarr.apikey", "ag-key-1")

            store.purge_legacy()

            assert session.get(Setting, "agregarr.apikey") is None

    def test_a_row_nothing_declares_is_never_returned(self, sessions, tmp_path: Path):
        """A secret dropped from SECRET_KEYS without a LEGACY_KEYS entry would otherwise be served in the clear."""
        with sessions() as session:
            store = SettingsStore(session, SecretBox(tmp_path))
            self._orphan(session, "gone.apikey", "gone-key-1")

            assert "gone.apikey" not in store.all_public()

    def test_a_live_secret_is_redacted_rather_than_purged(self, sessions, tmp_path: Path):
        """The purge must not take real keys with it — LEGACY_KEYS is an exact-match set, and a
        prefix or substring match would delete `plex.token` the day someone adds `plex.` to it."""
        with sessions() as session:
            store = SettingsStore(session, SecretBox(tmp_path))
            store.set("plex.token", "live-token")

            store.purge_legacy()

            assert store.all_public()["plex.token"] == "•••••"
            assert store.get("plex.token") == "live-token"


class TestPlaintextSecretsAreHealed:
    """`tmdb.apikey` was the one API key missing from SECRET_KEYS — plaintext at rest, and returned
    UNREDACTED by `all_public()`, so it reached anything with a session and anyone handed a /config
    backup (plex-safety rule 9).

    Adding it to the set is not enough on its own: `get()` would then Fernet-decrypt the existing
    plaintext and raise, breaking TMDB and so every recommendation on every existing install. The heal
    runs at boot.
    """

    def test_a_plaintext_secret_is_encrypted_and_still_readable(self, tmp_path: Path, sessions):

        box = SecretBox(tmp_path)
        with sessions() as session:  # write it the way a pre-fix install has it: raw
            session.add(Setting(key="tmdb.apikey", value={"v": "plain-tmdb-key"}))
            session.commit()

        with sessions() as session:
            healed = SettingsStore(session, box).encrypt_plaintext_secrets()

        assert healed == ["tmdb.apikey"]
        with sessions() as session:
            raw = session.get(Setting, "tmdb.apikey").value["v"]
            assert raw != "plain-tmdb-key", "still in the clear"
            # …and the app can still read it, which is the half that breaks a naive fix.
            assert SettingsStore(session, box).get("tmdb.apikey") == "plain-tmdb-key"

    def test_it_is_idempotent_and_leaves_encrypted_values_alone(self, tmp_path: Path, sessions):

        box = SecretBox(tmp_path)
        with sessions() as session:
            SettingsStore(session, box).set("tmdb.apikey", "plain-tmdb-key")
        with sessions() as session:
            before = session.get(Setting, "tmdb.apikey").value["v"]

        with sessions() as session:
            assert SettingsStore(session, box).encrypt_plaintext_secrets() == []
        with sessions() as session:
            assert session.get(Setting, "tmdb.apikey").value["v"] == before, "double-encrypted"

    def test_a_secret_encrypted_with_a_LOST_key_is_never_overwritten(self, tmp_path: Path, sessions):
        """The credential-destroying bug. `encrypt_plaintext_secrets` treated ANY decrypt failure as
        "this value is plaintext" — but a wrong key and genuine plaintext both raise a bare
        InvalidToken with an empty message, so a lost/regenerated secret.key made boot RE-ENCRYPT
        every real credential with the new key, destroying the only recoverable copy, and report it
        as "encrypted N setting(s) that were stored in the clear".

        A Fernet token is recognisable by SHAPE even when it cannot be decrypted, which is what lets
        the two cases be told apart.
        """
        box = SecretBox(tmp_path)
        with sessions() as session:
            SettingsStore(session, box).set("plex.token", "real-plex-token")
        with sessions() as session:
            encrypted = session.get(Setting, "plex.token").value["v"]

        (tmp_path / "secret.key").unlink()  # the key is lost; next boot mints a new one
        new_box = SecretBox(tmp_path)

        with sessions() as session:
            healed = SettingsStore(session, new_box).encrypt_plaintext_secrets()

        assert healed == [], "reported a real credential as plaintext"
        with sessions() as session:
            assert session.get(Setting, "plex.token").value["v"] == encrypted, (
                "OVERWROTE a credential encrypted with the lost key — the original is now unrecoverable"
            )

    def test_undecryptable_secrets_are_reported_so_boot_can_warn(self, tmp_path: Path, sessions):
        """Stopping the overwrite is not enough on its own: the owner has to be TOLD, or the app
        silently runs with credentials it cannot read and no explanation."""
        box = SecretBox(tmp_path)
        with sessions() as session:
            store = SettingsStore(session, box)
            store.set("plex.token", "real-plex-token")
            store.set("tmdb.apikey", "real-tmdb-key")

        (tmp_path / "secret.key").unlink()
        new_box = SecretBox(tmp_path)

        with sessions() as session:
            assert SettingsStore(session, new_box).undecryptable_secrets() == ["plex.token", "tmdb.apikey"]

    def test_genuine_plaintext_is_still_healed_when_the_key_is_intact(self, tmp_path: Path, sessions):
        """The guard must not break the case the function exists for: a value that never was a
        Fernet token still gets encrypted."""
        box = SecretBox(tmp_path)
        with sessions() as session:
            session.add(Setting(key="tmdb.apikey", value={"v": "0123456789abcdef0123456789abcdef"}))
            session.commit()

        with sessions() as session:
            assert SettingsStore(session, box).encrypt_plaintext_secrets() == ["tmdb.apikey"]
        with sessions() as session:
            assert SettingsStore(session, box).get("tmdb.apikey") == "0123456789abcdef0123456789abcdef"
            assert SettingsStore(session, box).undecryptable_secrets() == []

    def test_the_api_no_longer_hands_the_key_out(self, tmp_path: Path, sessions):
        """`all_public()` feeds `GET /api/settings`. A key returned in full there lands in the browser,
        in devtools, and in any HAR someone attaches to a bug report."""
        box = SecretBox(tmp_path)
        with sessions() as session:
            SettingsStore(session, box).set("tmdb.apikey", "plain-tmdb-key")

        with sessions() as session:
            assert SettingsStore(session, box).all_public()["tmdb.apikey"] == "•••••"
