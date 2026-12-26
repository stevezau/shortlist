"""Secrets at rest: Fernet encryption keyed by /config/secret.key (plex-safety rule 9)."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from pathlib import Path

from cryptography.fernet import Fernet


def write_secret_file(path: Path, data: bytes, *, usable: Callable[[bytes], object] = bool) -> None:
    """Create ``path`` with ``data``, mode 600, so that it never exists half written.

    A file already there that ``usable`` accepts is kept: the caller reads whatever ``path`` holds afterwards.
    Any other holds nothing worth keeping and is replaced. By default only an empty one is.
    """
    # `mkstemp` creates the file with mode 600, so the secret is never readable at what the umask allows.
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".partial")
    partial = Path(name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if path.exists() and not usable(path.read_bytes()):
            os.replace(partial, path)
            return
        try:
            os.link(partial, path)  # unlike a rename, refuses to overwrite
        except FileExistsError:
            return
        except OSError:  # a filesystem without hard links
            if not path.exists():
                os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)


class SecretBox:
    """Encrypt/decrypt strings with an instance key created on first boot (chmod 600)."""

    def __init__(self, config_dir: Path):
        key_path = config_dir / "secret.key"
        if not key_path.exists() or key_path.stat().st_size == 0:
            write_secret_file(key_path, Fernet.generate_key())
        try:
            self._fernet = Fernet(key_path.read_bytes())
        except ValueError as e:
            # Never replaced: a new key would make every stored credential unreadable.
            raise RuntimeError(f"{key_path} is not a valid key. Restore it from a backup, then start again.") from e

    def encrypt(self, value: str) -> str:
        return self._fernet.encrypt(value.encode()).decode()

    def decrypt(self, token: str) -> str:
        return self._fernet.decrypt(token.encode()).decode()
