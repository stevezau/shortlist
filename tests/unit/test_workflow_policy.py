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

import fnmatch
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.ai_review import COMMENT_MARKER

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


def _condition(job: dict) -> str:
    """The job's `if` on one line. Guards are compared whole: `||` in place of `&&` keeps every substring."""
    return " ".join(str(job.get("if", "")).split())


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
        # Every `||` alternative needs its own owner test, or a stranger can start the job through that one.
        owner_only = all("author_association == 'OWNER'" in clause for clause in _condition(job).split("||"))
        for invocation in _runs_claude(job):
            assert owner_only or "--tools=" in invocation.split(), f"{path.name}:{name} runs Claude with tools"


def test_only_the_owner_can_start_the_agent():
    assert _condition(_claude_job()) == (
        "(github.event_name == 'issue_comment' && contains(github.event.comment.body, '@claude')"
        " && github.event.comment.author_association == 'OWNER') ||"
        " (github.event_name == 'pull_request_review_comment' && contains(github.event.comment.body, '@claude')"
        " && github.event.comment.author_association == 'OWNER') ||"
        " (github.event_name == 'pull_request_review' && contains(github.event.review.body, '@claude')"
        " && github.event.review.author_association == 'OWNER')"
    )


def test_only_the_owners_push_publishes_an_image():
    jobs = _load(ROOT / ".github" / "workflows" / "ci.yml")["jobs"]

    assert _condition(jobs["docker"]) == (
        "!cancelled() && github.event_name == 'push' && github.actor == github.repository_owner"
        " && (github.ref == 'refs/heads/dev' || startsWith(github.ref, 'refs/tags/v'))"
        " && !contains(needs.*.result, 'failure') && !contains(needs.*.result, 'cancelled')"
        " && (needs.already-green.outputs.green == 'true' || !contains(needs.*.result, 'skipped'))"
    )
    assert _condition(jobs["owner-pushes-only"]) == (
        "github.event_name == 'push' && github.actor != github.repository_owner"
        " && (github.ref == 'refs/heads/dev' || startsWith(github.ref, 'refs/tags/v'))"
    )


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


RUN_SHA = "a" * 40


@pytest.mark.parametrize(
    ("head", "parent", "exit_code", "writes"),
    [
        (RUN_SHA, "c" * 40, 0, True),
        # This job's own lock commit from an earlier attempt: a child of the run's commit.
        ("b" * 40, RUN_SHA, 0, True),
        ("b" * 40, "c" * 40, 1, False),
    ],
    ids=["head-is-the-runs-commit", "head-is-its-child", "branch-moved"],
)
def test_lock_commit_job_writes_only_onto_the_commit_it_resolved(head, parent, exit_code, writes, tmp_path):
    # Re-running an old run resolves the lock from that run's commit; writing it onto a newer head would
    # overwrite a lock made for other pins.
    jobs = _load(ROOT / ".github" / "workflows" / "dependabot-lock.yml")["jobs"]
    script = next(step["run"] for step in jobs["commit"]["steps"] if "-X PUT" in step.get("run", ""))
    (tmp_path / "lock").mkdir()
    (tmp_path / "lock" / "requirements.lock").write_text("pinned==1\n")
    calls = tmp_path / "calls.txt"
    calls.touch()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    gh = fake_bin / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  "api -X PUT "*) echo put >> "$FAKE_CALLS" ;;\n'
        '  "workflow run "*) echo ci >> "$FAKE_CALLS" ;;\n'
        '  *git/ref/heads/*) echo "$FAKE_HEAD" ;;\n'
        '  */commits/*) echo "$FAKE_PARENT" ;;\n'
        '  */contents/*) echo "the-old-blob" ;;\n'
        '  *) echo "unexpected gh call: $*" >&2; exit 2 ;;\n'
        "esac\n"
    )
    gh.chmod(0o755)

    result = subprocess.run(
        ["bash", "-e", "-c", script],
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_REPOSITORY": "owner/repo",
            "GITHUB_SHA": RUN_SHA,
            "BRANCH": "dependabot/pip/example",
            "FAKE_CALLS": str(calls),
            "FAKE_HEAD": head,
            "FAKE_PARENT": parent,
        },
        capture_output=True,
    )

    assert result.returncode == exit_code, result.stderr
    assert ("put" in calls.read_text().split()) is writes


