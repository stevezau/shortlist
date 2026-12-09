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

import importlib.util
import os
import shutil
import subprocess
import sys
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


def test_no_workflow_uses_pull_request_target():
    # It runs with a write token and secrets on a pull request's text; the review runs on pull_request instead.
    for path in WORKFLOWS:
        workflow = _load(path)
        triggers = set(workflow["on"]) if isinstance(workflow["on"], dict) else {workflow["on"]}
        assert "pull_request_target" not in triggers, path.name


def _ai_review_module():
    spec = importlib.util.spec_from_file_location("ai_review_policy", ROOT / "scripts" / "ai_review.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses look their module up while the file runs
    spec.loader.exec_module(module)
    return module


def _ai_review_jobs() -> dict:
    return _load(ROOT / ".github" / "workflows" / "ai-review.yml")["jobs"]


def test_the_review_check_has_no_if_and_is_named_for_its_base_branch():
    # A job skipped by its own `if` reports Success to a required check. The name makes the check context
    # `ai-review (dev)` or `ai-review (master)`, so a result for one base can't satisfy the other.
    jobs = _ai_review_jobs()

    assert "if" not in jobs["ai-review"]
    assert jobs["ai-review"]["name"] == "ai-review (${{ github.event.pull_request.base.ref }})"
    assert set(jobs) == {"ai-review", "comment"}


def test_ai_review_is_not_started_by_a_label_event():
    # A label event would cancel a real review through the per-PR concurrency group.
    triggers = _load(ROOT / ".github" / "workflows" / "ai-review.yml")["on"]

    assert set(triggers) == {"pull_request"}
    assert "labeled" not in triggers["pull_request"]["types"]
    assert triggers["pull_request"]["branches"] == ["dev", "master"]


def test_the_review_job_only_reads_and_only_the_comment_job_writes_without_a_checkout():
    jobs = _ai_review_jobs()

    assert set(jobs["ai-review"]["permissions"].values()) == {"read"}
    comment = jobs["comment"]
    assert comment["permissions"]["pull-requests"] == "write"
    assert not any("actions/checkout" in str(step.get("uses", "")) for step in comment["steps"])


def test_the_comment_job_skips_fork_pull_requests():
    comment = _ai_review_jobs()["comment"]

    assert "always()" in comment["if"]
    assert "github.event.pull_request.head.repo.full_name == github.repository" in comment["if"]


def test_the_review_runs_the_base_branchs_script_and_reviewer_prompts():
    steps = _ai_review_jobs()["ai-review"]["steps"]
    checkouts = [s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@")]
    base, head = checkouts
    assert base["with"]["path"] == "base" and "base.sha" in base["with"]["ref"]
    assert head["with"]["path"] == "head" and head["with"]["persist-credentials"] is False
    scripts = " ".join(str(s.get("run", "")) for s in steps)
    assert "base/scripts/ai_review.py" in scripts
    assert "head/scripts/ai_review.py" not in scripts


def test_the_pull_requests_symlinks_are_gone_before_the_model_runs():
    # A committed link (to /proc/self/environ, say) would let a reviewer's Read reach the job's token.
    steps = _ai_review_jobs()["ai-review"]["steps"]
    runs = [str(s.get("run", "")) for s in steps]
    removal = runs.index("find head -type l -print -delete")
    model = next(i for i, run in enumerate(runs) if "ai_review.py review" in run)
    gate = next(i for i, s in enumerate(steps) if s.get("id") == "gate")

    assert gate < removal < model
    assert "if" not in steps[removal]


def test_the_comment_job_posts_this_attempts_result():
    # A re-run keeps the earlier attempt's artifact in the run; under one shared name the comment job downloaded the
    # stale one, and an override's pass left the old failure in the comment.
    jobs = _ai_review_jobs()
    upload = next(s for s in jobs["ai-review"]["steps"] if "upload-artifact" in str(s.get("uses", "")))
    download = next(s for s in jobs["comment"]["steps"] if "download-artifact" in str(s.get("uses", "")))

    assert upload["with"]["name"] == "review-comment-${{ github.run_attempt }}"
    assert download["with"]["name"] == "review-comment-${{ github.run_attempt }}"
    assert "pattern" not in download["with"]
    post = next(s for s in jobs["comment"]["steps"] if "run" in s)
    assert post["env"]["ATTEMPT"] == "${{ github.run_attempt }}"
    assert post["env"]["RESULT"] == "${{ needs.ai-review.result }}"
    # The no-result fallback finds the sticky comment by the marker the review script writes.
    assert f"'{_ai_review_module().COMMENT_MARKER}'" in post["run"]


@pytest.mark.skipif(shutil.which("jq") is None, reason="the comment step needs jq, as on the runner")
@pytest.mark.parametrize("has_result", [True, False])
def test_the_comment_step_never_leaves_an_older_attempts_comment(tmp_path, has_result):
    # Runs the comment step's real script with a stub `gh` that has one earlier sticky comment. With no result for
    # this attempt (the reviewer job died, or only the comment job was re-run) it must replace that comment, which
    # could be an old pass, with a note that this run left no result.
    step = next(s for s in _ai_review_jobs()["comment"]["steps"] if "run" in s)
    comments = tmp_path / "comments"
    comments.mkdir()
    if has_result:
        (comments / "ai-review.md").write_text("<!-- ai-review -->\n**ai-review passed.**\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls.txt"
    (bin_dir / "gh").write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$*" >> {calls}\n'
        'for a in "$@"; do case "$a" in body=@*) cat "${a#body=@}" >> ' + str(calls) + ";; esac; done\n"
        'if [[ "$*" == *--paginate* ]]; then echo \'[{"id": 7, "user": {"login": "github-actions[bot]"}, '
        '"body": "<!-- ai-review -->\\nold pass"}]\'; fi\n'
    )
    (bin_dir / "gh").chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "REPO": "o/r",
        "NUMBER": "5",
        "COMMENTS": str(comments),
        "ATTEMPT": "2",
        "RESULT": "failure",
    }

    subprocess.run(["bash", "-c", step["run"]], env=env, check=True)

    log = calls.read_text()
    assert "-X PATCH repos/o/r/issues/comments/7" in log
    if has_result:
        assert "**ai-review passed.**" in log
    else:
        assert "left no result on this run" in log and "attempt 2" in log


def test_the_cli_installs_in_a_step_without_the_secret():
    for step in _ai_review_jobs()["ai-review"]["steps"]:
        if "npm ci" in str(step.get("run", "")):
            assert "CLAUDE_CODE_OAUTH_TOKEN" not in str(step.get("env", {}))


def test_the_model_step_holds_no_github_token():
    # Only the gate step reads the pull request's events; the step that runs the model has the OAuth token alone.
    steps = _ai_review_jobs()["ai-review"]["steps"]
    model_step = next(s for s in steps if "ai_review.py review" in str(s.get("run", "")))

    assert "GH_TOKEN" not in model_step["env"]
    assert "GH_TOKEN" in next(s for s in steps if s.get("id") == "gate")["env"]


def test_the_jobs_that_move_artifacts_may_reach_the_artifact_service():
    jobs = _ai_review_jobs()

    for name in ("ai-review", "comment"):
        harden = next(s for s in jobs[name]["steps"] if "harden-runner" in str(s.get("uses", "")))
        endpoints = harden["with"]["allowed-endpoints"].split()
        assert "results-receiver.actions.githubusercontent.com:443" in endpoints, name
        assert "*.blob.core.windows.net:443" in endpoints, name
