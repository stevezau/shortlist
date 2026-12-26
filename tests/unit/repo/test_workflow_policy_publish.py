"""What the publish job pushes: never an older commit over `:dev`, and never an image that was not booted."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[3]
JOBS = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]
DOCKER = JOBS["docker"]["steps"]
SHA = "0123456789abcdef0123456789abcdef01234567"
NEWER = "f" * 40


def _step_index(wanted) -> int:
    (index,) = [i for i, step in enumerate(DOCKER) if wanted(step)]
    return index


def _build(push: bool) -> int:
    return _step_index(
        lambda s: str(s.get("uses", "")).startswith("docker/build-push-action@") and bool(s["with"].get("push")) is push
    )


def _stub(tmp_path: Path, name: str, script: str) -> dict:
    """An environment whose PATH answers `name` with `script`."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / name).write_text(f"#!/bin/sh\n{script}\n")
    (bin_dir / name).chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"}


def _is_current(env: dict, ref: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(ROOT / "scripts" / "ci_is_dev_tip.sh"), "owner/repo", SHA, ref],
        env=env,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(("tip", "current"), [(SHA, "true"), (NEWER, "false")])
def test_a_dev_run_is_current_only_while_its_commit_is_devs_tip(tmp_path, tip, current):
    env = _stub(tmp_path, "gh", f'[ "$2" = repos/owner/repo/git/ref/heads/dev ] && echo {tip}')

    result = _is_current(env, "refs/heads/dev")

    assert result.returncode == 0, result.stderr
    assert result.stdout == f"current={current}\n"


def test_a_tag_run_is_always_current_without_asking(tmp_path):
    result = _is_current(_stub(tmp_path, "gh", "exit 1"), "refs/tags/v1.2.3")

    assert (result.returncode, result.stdout) == (0, "current=true\n")


def test_an_unreadable_dev_tip_fails_rather_than_publishing(tmp_path):
    result = _is_current(_stub(tmp_path, "gh", "exit 1"), "refs/heads/dev")

    assert result.returncode != 0
    assert "current=" not in result.stdout


def test_dev_is_published_by_dev_pushes_alone():
    tags = DOCKER[_step_index(lambda s: s.get("id") == "meta")]["with"]["tags"]
    (dev,) = [line for line in tags.splitlines() if line.startswith("type=raw,value=dev,")]

    assert dev == "type=raw,value=dev,enable=${{ github.ref == 'refs/heads/dev' }}"


def test_a_superseded_run_does_not_take_the_publish_slot():
    job = JOBS["dev-tip"]

    # Every push, whatever the tests did: the docker job refuses to publish when a job it needs was skipped.
    assert job["if"] == "!cancelled() && github.event_name == 'push'"
    assert job["outputs"] == {"current": "${{ steps.tip.outputs.current }}"}
    assert "dev-tip" in JOBS["docker"]["needs"]
    assert JOBS["docker"]["concurrency"]["group"] == (
        "publish-${{ github.ref }}${{ needs.dev-tip.outputs.current == 'false' && '-superseded' || '' }}"
    )


def test_a_rerun_of_the_publish_job_alone_reads_the_tip_again():
    # "Re-run failed jobs" keeps the earlier answer of the dev-tip job, so the publish job asks for itself.
    tip = _step_index(lambda s: s.get("id") == "tip")

    assert "ci_is_dev_tip.sh" in DOCKER[tip]["run"]
    assert tip < _build(push=True)
    assert DOCKER[_build(push=True)]["if"] == "steps.tip.outputs.current == 'true'"


def test_the_image_is_booted_before_it_is_pushed_and_without_writing_the_publish_cache():
    load, push = _build(push=False), _build(push=True)
    boot = _step_index(lambda s: "ci_boot_image.sh" in str(s.get("run", "")))

    assert load < boot < push
    built, pushed = DOCKER[load]["with"], DOCKER[push]["with"]
    assert (built["load"], built["platforms"]) == (True, "linux/amd64")
    # The same inputs as the push, so the booted layers are the pushed ones.
    assert (built["context"], built["build-args"]) == (pushed["context"], pushed["build-args"])
    assert built["cache-from"] == pushed["cache-from"]
    assert "cache-to" not in built
    assert built["tags"] in DOCKER[boot]["run"]


@pytest.mark.parametrize(("state", "boots"), [("healthy", True), ("gone", False)])
def test_the_boot_script_passes_only_a_healthy_container(tmp_path, state, boots):
    inspect = f"echo {state}" if state == "healthy" else "exit 1"
    env = _stub(tmp_path, "docker", f'case "$1" in inspect) {inspect} ;; *) exit 0 ;; esac')

    result = subprocess.run(
        ["bash", str(ROOT / "scripts" / "ci_boot_image.sh"), "shortlist:boot", "smoke"], env=env, capture_output=True
    )

    assert (result.returncode == 0) is boots, result.stderr