def test_no_workflow_uses_pull_request_target():
    # It runs with a write token and secrets on a pull request's text; the review runs on pull_request instead.
    for path in WORKFLOWS:
        workflow = _load(path)
        triggers = set(workflow["on"]) if isinstance(workflow["on"], dict) else {workflow["on"]}
        assert "pull_request_target" not in triggers, path.name


def _ai_review_jobs() -> dict:
    return _load(ROOT / ".github" / "workflows" / "ai-review.yml")["jobs"]


def test_the_review_check_skips_only_drafts_and_is_named_for_its_base_branch():
    # The name makes the check context `ai-review (dev)` or `ai-review (master)`, so a result for one base can't
    # satisfy the other. A draft pull request can't merge, and leaving draft starts the review.
    jobs = _ai_review_jobs()

    assert jobs["ai-review"]["if"] == "github.event.pull_request.draft == false"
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

    # The whole condition, not substrings: `||` in place of `&&` would keep every substring.
    assert " ".join(comment["if"].split()) == (
        "always() && github.event.pull_request.draft == false"
        " && github.event.pull_request.head.repo.full_name == github.repository"
    )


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
    assert f"'{COMMENT_MARKER}'" in post["run"]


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


@pytest.mark.parametrize(("workflow", "name"), [("ai-review.yml", "ai-review"), ("triage.yml", "classify")])
def test_the_cli_installs_in_a_step_without_the_secret(workflow, name):
    job = _load(ROOT / ".github" / "workflows" / workflow)["jobs"][name]

    (install,) = [step for step in job["steps"] if "npm ci" in str(step.get("run", ""))]

    assert "CLAUDE_CODE_OAUTH_TOKEN" not in str(install.get("env", {}))
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in str(job.get("env", {}))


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


PINNED = re.compile(r"^[\w.-]+/[\w./-]+@[0-9a-f]{40}$")
USES_LINE = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)\s*(.*)$")


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_every_action_is_pinned_to_a_full_commit_sha_with_its_release_in_a_comment(path):
    # A tag can be moved to other code; a SHA can't. The comment tells Dependabot and readers which release it is.
    unpinned = []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        match = USES_LINE.match(line)
        if not match or match.group(1).startswith("./"):
            continue
        if not PINNED.match(match.group(1)) or not re.match(r"#\s*v\d", match.group(2)):
            unpinned.append(f"{path.name}:{number}: {match.group(1)}")
    assert not unpinned, "Pin to a 40-character SHA with a trailing `# vX.Y.Z`:\n" + "\n".join(unpinned)


def _holds_the_claude_token(job: dict) -> bool:
    """Whether a step is given the subscription token, however it then runs Claude (ai-review goes through a script)."""
    return any(
        "secrets.CLAUDE_CODE_OAUTH_TOKEN" in f"{step.get('env', {})} {step.get('with', {})}"
        for step in job.get("steps", [])
    )


def _claude_jobs() -> list:
    return [
        pytest.param(path.name, name, job, id=f"{path.name}:{name}")
        for path in WORKFLOWS
        for name, job in _load(path)["jobs"].items()
        if _holds_the_claude_token(job)
    ]


@pytest.mark.parametrize(("workflow", "name", "job"), _claude_jobs())
def test_every_job_that_runs_claude_has_harden_runner_in_block_mode(workflow, name, job):
    first = job["steps"][0]

    assert first["uses"].startswith("step-security/harden-runner@"), f"{workflow}:{name}"
    assert first["with"]["egress-policy"] == "block"
    assert first["with"]["allowed-endpoints"].strip()


