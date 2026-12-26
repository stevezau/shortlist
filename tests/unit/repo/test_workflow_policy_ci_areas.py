"""ci.yml's `changes` job decides which suites a pull request may skip, so a wrong pattern skips a needed one."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[3]
EVERY_AREA = {"web": "true", "e2e": "true", "docker": "true", "website": "true"}
# Every file directly under tests/ is shared: conftest.py, the helpers and plugins it loads, the durations files.
SHARED_TEST_FILES = sorted(f"tests/{p.name}" for p in (ROOT / "tests").iterdir() if p.is_file())


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def _areas(tmp_path: Path, changed: list[str], *, event: str = "pull_request", base: str | None = None) -> dict:
    """Run the step's own script on a pull request that changes `changed`, and return what it writes."""
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]
    (step,) = [s for s in jobs["changes"]["steps"] if s.get("id") == "areas"]
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "base")
    start = _git(repo, "rev-parse", "HEAD")
    for name in changed:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("changed\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "change")
    out = tmp_path / "out"
    env = {**os.environ, "EVENT": event, "BASE_SHA": base or start, "GITHUB_OUTPUT": str(out)}
    subprocess.run(["bash", "-c", step["run"]], cwd=repo, env=env, check=True, capture_output=True)
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


def _only(*areas: str) -> dict:
    return {name: "true" if name in areas else "false" for name in EVERY_AREA}


@pytest.mark.parametrize("path", SHARED_TEST_FILES)
def test_a_change_to_a_shared_test_file_runs_e2e(path, tmp_path):
    assert _areas(tmp_path, [path])["e2e"] == "true"


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (["docs/index.md"], _only("website")),
        (["web/src/App.tsx"], _only("web", "e2e", "docker")),
        (["shortlist/engine/x.py"], _only("e2e", "docker")),
        (["tests/e2e/test_x.py"], _only("e2e")),
        (["tests/unit/test_x.py"], _only()),
        (["scripts/ci_boot_image.sh"], _only("docker")),
        ([".github/workflows/ci.yml"], EVERY_AREA),
        ([], EVERY_AREA),
    ],
)
def test_each_area_follows_the_files_it_covers(changed, expected, tmp_path):
    assert _areas(tmp_path, changed) == expected


@pytest.mark.parametrize(("event", "base"), [("push", None), ("pull_request", "0" * 40)])
def test_anything_unexpected_runs_every_area(event, base, tmp_path):
    assert _areas(tmp_path, ["docs/index.md"], event=event, base=base) == EVERY_AREA
