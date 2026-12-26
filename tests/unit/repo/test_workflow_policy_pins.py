"""Versions that are written in more than one place, or beside a commit SHA, have to agree."""

import re
import tomllib
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement

ROOT = Path(__file__).parents[3]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
# `uses: owner/repo@sha # v1.2.3`; a second comment (a zizmor note) may follow the release.
PINNED_USE = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+@[0-9a-f]{40})\s+#\s*(v[\w.]+)", re.MULTILINE)


def _ci_steps(job: str) -> list[str]:
    jobs = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]
    return [str(step.get("run", "")) for step in jobs[job]["steps"]]


def test_one_action_commit_carries_one_release_label():
    labels: dict[str, dict[str, list[str]]] = {}
    for path in WORKFLOWS:
        for use, label in PINNED_USE.findall(path.read_text()):
            labels.setdefault(use, {}).setdefault(label, []).append(path.name)

    assert labels
    assert {use: found for use, found in labels.items() if len(found) > 1} == {}


def test_ci_and_the_commit_hook_run_the_same_ruff_and_the_dev_extra_admits_it():
    (pinned,) = [m.group(1) for run in _ci_steps("lint") if (m := re.search(r"pip install .*\bruff==([\d.]+)", run))]
    hooks = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())["repos"]
    (hook,) = [repo for repo in hooks if "ruff-pre-commit" in repo["repo"]]
    dev = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["optional-dependencies"]["dev"]
    (requirement,) = [r for r in map(Requirement, dev) if r.name == "ruff"]

    assert hook["rev"] == f"v{pinned}"
    assert pinned in requirement.specifier


@pytest.mark.parametrize(("job", "package"), [("docs", "playwright"), ("coverage", "coverage")])
def test_a_ci_job_installs_the_exact_version_of_its_tool(job, package):
    assert any(re.search(rf"pip install {package}==[\d.]+$", run, re.MULTILINE) for run in _ci_steps(job))