def test_the_claude_jobs_are_found():
    assert {(w, n) for w, n, _ in (p.values for p in _claude_jobs())} >= {
        ("ai-review.yml", "ai-review"),
        ("claude.yml", "claude"),
        ("triage.yml", "classify"),
    }


def _claude_job() -> dict:
    return _load(ROOT / ".github" / "workflows" / "claude.yml")["jobs"]["claude"]


def _mode_outputs(body: str, tmp_path: Path, fork: str | None = None, sha: str | None = None) -> dict[str, str]:
    """Run claude.yml's mode step for a comment body and return what it writes (deny, and note when set).

    `fork` sets FORK as the fork step's output would; None leaves it unset."""
    (step,) = [s for s in _claude_job()["steps"] if s.get("id") == "mode"]
    out = tmp_path / "out"
    env = {k: v for k, v in os.environ.items() if k not in ("FORK", "SHA")}
    if fork is not None:
        env["FORK"] = fork
    if sha is not None:
        env["SHA"] = sha
    subprocess.run(
        ["bash", "-c", step["run"]],
        env={**env, "BODY": body, "GITHUB_OUTPUT": str(out)},
        check=True,
        capture_output=True,
    )
    return dict(line.split("=", 1) for line in out.read_text().splitlines())


def _denied_tools(body: str, tmp_path: Path, fork: str | None = None) -> set[str]:
    return set(_mode_outputs(body, tmp_path, fork)["deny"].split(","))


def test_the_agents_deny_list_and_note_come_only_from_the_mode_step():
    (invocation,) = _runs_claude(_claude_job())

    assert '--disallowedTools "${{ steps.mode.outputs.deny }}"' in invocation
    assert "${{ steps.mode.outputs.note }}" in invocation


def test_the_owners_agent_runs_without_telemetry():
    env = _claude_job()["env"]

    assert env["DISABLE_TELEMETRY"] == "1"
    assert env["DISABLE_ERROR_REPORTING"] == "1"
    harden = _claude_job()["steps"][0]
    assert "datadoghq.com" not in harden["with"]["allowed-endpoints"]


@pytest.mark.parametrize(
    "body", ["@claude go", "@claude please go", "@claude deliver", "@claude fix the typo", "@claude what is this"]
)
def test_the_owners_agent_cannot_read_the_git_token_or_install_code(body, tmp_path):
    denied = _denied_tools(body, tmp_path)

    # Not .git/config here: under the env-scrub sandbox a Read deny can leave git an empty config, and a build run
    # must push. Only read-only runs, which never push, deny it.
    for tool in ("Read", "Grep", "Glob"):
        for target in ("//proc/**", "//sys/**"):
            assert f"{tool}({target})" in denied
        if body not in ("@claude go", "@claude please go"):
            assert f"{tool}(./.git/config)" in denied
        else:
            assert f"{tool}(./.git/config)" not in denied
        assert f"{tool}(./.git)" not in denied
        assert f"{tool}(./.git/**)" not in denied
    # `git --no-index` reads .git/config outside the Read rules, so it is denied everywhere.
    assert "Bash(git *--no-index*)" in denied
    assert "Bash(pip install *)" in denied
    # `python -m pip` would sidestep the pip rule. Other `python -m` stays open: the allow list needs
    # `python -m pytest` for build runs.
    assert "Bash(python -m pip *)" in denied
    assert "Bash(python -m *)" not in denied


READ_ONLY = {
    "Edit",
    "Write",
    "MultiEdit",
    "NotebookEdit",
    "mcp__github_file_ops__commit_files",
    "mcp__github_file_ops__delete_files",
    "Bash(git commit *)",
    "Bash(git push *)",
    "Bash(pytest *)",
    "Bash(pnpm *)",
    "Bash(python *)",
    "Bash(ruff *)",
    "Bash(git *--output*)",
    "Bash(git *.git/*)",
    "Bash(git */dev/*)",
    "Read(./.git/config)",
    "Grep(./.git/config)",
    "Glob(./.git/config)",
    # The action allows its own scripts by full path, which `Bash(git commit *)` does not match.
    "Bash(*/scripts/git-commit.sh*)",
    "Bash(*/scripts/git-push.sh*)",
    "Bash(*/scripts/git-add.sh*)",
    "Bash(*/scripts/git-rm.sh*)",
}


