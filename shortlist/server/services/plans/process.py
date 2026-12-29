"""Starting a company's program, in its own folder and with nothing of Shortlist's in reach."""

from __future__ import annotations

import contextlib
import os
import shutil
import signal
import subprocess
from pathlib import Path

from loguru import logger

from shortlist.server.services.plans import install
from shortlist.server.services.plans.confine import confined
from shortlist.server.services.plans.programs.base import Place, Program

#: What a network needs that isn't open to the internet directly. Everything else in Shortlist's environment stays
#: out: it can hold keys, and the companies' own key variables would be used instead of the plan.
_PASSED_ON = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE", "TZ")


class NotInstalled(RuntimeError):
    """The program isn't here, such as after its folder was deleted."""


def _environment(program: Program, place: Place) -> dict[str, str]:
    passed_on = {name: os.environ[name] for name in _PASSED_ON if name in os.environ}
    return {
        **passed_on,
        "HOME": str(place.home),
        "TMPDIR": str(place.tmp),
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "TERM": "dumb",
        "NO_COLOR": "1",
        **program.extra_environment,
    }


def make_folders(program: Program, place: Place) -> None:
    for folder in (place.root, place.home, place.work, place.tmp):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o700)
    program.prepare(place)


def clear_tmp(place: Place) -> None:
    shutil.rmtree(place.tmp, ignore_errors=True)
    place.tmp.mkdir(mode=0o700, parents=True, exist_ok=True)


def start(program: Program, place: Place, args: list[str], *, errors_apart: bool = False) -> subprocess.Popen[str]:
    """The program, running, with its input and output as text.

    ``errors_apart`` keeps what it prints as errors off its output. Together, one could land inside a line of JSON.

    Raises:
        NotInstalled: there is no program to run.
        OSError: the system would not run it.
    """
    binary = install.installed(place)
    if binary is None:
        raise NotInstalled(program.id)
    return subprocess.Popen(
        confined([str(binary), *args], place.root),
        cwd=place.work,
        env=_environment(program, place),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE if errors_apart else subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        # A group of its own, so that stopping it stops whatever it started.
        start_new_session=True,
    )


def stop(process: subprocess.Popen, place: Place) -> None:
    """End the program and everything it started. Safe to call twice."""
    if process.poll() is None:
        _kill_group(process.pid)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            logger.warning("plans: a program did not stop")
    for left in _left_behind(place.root):
        _kill(left)


def _kill_group(group: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(group, signal.SIGKILL)


def _kill(pid: int) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, signal.SIGKILL)


def _left_behind(root: Path) -> list[int]:
    """Processes running a program from ``root``. A helper that made its own group outlives the one that started it."""
    found = []
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            if (entry / "exe").readlink().is_relative_to(root):
                found.append(int(entry.name))
        except OSError:
            continue  # Gone already, or another user's.
    return found


def run_once(program: Program, place: Place, args: list[str], *, timeout_s: float = 60) -> tuple[int, str]:
    """Run a short command and answer its exit code and what it printed.

    Raises:
        NotInstalled: there is no program to run.
        OSError: the system would not run it.
    """
    process = start(program, place, args)
    try:
        printed, _ = process.communicate(timeout=timeout_s)
        return process.returncode, printed
    except subprocess.TimeoutExpired:
        return -1, ""
    finally:
        stop(process, place)
