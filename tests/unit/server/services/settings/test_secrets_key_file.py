"""`SecretBox` creating and reading `secret.key`."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from shortlist.server.services.settings.secrets import SecretBox


def _key_files(config_dir: Path) -> list[str]:
    """The key and any partial copy of it (the config dir also holds the database)."""
    return [p.name for p in config_dir.glob("secret.key*")]


def test_a_new_key_is_readable_by_the_owner_only_and_leaves_no_partial_file(tmp_path: Path) -> None:
    box = SecretBox(tmp_path)

    assert stat.S_IMODE((tmp_path / "secret.key").stat().st_mode) == 0o600
    assert _key_files(tmp_path) == ["secret.key"]
    assert SecretBox(tmp_path).decrypt(box.encrypt("token")) == "token"


def test_an_empty_key_left_by_an_interrupted_first_boot_is_replaced(tmp_path: Path) -> None:
    (tmp_path / "secret.key").touch()

    box = SecretBox(tmp_path)

    assert SecretBox(tmp_path).decrypt(box.encrypt("token")) == "token"


def test_a_damaged_key_stops_the_boot_by_name_and_is_left_alone(tmp_path: Path) -> None:
    (tmp_path / "secret.key").write_bytes(b"half a key")

    with pytest.raises(RuntimeError, match=r"secret\.key.*backup"):
        SecretBox(tmp_path)

    assert (tmp_path / "secret.key").read_bytes() == b"half a key"


def test_a_write_that_fails_leaves_no_key_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def disk_full(_fd: int) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr(os, "fsync", disk_full)

    with pytest.raises(OSError, match="No space left"):
        SecretBox(tmp_path)

    assert _key_files(tmp_path) == []


def test_a_key_is_still_created_where_hard_links_are_not_supported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_links(_src: object, _dst: object) -> None:
        raise PermissionError("Operation not permitted")

    monkeypatch.setattr(os, "link", no_links)

    box = SecretBox(tmp_path)

    assert _key_files(tmp_path) == ["secret.key"]
    assert SecretBox(tmp_path).decrypt(box.encrypt("token")) == "token"