@pytest.mark.parametrize(
    "body",
    [
        "@claude deliver",
        "@Claude Deliver",
        "@claude deliver\nplease",
        "@claude review",
        "@claude what does X do",
        "@claude goals",
        "@claude fixture",
        "@claude fix the typo",
        "@claude fix x",
        "@claude go through the logs",
        "@claude go ahead",
        "@claude-go",
        '@claude deliver. I\'ll reply "@claude go" later',
        "@claude review then go",
        "@claude\ngo",
        "Thanks. @claude review this",
        "@claude, review",
        "@claude: deliver",
        "@claude please deliver",
        "@claude, please review this",
    ],
)
def test_every_request_but_go_is_read_only_and_told_so(body, tmp_path):
    outputs = _mode_outputs(body, tmp_path)

    assert set(outputs["deny"].split(",")) >= READ_ONLY
    assert outputs["note"].startswith("This run is read-only")
    assert "@claude go" in outputs["note"]


@pytest.mark.parametrize(
    "body",
    [
        "@claude go",
        "@Claude GO",
        "@claude go, answers: 1 yes",
        "@claude go, then review it yourself",
        "@claude please go",
        "@claude, go",
        "@claude go.",
        "@claude go!",
        "@claude go\nthen the details on the next line",
        "thanks @claude go",
    ],
)
def test_go_runs_may_edit(body, tmp_path):
    outputs = _mode_outputs(body, tmp_path)

    assert not READ_ONLY & set(outputs["deny"].split(","))
    assert "note" not in outputs


# Allowed commands that only read. Everything else on the allow list must be denied to a read-only run.
ONLY_READS = {
    "Bash(gh issue view *)",
    "Bash(gh pr view *)",
    "Bash(gh pr diff *)",
    "Bash(gh run view *)",
    "Bash(git diff *)",
    "Bash(git log *)",
    "Bash(git status*)",
    "Bash(git show *)",
}


def test_every_allowed_tool_that_runs_code_or_writes_is_denied_in_a_read_only_run(tmp_path):
    (invocation,) = _runs_claude(_claude_job())
    allowed = re.search(r'--allowedTools "([^"]*)"', invocation).group(1).split(",")
    denied = set(_mode_outputs("@claude review", tmp_path)["deny"].split(","))
    patterns = [d.removeprefix("Bash(").removesuffix(")") for d in denied if d.startswith("Bash(")]

    for entry in set(allowed) - ONLY_READS:
        command = entry.removeprefix("Bash(").removesuffix(")")
        assert entry.startswith("Bash(") and any(fnmatch.fnmatchcase(command, p) for p in patterns), entry
    # `--output` and `--no-index` can come after other arguments, so the pattern has a wildcard before them.
    assert {"Bash(git *--output*)", "Bash(git *--no-index*)"} <= denied


def test_the_error_text_of_a_failed_model_call_cannot_start_a_new_log_line():
    steps = _load(ROOT / ".github" / "workflows" / "triage.yml")["jobs"]["classify"]["steps"]
    for call in (s for s in steps if 'claude" -p' in str(s.get("run", ""))):
        assert "tr -cd '[:print:]'" in call["run"]
        assert "\\n" not in call["run"].split("tr -cd", 1)[1].split("||", 1)[0]


def test_the_agent_may_read_a_pull_requests_diff_and_a_commit():
    (invocation,) = _runs_claude(_claude_job())

    assert "Bash(gh pr diff *)" in invocation
    assert "Bash(git show *)" in invocation
    # The build run needs tests; only the mode step's deny list takes them away.
    assert "Bash(python -m pytest *)" in invocation


