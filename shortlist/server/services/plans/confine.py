"""Keeps a plan's program away from Shortlist's own files.

The programs are other companies' and run as the same user as Shortlist, whose folder holds the database and the keys
to Plex. Linux can limit what one process may open (Landlock), and `setpriv` applies that without root.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

from loguru import logger

_READ = "execute,read-file,read-dir"
_WRITE = "write-file,truncate,remove-file,remove-dir,make-reg,make-dir,make-sym,make-sock,make-fifo,refer"
#: What any program needs to start and to reach the internet. Not `/proc`: it shows the environment of every process
#: the same user runs, Shortlist's among them.
_SYSTEM = ("/usr", "/bin", "/lib", "/lib64", "/etc", "/run/systemd/resolve")
_DEVICES = ("/dev/null", "/dev/zero", "/dev/random", "/dev/urandom", "/dev/full")


def _limits(folder: str | Path) -> list[str]:
    command = ["setpriv", "--no-new-privs", "--landlock-access", "fs"]
    for path in _SYSTEM:
        if os.path.exists(path):
            command += ["--landlock-rule", f"path-beneath:{_READ}:{path}"]
    for path in _DEVICES:
        if os.path.exists(path):
            command += ["--landlock-rule", f"path-beneath:read-file,write-file,truncate:{path}"]
    return [*command, "--landlock-rule", f"path-beneath:{_READ},{_WRITE}:{folder}"]


@lru_cache(maxsize=1)
def available() -> bool:
    """Whether this machine can hold a program to its own folder. Asked by running one."""
    works = False
    if shutil.which("setpriv") is not None:
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            trial = [*_limits(tempfile.gettempdir()), "true"]
            works = subprocess.run(trial, capture_output=True, timeout=10, check=False).returncode == 0
    if not works:
        logger.warning("plans: this system can't keep a plan's program away from Shortlist's files")
    return works


def confined(command: list[str], folder: Path) -> list[str]:
    """``command``, able to open only the system's own files and ``folder``. Unchanged where that isn't possible."""
    return [*_limits(folder), *command] if available() else command
