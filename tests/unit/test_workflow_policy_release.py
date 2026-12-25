"""The `release` job writes the GitHub release every running app checks for updates."""

import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from shortlist import __version__

ROOT = Path(__file__).parents[2]


JOBS = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]


def _step(job: str, name: str) -> str:
    (step,) = [s for s in JOBS[job]["steps"] if s.get("name") == name]
    return step["run"]


def _tree(tmp_path: Path, section: str | None, version: str = "1.2.3") -> None:
    """A checkout holding what the release check reads."""
    changelog = "# Changelog\n\n## [Unreleased]\n\n"
    if section is not None:
        changelog += f"## [1.2.3] - 2020-01-02\n{section}\n"
    (tmp_path / "CHANGELOG.md").write_text(changelog + "## [1.2.2] - 2020-01-01\n\n- Older.\n")
    (tmp_path / "shortlist").mkdir()
    (tmp_path / "shortlist" / "__init__.py").write_text(f'__version__ = "{version}"\n')
    (tmp_path / "scripts").symlink_to(ROOT / "scripts")


def _run(script: str, tmp_path: Path, ref_name: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "GITHUB_REF_NAME": ref_name}
    return subprocess.run(["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True)


#: Both places that must refuse a bad tag: before the image is pushed, and when the release is written.
CHECKS = [
    ("docker", "Check the tag, version and release notes"),
    ("release", "Extract this version's changelog section"),
]


@pytest.mark.parametrize(("job", "name"), CHECKS)
@pytest.mark.parametrize(
    ("section", "passes"),
    [("### Fixed\n\n- One thing.\n", True), ("\n\n", False), ("   \n", False), (None, False)],
)
def test_the_release_needs_notes_for_its_version(job, name, section, passes, tmp_path):
    _tree(tmp_path, section)

    done = _run(_step(job, name), tmp_path, "v1.2.3")

    assert (done.returncode == 0) is passes, done.stderr
    if passes and job == "release":
        notes = (tmp_path / "notes.md").read_text()
        assert "One thing." in notes and "Older" not in notes


@pytest.mark.parametrize(("job", "name"), CHECKS)
def test_a_tag_that_is_not_the_apps_version_is_refused(job, name, tmp_path):
    _tree(tmp_path, "- One thing.\n", version="1.2.2")

    done = _run(_step(job, name), tmp_path, "v1.2.3")

    assert done.returncode != 0
    assert "__version__" in done.stdout + done.stderr


def test_nothing_is_published_before_the_tag_is_checked():
    steps = JOBS["docker"]["steps"]
    (check,) = [i for i, s in enumerate(steps) if s.get("name") == CHECKS[0][1]]

    assert steps[check]["if"] == "startsWith(github.ref, 'refs/tags/v')"
    assert check < min(i for i, s in enumerate(steps) if "docker/" in str(s.get("uses", "")))


@pytest.mark.parametrize(("tag", "prerelease"), [("v1.19.0", False), ("v1.19.0-rc1", True)])
def test_only_a_hyphenated_tag_is_published_as_a_pre_release(tag, prerelease, tmp_path):
    calls = tmp_path / "calls"
    gh = tmp_path / "gh"
    gh.write_text(f'#!/bin/sh\necho "$@" > {calls}\n')
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "GITHUB_REF_NAME": tag}

    subprocess.run(["bash", "-c", _step("release", "Publish the GitHub release")], cwd=tmp_path, env=env, check=True)

    args = calls.read_text().split()
    assert args[:3] == ["release", "create", tag]
    assert ("--prerelease" in args) is prerelease


def test_the_app_version_is_the_newest_dated_changelog_heading():
    # A release tagged without its bump ships an image that reports the old version and offers itself as an update.
    newest = re.search(r"^## \[(\d[^\]]*)\] - ", (ROOT / "CHANGELOG.md").read_text(), re.MULTILINE)

    assert newest and newest.group(1) == __version__