def test_a_failed_model_call_fails_the_triage_job_and_shows_the_error():
    steps = _load(ROOT / ".github" / "workflows" / "triage.yml")["jobs"]["classify"]["steps"]
    calls = [s for s in steps if 'claude" -p' in str(s.get("run", ""))]

    assert len(calls) == 2
    for call in calls:
        # The CLI reports auth and limit errors as is_error JSON on stdout; a pipe into jq would hide the exit code.
        assert "select(.is_error)" in call["run"]
        assert "exit 1" in call["run"]
    secret = next(s for s in steps if s.get("id") == "secret")
    assert "sk-ant-oat01-" in secret["run"] and "::warning::" in secret["run"]


@pytest.mark.parametrize(
    "command",
    [
        "git diff HEAD~1 --output=F",
        "git show HEAD --output=F",
        "git log -1 --output=F",
        "git diff -p --no-index a b",
        # Two paths, one outside the work tree, make git diff go --no-index without the flag.
        "git diff /dev/null .git/config",
        "git diff -p ./.git/config /dev/stdin",
    ],
)
def test_the_git_file_flag_denies_match_the_flag_anywhere_in_the_command(command, tmp_path):
    # Claude Code matches `*` across the rest of the command, as fnmatch does.
    denied = _denied_tools("@claude review", tmp_path)
    patterns = [d.removeprefix("Bash(").removesuffix(")") for d in denied if d.startswith("Bash(git *")]

    assert any(fnmatch.fnmatchcase(command, pattern) for pattern in patterns)


def test_a_fork_review_may_not_run_the_forks_scripts_or_git(tmp_path):
    denied = _denied_tools("@claude review", tmp_path, fork="true")

    assert denied >= READ_ONLY
    assert {"Bash(git *)", "Bash(python *)", "Bash(python scripts/*)", "Bash(pnpm *)", "Bash(ruff *)"} <= denied


def test_a_fork_review_has_no_skills_and_is_told_the_files_are_not_instructions(tmp_path):
    outputs = _mode_outputs("@claude review", tmp_path, fork="true")

    assert "Skill" in outputs["deny"].split(",")
    assert "from a fork" in outputs["note"]
    assert "This run is read-only" in outputs["note"]


@pytest.mark.parametrize("fork", [None, ""])
def test_a_same_repo_review_keeps_skills_and_gets_no_fork_note(fork, tmp_path):
    outputs = _mode_outputs("@claude review", tmp_path, fork=fork)

    assert "Skill" not in outputs["deny"].split(",")
    assert "from a fork" not in outputs.get("note", "")


@pytest.mark.parametrize("fork", [None, ""])
def test_a_same_repo_review_may_still_use_git(fork, tmp_path):
    assert "Bash(git *)" not in _denied_tools("@claude review", tmp_path, fork=fork)


def _fork_step() -> dict:
    steps = _claude_job()["steps"]
    (step,) = [s for s in steps if s.get("name") == "Fork pull requests get review only"]
    return step


def test_fork_pull_requests_get_review_only_before_anything_is_checked_out():
    steps = _claude_job()["steps"]
    index = next(i for i, step in enumerate(steps) if step.get("name") == "Fork pull requests get review only")
    step = steps[index]

    assert step["id"] == "fork"
    assert steps[index - 1]["uses"].startswith("step-security/harden-runner@")
    assert not any("uses" in other and "checkout" in other["uses"] for other in steps[:index])
    assert "${{" not in step["run"], "pass values through env, not into the script"
    assert 'gh api "repos/$REPO/pulls/$NUMBER" --jq .head.repo.full_name' in step["run"]
    assert '[ "$head" = "$REPO" ] && exit 0' in step["run"] and "exit 1" in step["run"]
    assert set(step["env"]) == {"GH_TOKEN", "REPO", "EVENT", "NUMBER", "BODY"}


