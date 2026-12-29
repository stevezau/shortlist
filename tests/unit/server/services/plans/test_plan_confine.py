"""A plan's program can open the system's files and its own folder, and nothing else of the machine's."""

from __future__ import annotations

import os
import subprocess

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


@pytest.mark.parametrize("why", ["no-setpriv", "it-fails", "it-cannot-run"])
def test_where_it_is_not_possible_the_command_is_unchanged(monkeypatch, tmp_path, why):
    def tried(*_args, **_kwargs):
        if why == "it-cannot-run":
            raise OSError("made up")
        return subprocess.CompletedProcess([], 1)

    monkeypatch.setattr(confine.shutil, "which", lambda _name: None if why == "no-setpriv" else "/usr/bin/setpriv")
    monkeypatch.setattr(confine.subprocess, "run", tried)

    assert confine.confined(["program", "--flag"], tmp_path) == ["program", "--flag"]
