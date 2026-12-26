"""The gate jobs' scripts and the publish condition decide what may merge and what may reach users.

Each gate step is run as written: its `${{ }}` values arrive through `env`, so a test can set them.
"""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
JOBS = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]

# Gate job -> the env name each needed result or output arrives under.
INPUTS = {
    "test-web": {
        "SHARDS": "needs.test-web-shard.result",
        "CHECK": "needs.test-web-check.result",
        "GREEN": "needs.already-green.outputs.green",
        "WEB": "needs.changes.outputs.web",
    },
    "test-python": {
        "SHARDS": "needs.test-python-shard.result",
        "COVERAGE": "needs.coverage.result",
        "GREEN": "needs.already-green.outputs.green",
    },
    "e2e": {
        "EVENT": "github.event_name",
        "GREEN": "needs.already-green.outputs.green",
        "SHARDS": "needs.e2e-shard.result",
        "E2E": "needs.changes.outputs.e2e",
        "SMOKE": "needs.docker-smoke.result",
        "DOCKER": "needs.changes.outputs.docker",
        "SITE": "needs.docs.result",
        "WEBSITE": "needs.changes.outputs.website",
    },
}
# A pull request that touched every area and passed every job.
PASSING = {
    "test-web": {"SHARDS": "success", "CHECK": "success", "GREEN": "false", "WEB": "true"},
    "test-python": {"SHARDS": "success", "COVERAGE": "success", "GREEN": "false"},
    "e2e": {
        "EVENT": "pull_request",
        "GREEN": "false",
        "SHARDS": "success",
        "E2E": "true",
        "SMOKE": "success",
        "DOCKER": "true",
        "SITE": "success",
        "WEBSITE": "true",
    },
}
WEB_SKIPPED = {"SHARDS": "skipped", "CHECK": "skipped"}
ALL_SKIPPED = {"SHARDS": "skipped", "SMOKE": "skipped", "SITE": "skipped"}


def _passes(gate: str, **changes: str) -> bool:
    (step,) = JOBS[gate]["steps"]
    env = {**os.environ, **PASSING[gate], **changes}
    return subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True).returncode == 0


@pytest.mark.parametrize("gate", INPUTS)
def test_each_gate_reads_the_results_of_the_jobs_it_needs(gate):
    job = JOBS[gate]
    (step,) = job["steps"]

    assert step["env"] == {name: f"${{{{ {value} }}}}" for name, value in INPUTS[gate].items()}
    assert "${{" not in step["run"]
    needed = {value.split(".")[1] for value in INPUTS[gate].values() if value.startswith("needs.")}
    assert set(job["needs"]) == needed
    # Without always() a failed shard would skip the gate, and GitHub can count a skipped check as passed.
    assert job["if"] == "always()"


@pytest.mark.parametrize(
    ("gate", "changes"),
    [
        ("test-web", {}),
        ("test-web", {**WEB_SKIPPED, "GREEN": "true"}),
        ("test-web", {**WEB_SKIPPED, "WEB": "false"}),
        ("test-python", {}),
        ("test-python", {"SHARDS": "skipped", "COVERAGE": "skipped", "GREEN": "true"}),
        ("e2e", {}),
        ("e2e", {**ALL_SKIPPED, "GREEN": "true"}),
        ("e2e", {**ALL_SKIPPED, "E2E": "false", "DOCKER": "false", "WEBSITE": "false"}),
        # The website is not in the image: a push publishes whatever its build did.
        ("e2e", {"EVENT": "push", "SITE": "failure"}),
    ],
)
def test_a_gate_passes_on_success_or_an_allowed_skip(gate, changes):
    assert _passes(gate, **changes)


@pytest.mark.parametrize(
    ("gate", "changes"),
    [
        ("test-web", {"SHARDS": "failure"}),
        ("test-web", {"CHECK": "cancelled"}),
        ("test-web", WEB_SKIPPED),
        # An unset area output means the `changes` job did not answer.
        ("test-web", {**WEB_SKIPPED, "WEB": ""}),
        ("test-python", {"SHARDS": "failure", "COVERAGE": "skipped"}),
        ("test-python", {"COVERAGE": "failure"}),
        ("test-python", {"SHARDS": "skipped", "COVERAGE": "skipped"}),
        ("e2e", {"SHARDS": "failure"}),
        ("e2e", {"SHARDS": "skipped"}),
        ("e2e", {"SMOKE": "failure"}),
        ("e2e", {"SMOKE": "skipped"}),
        ("e2e", {"SITE": "failure"}),
        ("e2e", {"SITE": "skipped"}),
        ("e2e", {"SITE": "skipped", "WEBSITE": ""}),
    ],
)
def test_a_gate_fails_on_a_failure_or_a_skip_nothing_allows(gate, changes):
    assert not _passes(gate, **changes)


def test_the_image_publishes_only_on_the_owners_push_after_every_check():
    docker = JOBS["docker"]

    assert docker["needs"] == [
        "already-green",
        "lint",
        "test-python",
        "coverage",
        "test-web",
        "e2e",
        "docker-smoke",
        "dev-tip",
    ]
    assert " ".join(docker["if"].split()) == (
        "!cancelled()"
        " && github.event_name == 'push'"
        " && github.actor == github.repository_owner"
        " && (github.ref == 'refs/heads/dev' || startsWith(github.ref, 'refs/tags/v'))"
        " && !contains(needs.*.result, 'failure')"
        " && !contains(needs.*.result, 'cancelled')"
        " && (needs.already-green.outputs.green == 'true' || !contains(needs.*.result, 'skipped'))"
    )
