"""A settings row that is not shaped {"v": ...} reads as unset everywhere, including the boot-time secret checks."""

from __future__ import annotations

from pathlib import Path

import pytest

from shortlist.server.db.models import Setting
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore

_WRONG_SHAPES = ["plaintext-token", ["plaintext-token"], 5, {"wrong": "shape"}]


@pytest.mark.parametrize("planted", _WRONG_SHAPES)
def test_the_boot_secret_checks_skip_a_row_of_the_wrong_shape(threaded_sessions, tmp_path: Path, planted):
    with threaded_sessions() as session:
        session.add(Setting(key="tmdb.apikey", value=planted))
        session.commit()
        store = SettingsStore(session, SecretBox(tmp_path))

        assert store.encrypt_plaintext_secrets() == []
        assert store.undecryptable_secrets() == []
        assert session.get(Setting, "tmdb.apikey").value == planted


def test_stored_tells_an_absent_key_from_a_stored_blank(threaded_sessions):
    with threaded_sessions() as session:
        store = SettingsStore(session)

        assert store.stored("sync.check_cron") is None
        store.set("sync.check_cron", "")
        assert store.stored("sync.check_cron") == ""
