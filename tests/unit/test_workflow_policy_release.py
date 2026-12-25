"""The `release` job writes the GitHub release every running app checks for updates."""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from shortlist import __version__

ROOT = Path(__file__).parents[2]


def _release_step(name: str) -> str:
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]
    (step,) = [s for s in jobs["release"]["steps"] if s.get("name") == name]
    return step["run"]


@pytest.mark.parametrize(
    ("section", "passes"),
    [("### Fixed\n\n- One thing.\n", True), ("\n\n", False), ("   \n", False), (None, False)],
)
def test_the_release_needs_notes_for_its_version(section, passes, tmp_path):
    changelog = "# Changelog\n\n## [Unreleased]\n\n"
    if section is not None:
        changelog += f"## [1.2.3] - 2020-01-02\n{section}\n"
    (tmp_path / "CHANGELOG.md").write_text(changelog + "## [1.2.2] - 2020-01-01\n\n- Older.\n")

    done = subprocess.run(
        ["bash", "-c", _release_step("Extract this version's changelog section")],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_REF_NAME": "v1.2.3"},
        capture_output=True,
    )

    assert (done.returncode == 0) is passes
    if passes:
        assert "Older" not in (tmp_path / "notes.md").read_text()


@pytest.mark.parametrize(("tag", "prerelease"), [("v1.19.0", False), ("v1.19.0-rc1", True)])
def test_only_a_hyphenated_tag_is_published_as_a_pre_release(tag, prerelease, tmp_path):
    calls = tmp_path / "calls"
    gh = tmp_path / "gh"
    gh.write_text(f'#!/bin/sh\necho "$@" > {calls}\n')
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_REF_NAME": tag}

    subprocess.run(["bash", "-c", _release_step("Publish the GitHub release")], cwd=tmp_path, env=env, check=True)

    args = calls.read_text().split()
    assert args[:3] == ["release", "create", tag]
    assert ("--prerelease" in args) is prerelease


def test_the_app_version_is_the_newest_dated_changelog_heading():
    # A release tagged without its bump ships an image that reports the old version and offers itself as an update.
    newest = re.search(r"^## \[(\d[^\]]*)\] - ", (ROOT / "CHANGELOG.md").read_text(), re.MULTILINE)

    assert newest and newest.group(1) == __version__
