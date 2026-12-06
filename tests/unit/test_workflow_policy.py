"""Rules for the GitHub workflows that run Claude or publish images, each learned from a real failure.

- An empty `--tools ""` is dropped by claude-code-action's argument parser, which left the triage model with
  every built-in tool and no structured answer (2026-12-04). Write `--tools=`.
- A Claude run that a stranger's text can reach must either be started only by the owner or have no tools.
- `dev` takes pull requests, so a write token could merge one. Only the owner's push may publish an image.
- A job's `if` without a status function gets an implicit `success()`, which is false when any job upstream
  was skipped. An already-green tag build skips the tests, so `release` was skipped and v1.16.2 shipped no
  GitHub Release (2026-12-06). Every job after `docker` names its own status check.
- Resolving dependencies can build a package from source, which runs that package's code. The job that resolves
  the lock for Dependabot holds no write token, and the job that commits it checks nothing out and unpacks that
  job's file where git will not read a planted `.git` (Architecture Review, 2026-12-06).
- The lock's header records the command that made it. A workflow that ran another command would rewrite the lock
  a different way each time it and a person took turns.
"""

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
# Events whose payload or target can carry text from someone without write access.
UNTRUSTED_EVENTS = {"issues", "issue_comment", "pull_request_review_comment", "pull_request_review", "discussion"}


def _load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text())
    # YAML 1.1 reads the bare key `on` as True.
    data["on"] = data.pop(True, data.get("on"))
    return data


def _runs_claude(job: dict) -> list[str]:
    """The text of every step in the job that runs Claude: the action's args or a `claude -p` command."""
    found = []
    for step in job.get("steps", []):
        if "anthropics/claude-code-action" in str(step.get("uses", "")):
            found.append(str(step.get("with", {}).get("claude_args", "")))
        elif 'claude" -p' in str(step.get("run", "")) or "claude -p" in str(step.get("run", "")):
            found.append(str(step["run"]))
    return found


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_no_workflow_passes_an_empty_tools_value(path):
    assert '--tools ""' not in path.read_text(), "write --tools= : the action drops an empty value"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_claude_on_untrusted_events_is_owner_only_or_has_no_tools(path):
    workflow = _load(path)
    triggers = set(workflow["on"]) if isinstance(workflow["on"], dict) else {workflow["on"]}
    if not triggers & UNTRUSTED_EVENTS:
        return
    for name, job in workflow["jobs"].items():
        for invocation in _runs_claude(job):
            owner_only = "author_association == 'OWNER'" in str(job.get("if", ""))
            assert owner_only or "--tools=" in invocation.split(), f"{path.name}:{name} runs Claude with tools"


def test_only_the_owners_push_publishes_an_image():
    ci = _load(ROOT / ".github" / "workflows" / "ci.yml")

    assert "github.actor == github.repository_owner" in ci["jobs"]["docker"]["if"]
    assert "github.actor != github.repository_owner" in ci["jobs"]["owner-pushes-only"]["if"]


def test_jobs_after_the_image_publish_run_when_the_tests_were_skipped_as_already_green():
    jobs = _load(ROOT / ".github" / "workflows" / "ci.yml")["jobs"]
    after_docker = [name for name, job in jobs.items() if "docker" in job.get("needs", [])]

    assert "release" in after_docker
    for name in after_docker:
        condition = jobs[name].get("if", "")
        assert "!cancelled()" in condition, name
        assert "needs.docker.result == 'success'" in condition, name


def test_the_triage_model_runs_only_when_an_issue_is_opened():
    # The workflow also fires on comments and on close; a model run there would spend the subscription and post
    # a second first reply.
    jobs = _load(ROOT / ".github" / "workflows" / "triage.yml")["jobs"]

    for name in ("classify", "apply"):
        assert "github.event.action == 'opened'" in jobs[name]["if"]
    assert "action == 'opened'" not in jobs["closed"]["if"]


def test_the_issue_bot_writes_as_its_app_and_the_job_token_cannot():
    triage = _load(ROOT / ".github" / "workflows" / "triage.yml")["jobs"]
    stale = _load(ROOT / ".github" / "workflows" / "stale.yml")["jobs"]

    for job in (triage["apply"], triage["comment"], triage["closed"], stale["stale"]):
        assert "issues" not in (job.get("permissions") or {})
        mint = next(step for step in job["steps"] if step.get("id") == "bot")
        assert mint["uses"].startswith("actions/create-github-app-token@")
        assert mint["with"]["permission-issues"] == "write"


def test_claude_on_github_cannot_finish_without_its_reviewers():
    job = _load(ROOT / ".github" / "workflows" / "claude.yml")["jobs"]["claude"]

    assert job["env"]["SHORTLIST_REQUIRE_REVIEWERS"] == "1"


def test_the_dependabot_lock_is_resolved_without_a_write_token_and_committed_without_a_checkout():
    jobs = _load(ROOT / ".github" / "workflows" / "dependabot-lock.yml")["jobs"]

    assert jobs["compile"]["permissions"] == {"contents": "read"}
    download, write = jobs["commit"]["steps"]
    assert download["uses"].startswith("actions/download-artifact@")
    # Git obeys a `.git` in the directory it runs in, and the artifact could carry one with a filter command.
    assert download["with"]["path"].startswith("${{ runner.temp }}/")
    assert "git hash-object --no-filters" in write["run"]
    assert "git clone" not in write["run"] and "git checkout" not in write["run"]


def test_the_dependabot_lock_workflow_runs_the_command_the_lock_records():
    jobs = _load(ROOT / ".github" / "workflows" / "dependabot-lock.yml")["jobs"]
    recorded = (ROOT / "requirements.lock").read_text().splitlines()[1].removeprefix("#").strip()

    commands = [" ".join(str(step.get("run", "")).split()) for step in jobs["compile"]["steps"]]

    assert recorded.startswith("uv pip compile")
    assert recorded in commands


def test_codecov_upload_runs_only_on_dev():
    # A ci.yml run on a Dependabot branch the owner or the lock workflow started gets the normal secrets while
    # the bumped dependency's code runs in the shards. Only `dev` may hold CODECOV_TOKEN.
    steps = _load(ROOT / ".github" / "workflows" / "ci.yml")["jobs"]["coverage"]["steps"]
    upload = next(step for step in steps if str(step.get("uses", "")).startswith("codecov/codecov-action@"))

    assert upload["if"] == "github.ref == 'refs/heads/dev'"


def test_lock_commit_job_checks_head_before_writing():
    # Re-running an old run resolves the lock from that run's commit; writing it onto a newer head would
    # overwrite a lock made for other pins.
    jobs = _load(ROOT / ".github" / "workflows" / "dependabot-lock.yml")["jobs"]
    script = next(step["run"] for step in jobs["commit"]["steps"] if "-X PUT" in step.get("run", ""))

    guard = script.index("::error::the branch moved")
    assert guard < script.index("-X PUT")
    before_put = script[:guard]
    assert "git/ref/heads/$BRANCH" in script[: script.index("-X PUT")]
    assert '"$GITHUB_SHA"' in script[: script.index("-X PUT")]
    assert "parents" in before_put or "parents" in script[guard : script.index("-X PUT")]