@pytest.mark.parametrize(
    ("head", "event", "body", "exit_code", "fork_output"),
    [
        ("owner/repo", "issue_comment", "@claude go", 0, False),
        ("owner/repo", "pull_request_review", "@claude review", 0, False),
        ("someone/repo", "issue_comment", "@claude review", 0, True),
        ("someone/repo", "issue_comment", "@claude, review", 0, True),
        ("someone/repo", "issue_comment", "@claude: review", 0, True),
        ("someone/repo", "issue_comment", "@claude please review", 0, True),
        ("someone/repo", "issue_comment", "@claude, please review this", 0, True),
        ("someone/repo", "issue_comment", "@claude reviewer", 1, False),
        ("someone/repo", "issue_comment", "@claude, please deliver", 1, False),
        ("someone/repo", "issue_comment", "@claude go", 1, False),
        ("someone/repo", "pull_request_review", "@claude review", 1, False),
        ("someone/repo", "pull_request_review_comment", "@claude review", 1, False),
    ],
)
def test_the_fork_step_lets_only_a_review_comment_on_the_conversation_through(
    head, event, body, exit_code, fork_output, tmp_path
):
    _run_fork_step(head, event, body, "a.py", exit_code, fork_output, tmp_path)


@pytest.mark.parametrize(
    ("head", "files", "exit_code", "fork_output"),
    [
        ("someone/repo", "a.py", 0, True),
        ("someone/repo", "a.py\ntests/CLAUDE.md", 1, False),
        ("someone/repo", "pkg/agents.md", 1, False),
        ("someone/repo", "CLAUDE.local.md", 1, False),
        ("someone/repo", "AGENTS.md", 1, False),
        ("someone/repo", "docs/claude-md-guide.md", 0, True),
        ("owner/repo", "tests/CLAUDE.md", 0, False),
    ],
)
def test_a_fork_pull_request_that_changes_agent_instruction_files_is_refused(
    head, files, exit_code, fork_output, tmp_path
):
    _run_fork_step(head, "issue_comment", "@claude review", files, exit_code, fork_output, tmp_path)


GOOD_SHA = "0123456789abcdef0123456789abcdef01234567"


