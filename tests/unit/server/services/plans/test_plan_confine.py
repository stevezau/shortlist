"""A plan's program can open the system's files and its own folder, and nothing else of the machine's."""

from __future__ import annotations

import os
import subprocess
from itertools import pairwise
from pathlib import Path

import pytest

from shortlist.server.services.plans import confine


@pytest.fixture(autouse=True)
def _asked_afresh():
    confine.available.cache_clear()
    yield
    confine.available.cache_clear()


@pytest.fixture
def folder(tmp_path):
    if not confine.available():
        pytest.skip("this machine can't limit which files a process opens (no setpriv with Landlock)")
    folder = tmp_path / "plan"
    folder.mkdir()
    return folder


def _run(folder, script: str) -> subprocess.CompletedProcess:
    command = confine.confined(["/bin/sh", "-c", script], folder)
    return subprocess.run(command, capture_output=True, text=True, timeout=30, check=False)


def test_it_reads_and_writes_inside_its_folder(folder):
    done = _run(folder, f"echo kept > {folder}/file && cat {folder}/file > /dev/null && cat {folder}/file")

    assert (done.returncode, done.stdout) == (0, "kept\n")


def test_it_cannot_read_or_write_a_file_outside(folder, tmp_path):
    secret = tmp_path / "secret.key"
    secret.write_text("made-up-secret")

    read = _run(folder, f"cat {secret}")
    write = _run(folder, f"echo changed > {secret}")

    assert read.returncode != 0
    assert "made-up-secret" not in read.stdout
    assert write.returncode != 0
    assert secret.read_text() == "made-up-secret"


def test_it_cannot_read_shortlists_environment(folder):
    done = _run(folder, f"cat /proc/{os.getpid()}/environ")

    assert done.returncode != 0
    assert done.stdout == ""


def test_only_the_folder_and_the_systems_files_are_let_through(monkeypatch):
    """Runs everywhere, unlike the ones above: what is asked for, where they show that it holds."""
    monkeypatch.setattr(confine.shutil, "which", lambda _name: "/usr/bin/setpriv")
    monkeypatch.setattr(confine.subprocess, "run", lambda *_args, **_how: subprocess.CompletedProcess([], 0))
    folder = Path("/config/plans/claude")

    command = confine.confined(["program", "--flag"], folder)

    assert command[:4] == ["setpriv", "--no-new-privs", "--landlock-access", "fs"]
    assert command[-2:] == ["program", "--flag"]
    rules = [rule.split(":") for flag, rule in pairwise(command) if flag == "--landlock-rule"]
    assert {path for _kind, _may, path in rules} <= {*confine._SYSTEM, *confine._DEVICES, str(folder)}
    assert not any(path.startswith(("/proc", "/config", "/home")) for path in (*confine._SYSTEM, *confine._DEVICES))
    # Devices aside, only its own folder can be changed.
    assert [path for _kind, may, path in rules if "write-file" in may and not path.startswith("/dev/")] == [str(folder)]


@pytest.mark.parametrize("why", ["no-setpriv", "it-fails", "it-cannot-run"])
def test_where_it_is_not_possible_the_command_is_unchanged(monkeypatch, tmp_path, why):
    def tried(*_args, **_kwargs):
        if why == "it-cannot-run":
            raise OSError("made up")
        return subprocess.CompletedProcess([], 1)

    monkeypatch.setattr(confine.shutil, "which", lambda _name: None if why == "no-setpriv" else "/usr/bin/setpriv")
    monkeypatch.setattr(confine.subprocess, "run", tried)

    assert confine.confined(["program", "--flag"], tmp_path) == ["program", "--flag"]