def _run_fork_step(
    head, event, body, files, exit_code, fork_output, tmp_path, sha=GOOD_SHA, changed=None, diff=""
) -> subprocess.CompletedProcess:
    """Run the fork step with a fake `gh` that answers the head lookup, the sha and count, the files listing and the
    diff."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    listing = tmp_path / "files.txt"
    listing.write_text(files + "\n")
    patch = tmp_path / "diff.txt"
    patch.write_text(diff)
    gh = fake_bin / "gh"
    gh.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        '  *--paginate*) cat "$FAKE_FILES_PATH" ;;\n'
        '  *.head.repo.full_name*) echo "$FAKE_HEAD" ;;\n'
        '  *changed_files*) echo "$FAKE_SHA $FAKE_CHANGED" ;;\n'
        '  "pr diff 7 --repo owner/repo") cat "$FAKE_DIFF_PATH" ;;\n'
        '  *) echo "unexpected gh call: $*" >&2; exit 2 ;;\n'
        "esac\n"
    )
    gh.chmod(0o755)
    out = tmp_path / "out"
    out.touch()

    result = subprocess.run(
        ["bash", "-c", _fork_step()["run"]],
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_HEAD": head,
            "FAKE_FILES_PATH": str(listing),
            "FAKE_DIFF_PATH": str(patch),
            "FAKE_SHA": sha,
            "FAKE_CHANGED": str(len(files.splitlines()) if changed is None else changed),
            "REPO": "owner/repo",
            "NUMBER": "7",
            "EVENT": event,
            "BODY": body,
            "GITHUB_OUTPUT": str(out),
        },
        capture_output=True,
    )

    assert result.returncode == exit_code, result.stderr
    assert ("fork=true" in out.read_text().splitlines()) is fork_output
    if fork_output:
        assert f"sha={sha}" in out.read_text().splitlines()
    return result


def test_a_long_file_list_cannot_hide_an_instruction_file_behind_a_pipe(tmp_path):
    # Under pipefail `printf | grep -q` fails open: printf dies of SIGPIPE once grep stops at the first match.
    files = "\n".join(["0/CLAUDE.md"] + [f"src/{i:04d}/" + "x" * 190 + ".py" for i in range(5000)])
    assert len(files) > 1_000_000

    _run_fork_step("someone/repo", "issue_comment", "@claude review", files, 1, False, tmp_path)


def test_a_long_comment_still_counts_as_a_review_request(tmp_path):
    body = "@claude review\n" + "padding " * 10000

    _run_fork_step("someone/repo", "issue_comment", body, "a.py", 0, True, tmp_path)


@pytest.mark.parametrize(("changed", "exit_code"), [(2999, 0), (3000, 1), ("lots", 1), ("", 1)])
def test_a_fork_pull_request_with_too_many_files_to_check_is_refused(changed, exit_code, tmp_path):
    _run_fork_step(
        "someone/repo", "issue_comment", "@claude review", "a.py", exit_code, exit_code == 0, tmp_path, changed=changed
    )


@pytest.mark.parametrize("sha", ["unknown", "0123456789ABCDEF0123456789ABCDEF01234567", "abc123", ""])
def test_a_fork_step_that_cannot_read_the_head_commit_refuses(sha, tmp_path):
    _run_fork_step("someone/repo", "issue_comment", "@claude review", "a.py", 1, False, tmp_path, sha=sha)


@pytest.mark.parametrize("path", ["sitecustomize.py", "lib/usercustomize.py", "x.pth", "deep/dir/Evil.PTH"])
def test_a_fork_adding_a_python_startup_file_is_refused(path, tmp_path):
    # The hooks run python3 in the fork's checkout; Python imports these at startup from any folder on its path.
    _run_fork_step("someone/repo", "issue_comment", "@claude review", f"a.py\n{path}", 1, False, tmp_path)


@pytest.mark.parametrize("header", ["new file mode 120000", "new mode 120000"])
def test_a_fork_adding_a_symlink_is_refused(header, tmp_path):
    diff = f"diff --git a/docs/x.md b/docs/x.md\n{header}\n--- /dev/null\n+++ b/docs/x.md\n+/proc/self/environ\n"
    _run_fork_step("someone/repo", "issue_comment", "@claude review", "docs/x.md", 1, False, tmp_path, diff=diff)


def test_a_fork_run_installs_nothing():
    # An editable install links the workspace, which the action fills with the fork's head.
    installs = [s for s in _claude_job()["steps"] if re.match(r"(uv pip|pnpm -C web) install", str(s.get("run", "")))]

    setups = [
        s
        for s in _claude_job()["steps"]
        if str(s.get("uses", "")).startswith(("astral-sh/setup-uv@", "pnpm/action-setup@", "actions/setup-node@"))
    ]

    assert installs and len(setups) == 3
    for step in installs + setups:
        assert step["if"] == "steps.fork.outputs.fork != 'true'", step


def test_an_instruction_file_in_a_non_ascii_folder_is_refused(tmp_path):
    _run_fork_step("someone/repo", "issue_comment", "@claude review", "docs/\u00e9/CLAUDE.md", 1, False, tmp_path)


@pytest.mark.parametrize("step_id", ["fork", "mode"])
def test_no_check_on_untrusted_text_pipes_into_grep_q(step_id):
    # Under pipefail `printf | grep -q` fails open on a long input, and a comment can be 64 KB. Use a here-string.
    # Comments may name the pattern, so only the code lines count.
    (step,) = [s for s in _claude_job()["steps"] if s.get("id") == step_id]
    code = "\n".join(line for line in step["run"].splitlines() if not line.lstrip().startswith("#"))

    assert not re.search(r"\|\s*grep\s+-[a-zA-Z]*q", code)


def _head_check_step() -> dict:
    steps = _claude_job()["steps"]
    (step,) = [s for s in steps if s.get("name") == "Fork head unchanged since the file check"]
    return step


def test_the_head_is_checked_again_right_before_the_action_runs():
    steps = _claude_job()["steps"]
    step = _head_check_step()
    index = steps.index(step)

    assert steps[index + 1]["uses"].startswith("anthropics/claude-code-action@")
    assert step["if"] == "steps.fork.outputs.fork == 'true'"
    assert step["env"]["SHA"] == "${{ steps.fork.outputs.sha }}"
    assert "${{" not in step["run"], "pass values through env, not into the script"


@pytest.mark.parametrize(("now", "exit_code"), [(GOOD_SHA, 0), ("f" * 40, 1)])
def test_a_fork_that_pushed_after_the_file_check_is_refused(now, exit_code, tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    gh = fake_bin / "gh"
    gh.write_text('#!/bin/sh\ncase "$*" in\n  *.head.sha*) echo "$FAKE_NOW" ;;\n  *) exit 2 ;;\nesac\n')
    gh.chmod(0o755)

    result = subprocess.run(
        ["bash", "-c", _head_check_step()["run"]],
        env={
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_NOW": now,
            "REPO": "owner/repo",
            "NUMBER": "7",
            "SHA": GOOD_SHA,
        },
        capture_output=True,
    )

    assert result.returncode == exit_code, result.stderr


def test_the_fork_step_reads_names_from_the_files_api():
    run = _fork_step()["run"]

    assert "gh api --paginate \"repos/$REPO/pulls/$NUMBER/files\" --jq '.[].filename'" in run


def test_a_fork_review_cannot_read_the_git_folder(tmp_path):
    denied = _denied_tools("@claude review", tmp_path, fork="true")

    for tool in ("Read", "Grep", "Glob"):
        assert {f"{tool}(./.git)", f"{tool}(./.git/**)"} <= denied


def test_a_fork_review_is_told_which_commit_to_name(tmp_path):
    outputs = _mode_outputs("@claude review", tmp_path, fork="true", sha=GOOD_SHA)

    assert f"Reviewed commit {GOOD_SHA}" in outputs["note"]


def test_the_mode_step_is_given_the_commit_the_fork_step_read():
    job = _claude_job()
    (step,) = [s for s in job["steps"] if s.get("id") == "mode"]

    assert step["env"]["SHA"] == "${{ steps.fork.outputs.sha }}"


def test_a_very_long_review_comment_still_gets_the_read_only_denies(tmp_path):
    body = "@claude review\n" + "padding " * 10000
    assert len(body) > 64 * 1024

    assert _denied_tools(body, tmp_path) >= READ_ONLY


def test_the_mode_step_is_told_whether_the_pull_request_is_a_fork():
    job = _claude_job()
    (step,) = [s for s in job["steps"] if s.get("id") == "mode"]

    assert step["env"]["FORK"] == "${{ steps.fork.outputs.fork }}"


def test_the_checkout_takes_the_default_ref_of_this_repository():
    steps = _claude_job()["steps"]
    checkouts = [s for s in steps if s.get("uses", "").startswith("actions/checkout@")]

    assert checkouts
    for step in checkouts:
        assert "ref" not in step.get("with", {})
        assert "repository" not in step.get("with", {})


@pytest.mark.parametrize("key", ["restrict_untrusted_prs", "allowed_non_write_users", "allowed_bots"])
def test_the_action_keeps_its_own_untrusted_input_handling(key):
    steps = _claude_job()["steps"]
    (action,) = [s for s in steps if s.get("uses", "").startswith("anthropics/claude-code-action@")]

    assert key not in action["with"]


def test_the_action_allows_fork_prs_and_turns_the_stop_gate_off_for_them():
    steps = _claude_job()["steps"]
    (action,) = [s for s in steps if s.get("uses", "").startswith("anthropics/claude-code-action@")]

    assert action["with"]["allow_fork_prs"] == "true"
    assert action["env"]["SHORTLIST_STOP_GATE"] == "${{ steps.fork.outputs.fork == 'true' && '0' || '1' }}"


def test_a_fork_never_gets_the_edit_run_even_when_a_later_line_asks_for_a_review(tmp_path):
    outputs = _mode_outputs("@claude go\n@claude review", tmp_path, fork="true", sha=GOOD_SHA)

    assert set(outputs["deny"].split(",")) >= READ_ONLY
    assert "from a fork" in outputs["note"]
