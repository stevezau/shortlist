"""The Claude Code hooks in .claude/hooks/, driven as subprocesses with hand-built hook JSON."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
HOOKS = REPO / ".claude" / "hooks"
VERSIONS = Path("shortlist/server/db/alembic/versions")
FROZEN_FILE = "0029_run_user_reason.py"

BIN_DIR = str(Path(sys.executable).parent)
RUFF = shutil.which("ruff", path=os.pathsep.join([BIN_DIR, os.environ.get("PATH", "")]))

needs_ruff = pytest.mark.skipif(RUFF is None, reason="ruff is not installed")


def run_hook(
    name: str, payload: dict, project: Path, tmp: Path, timeout: int = 120, **env_extra: str
) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTEST_", "SHORTLIST_STOP_GATE")) and k != "PYTHONPATH"
    }
    env["PATH"] = os.pathsep.join([BIN_DIR, env.get("PATH", "")])
    env["CLAUDE_PROJECT_DIR"] = str(project)
    (tmp / "tmp").mkdir(exist_ok=True)
    env["TMPDIR"] = str(tmp / "tmp")
    env.update(env_extra)
    return subprocess.run(
        [sys.executable, str(HOOKS / f"{name}.py")],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        env=env,
        cwd=project,
        timeout=timeout,
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    return root


class TestRuffAfterEdit:
    def edit_payload(self, file: Path) -> dict:
        return {"tool_name": "Edit", "tool_input": {"file_path": str(file)}}

    @needs_ruff
    def test_a_badly_formatted_file_is_formatted_and_the_hook_exits_zero(self, project, tmp_path):
        file = project / "mod.py"
        file.write_text("x   =  {'a':1}\n")

        result = run_hook("ruff_after_edit", self.edit_payload(file), project, tmp_path)

        assert result.returncode == 0, result.stderr
        assert file.read_text() == 'x = {"a": 1}\n'

    @needs_ruff
    def test_a_lint_error_ruff_cannot_fix_is_reported_with_exit_two(self, project, tmp_path):
        file = project / "mod.py"
        file.write_text("x = undefined_name\n")

        result = run_hook("ruff_after_edit", self.edit_payload(file), project, tmp_path)

        assert result.returncode == 2
        assert "F821" in result.stderr

    @needs_ruff
    def test_an_unused_import_stays_in_the_file(self, project, tmp_path):
        file = project / "mod.py"
        file.write_text("import os\n\nx = 1\n")

        done = run_hook("ruff_after_edit", self.edit_payload(file), project, tmp_path)

        assert "import os" in file.read_text()
        assert done.returncode == 0

    @needs_ruff
    def test_a_noqa_for_an_ignored_rule_survives_the_fix(self, project, tmp_path):
        # The hook ignores F401, so RUF100 would call this noqa unused and delete it on every edit.
        (project / "pyproject.toml").write_text('[tool.ruff.lint]\nextend-select = ["RUF100"]\n')
        file = project / "mod.py"
        file.write_text("import os  # noqa: F401\n\nx = 1\n")

        done = run_hook("ruff_after_edit", self.edit_payload(file), project, tmp_path)

        assert "# noqa: F401" in file.read_text()
        assert done.returncode == 0

    @needs_ruff
    def test_a_python_file_outside_the_repo_is_left_alone(self, project, tmp_path):
        file = tmp_path / "elsewhere.py"
        file.write_text("x   =  1\n")

        result = run_hook("ruff_after_edit", self.edit_payload(file), project, tmp_path)

        assert result.returncode == 0
        assert file.read_text() == "x   =  1\n"

    def test_a_markdown_file_is_ignored(self, project, tmp_path):
        file = project / "notes.md"
        file.write_text("x   =  1\n")

        result = run_hook("ruff_after_edit", self.edit_payload(file), project, tmp_path)

        assert result.returncode == 0
        assert result.stderr == ""
        assert file.read_text() == "x   =  1\n"


class TestMigrationFreezeGuard:
    @pytest.fixture
    def repo(self, project: Path) -> Path:
        (project / "scripts").mkdir()
        shutil.copy(REPO / "scripts" / "check_migration_freeze.py", project / "scripts")
        versions = project / VERSIONS
        versions.mkdir(parents=True)
        shutil.copy(REPO / VERSIONS / FROZEN_FILE, versions)
        manifest = (REPO / VERSIONS.parent / "frozen_migrations.txt").read_text().splitlines()
        (versions.parent / "frozen_migrations.txt").write_text(
            "\n".join(line for line in manifest if line.startswith("0029  ")) + "\n"
        )
        return project

    def guard(self, repo: Path, tmp_path: Path, tool_name: str, tool_input: dict):
        payload = {"tool_name": tool_name, "tool_input": tool_input}
        return run_hook("migration_freeze_guard", payload, repo, tmp_path)

    def test_an_executable_edit_to_a_frozen_migration_is_denied(self, repo, tmp_path):
        file = repo / VERSIONS / FROZEN_FILE
        edit = {"file_path": str(file), "old_string": '"reason"', "new_string": '"why"', "replace_all": True}

        result = self.guard(repo, tmp_path, "Edit", edit)

        assert result.returncode == 0
        output = json.loads(result.stdout)["hookSpecificOutput"]
        assert output["permissionDecision"] == "deny"
        assert "--amend 0029" in output["permissionDecisionReason"]
        assert "new migration" in output["permissionDecisionReason"]

    def test_a_docstring_only_edit_is_allowed(self, repo, tmp_path):
        file = repo / VERSIONS / FROZEN_FILE
        edit = {"file_path": str(file), "old_string": "(issue #3)", "new_string": "(issue three)"}

        result = self.guard(repo, tmp_path, "Edit", edit)

        assert result.returncode == 0
        assert result.stdout == ""

    def test_a_write_that_changes_executable_content_is_denied(self, repo, tmp_path):
        file = repo / VERSIONS / FROZEN_FILE
        content = file.read_text().replace("nullable=True", "nullable=False")

        result = self.guard(repo, tmp_path, "Write", {"file_path": str(file), "content": content})

        assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"

    def test_a_multi_edit_is_judged_on_the_combined_result(self, repo, tmp_path):
        file = repo / VERSIONS / FROZEN_FILE
        edits = [
            {"old_string": "(issue #3)", "new_string": "(issue three)"},
            {"old_string": "nullable=True", "new_string": "nullable=False"},
        ]

        result = self.guard(repo, tmp_path, "MultiEdit", {"file_path": str(file), "edits": edits})

        assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"

    def test_an_edit_whose_old_string_is_missing_is_left_to_fail_on_its_own(self, repo, tmp_path):
        file = repo / VERSIONS / FROZEN_FILE
        edit = {"file_path": str(file), "old_string": "no such text", "new_string": "x"}

        result = self.guard(repo, tmp_path, "Edit", edit)

        assert result.returncode == 0
        assert result.stdout == ""

    def test_a_new_unlisted_migration_is_allowed(self, repo, tmp_path):
        file = repo / VERSIONS / "0999_new.py"
        file.write_text('revision = "0999"\nx = 1\n')

        result = self.guard(
            repo, tmp_path, "Edit", {"file_path": str(file), "old_string": "x = 1", "new_string": "x = 2"}
        )

        assert result.returncode == 0
        assert result.stdout == ""

    def test_an_unrelated_file_is_allowed(self, repo, tmp_path):
        file = repo / "shortlist" / "other.py"
        file.parent.mkdir(exist_ok=True)
        file.write_text("x = 1\n")

        result = self.guard(
            repo, tmp_path, "Edit", {"file_path": str(file), "old_string": "x = 1", "new_string": "x = 2"}
        )

        assert result.returncode == 0
        assert result.stdout == ""


MODULE = "VALUE = 1\n"
UNFORMATTED = "VALUE   = 1\n"


@needs_ruff
class TestStopGate:
    @pytest.fixture
    def repo(self, project: Path) -> Path:
        (project / "shortlist").mkdir()
        (project / "shortlist" / "mod.py").write_text(MODULE)
        return project

    def transcript(self, tmp_path: Path, *edited: Path) -> Path:
        lines = [{"type": "user", "message": {"role": "user", "content": "hi"}}]
        for file in edited:
            block = {"type": "tool_use", "name": "Edit", "input": {"file_path": str(file)}}
            lines.append({"type": "assistant", "message": {"role": "assistant", "content": [block]}})
        path = tmp_path / "transcript.jsonl"
        path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
        return path

    def stop(self, repo: Path, tmp_path: Path, *edited: Path, **env: str):
        payload = {
            "session_id": "s1",
            "transcript_path": str(self.transcript(tmp_path, *edited)),
            "hook_event_name": "Stop",
            "stop_hook_active": False,
        }
        return run_hook("stop_gate", payload, repo, tmp_path, **env)

    def subagent_stop(self, repo: Path, tmp_path: Path, *edited: Path):
        agent_transcript = self.transcript(tmp_path, *edited).rename(tmp_path / "agent.jsonl")
        payload = {
            "session_id": "s1",
            "agent_id": "a1",
            "agent_type": "implementer",
            "transcript_path": str(self.transcript(tmp_path)),
            "agent_transcript_path": str(agent_transcript),
            "hook_event_name": "SubagentStop",
            "stop_hook_active": False,
        }
        return run_hook("stop_gate", payload, repo, tmp_path)

    def test_a_ruff_failure_blocks_the_stop(self, repo, tmp_path):
        edited = repo / "shortlist" / "mod.py"
        edited.write_text(UNFORMATTED)

        result = self.stop(repo, tmp_path, edited)

        assert result.returncode == 2
        assert "ruff format --check failed" in result.stderr

    def test_a_clean_edit_lets_the_stop_through(self, repo, tmp_path):
        result = self.stop(repo, tmp_path, repo / "shortlist" / "mod.py")

        assert result.returncode == 0, result.stderr

    def test_a_failing_test_in_an_edited_file_neither_runs_nor_blocks_the_stop(self, repo, tmp_path):
        test_file = repo / "tests" / "unit" / "test_mod.py"
        test_file.parent.mkdir(parents=True)
        test_file.write_text('def test_value():\n    open("ran", "w").close()\n    assert False\n')

        result = self.stop(repo, tmp_path, repo / "shortlist" / "mod.py", test_file)

        assert result.returncode == 0, result.stderr
        assert not (repo / "ran").exists()

    def test_a_subagent_is_gated_on_its_own_edits(self, repo, tmp_path):
        edited = repo / "shortlist" / "mod.py"
        edited.write_text(UNFORMATTED)

        result = self.subagent_stop(repo, tmp_path, edited)

        assert result.returncode == 2
        assert "ruff format --check failed" in result.stderr

    def test_a_subagent_without_python_edits_stops_at_once(self, repo, tmp_path):
        (repo / "shortlist" / "mod.py").write_text(UNFORMATTED)

        assert self.subagent_stop(repo, tmp_path).returncode == 0

    def test_a_session_without_python_edits_exits_zero_at_once(self, repo, tmp_path):
        result = self.stop(repo, tmp_path)

        assert result.returncode == 0
        assert result.stderr == ""

    def test_the_gate_gives_up_after_three_blocks(self, repo, tmp_path):
        edited = repo / "shortlist" / "mod.py"
        edited.write_text(UNFORMATTED)

        codes = [self.stop(repo, tmp_path, edited).returncode for _ in range(3)]
        fourth = self.stop(repo, tmp_path, edited)

        assert codes == [2, 2, 2]
        assert fourth.returncode == 0
        assert "gave up" in fourth.stderr

    def test_the_next_turn_is_gated_again_after_the_gate_gives_up(self, repo, tmp_path):
        edited = repo / "shortlist" / "mod.py"
        edited.write_text(UNFORMATTED)
        for _ in range(4):
            self.stop(repo, tmp_path, edited)

        assert self.stop(repo, tmp_path, edited).returncode == 2

    def test_a_passing_stop_resets_the_block_count(self, repo, tmp_path):
        edited = repo / "shortlist" / "mod.py"
        edited.write_text(UNFORMATTED)
        for _ in range(2):
            assert self.stop(repo, tmp_path, edited).returncode == 2
        edited.write_text(MODULE)
        assert self.stop(repo, tmp_path, edited).returncode == 0
        edited.write_text(UNFORMATTED)

        codes = [self.stop(repo, tmp_path, edited).returncode for _ in range(3)]

        assert codes == [2, 2, 2]

    def test_the_opt_out_variable_skips_every_check(self, repo, tmp_path):
        edited = repo / "shortlist" / "mod.py"
        edited.write_text(UNFORMATTED)

        result = self.stop(repo, tmp_path, edited, SHORTLIST_STOP_GATE="0")

        assert result.returncode == 0


class TestNoMergeGuard:
    """Agents merge into dev only, and never label past the review gate or push a protected branch."""

    @pytest.fixture
    def cwd(self, project: Path) -> Path:
        def git(*args: str) -> None:
            subprocess.run(["git", *args], cwd=project, check=True, capture_output=True)

        git("init", "-q", "-b", "dev")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        git("commit", "-q", "--allow-empty", "-m", "base")
        return project

    def run(self, cwd: Path, tmp_path: Path, command: str, branch: str, gh: str = "exit 1"):
        """Runs the guard with `gh` as the script on the PATH, so no test reaches GitHub."""
        subprocess.run(["git", "switch", "-qC", branch], cwd=cwd, check=True, capture_output=True)
        stub = tmp_path / "bin" / "gh"
        stub.parent.mkdir(exist_ok=True)
        stub.write_text(f"#!/bin/sh\n{gh}\n")
        stub.chmod(0o755)
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
        path = os.pathsep.join([str(stub.parent), os.environ["PATH"]])
        return run_hook("no_merge_guard", payload, cwd, tmp_path, PATH=path)

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr merge 5",
            "gh pr merge",
            "cd x && gh pr merge --squash 5",
            'echo "gh pr merge"',
            "gh api repos/o/r/pulls/5/merge -X PUT",
            "gh api -X POST repos/o/r/merges",
            "gh api repos/o/r/pulls/5/merge --jq '.a | .b' -XPUT",
            "gh api repos/o/r/pulls/5/reviews -f event=APPROVE",
            "gh api --method=PUT repos/o/r/rulesets/1 --input rules.json",
            "gh api -X DELETE repos/o/r/branches/dev/protection",
            # Each call is judged alone: a read beside a write doesn't hide it.
            "gh api repos/o/r/merges -f base=master && gh api -X GET repos/o/r/commits/master",
            'gh api -X PUT "repos/o/r/pulls/$(cat n | head -1)/merge"',
            "gh api -X PUT repos/o/r/pulls/$(cat n)/merge",
            "gh api -X PUT repos/o/r/pulls/`cat n`/merge",
            "sha=$(gh api -X PUT repos/o/r/pulls/5/merge --jq .sha)",
            "gh api graphql -F query=@- <<'EOF'\nmutation { x }\nEOF",
            'echo \'{"labels": ["ai-review-override"]}\' | gh api repos/o/r/issues/5/labels --input -',
            "gh api -X PUT repos/o/r/contents/README.md -f branch=dev",
            "gh api -X PATCH repos/o/r/git/refs/heads/dev -f sha=abc",
            "gh api repos/o/r/issues/5/labels -f labels[]=ai-review-override",
            "gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
            "bash -c 'gh api -X PUT repos/o/r/pulls/5/merge'",
            "gh pr edit 5 --add-label ai-review-override",
            "gh issue edit 5 --add-label=ai-review-override",
            "gh -R o/r pr merge 3",
            "gh --repo x pr merge 3",
            "gh pr --repo x merge 3",
            "gh -R o/r pr review 3 --approve",
            "bash -c 'gh -R o/r pr merge 9'",
            "gh -R o/r pr edit 5 --add-label ai-review-override",
            "gh pr edit 5 --add-label bug,ai-review-override",
            'gh pr edit 5 --add-label "ai-review-override"',
            "gh pr edit 5 --add-label AI-Review-Override",
            "git push origin dev",
            "git push origin HEAD:dev",
            "git -C . push origin HEAD:dev",
            "git -c a=b push origin dev",
            "/usr/bin/git push origin main",
            "sh -c 'git push origin master'",
            "git push origin +HEAD:dev",
            "git push origin refs/heads/dev",
            "git push origin HEAD:refs/heads/master",
            "git push origin :dev",
            "git push origin --delete dev",
            "git push -d origin dev",
            "git push origin --delete agent/x dev",
            "git push origin :refs/heads/dev",
            "git push --delete agent/x",
            "git push -d origin",
            "git push origin --delete HEAD",
            "git push origin --delete refs/heads/dev",
            "git push origin --delete agent/*",
            "git push origin HEAD:heads/dev",
            "git push --prune origin refs/heads/*:refs/heads/*",
            "git push --prune origin agent/x",
            "git push origin --delete refs/tags/agent/x",
            "git push origin refs/heads/*:refs/heads/*",
            "git push -fd origin agent/x",
            "git push --force origin agent/x",
            "git push -f",
            "git push --force-with-lease origin agent/x",
            "git push origin +agent/x",
            "git push --all origin",
            "git push --mirror origin",
            "git fetch && git push origin dev",
            'git commit -m "never git push origin dev"',
            # A backslash-newline continues the command, so the push still names dev.
            "git push origin \\\n  HEAD:dev",
            "git push \\\n origin dev",
            "git push origin dev\\\n",
            # --repo supplies the remote, so the first positional is already a refspec.
            "git push --repo=origin dev",
            "git push --repo origin HEAD:dev",
            # After a directory change the branch can't be known from the cwd.
            "cd ../x && git push",
            "(cd ../x; git push)",
            "pushd ../x && git push origin HEAD",
            "cd ../x && git push origin",
            # Any one-letter global option still leads to push.
            "git -p push origin dev",
            "git -P push origin dev",
            # An empty quote pair splits a command name without changing what the shell runs.
            "g''h pr merge 5",
            'gi""t push origin dev',
            "gh pr mer''ge 5",
            # Quoting or escaping a word doesn't change the word the shell builds.
            'git push origin "de"v',
            'git "push" origin dev',
            "git 'push' origin dev",
            'gh "pr" merge 5',
            "gh pr 'merge' 5",
            "git push origin d\\ev",
            # An empty or spaced value still belongs to its flag; it doesn't hide the word after it.
            'git -C "" push origin dev',
            "git --namespace '' push origin dev",
            'gh pr -R "" merge 5',
            'bash -lc "git -C \\"\\" push origin dev"',
            'sh -c "gh -R \\"\\" pr merge 5"',
            'gh pr --repo="" merge 5',
            'git -C "" checkout dev && git push',
            'git -C "a b" checkout dev && git push',
            # What sits between two quoted words is not quoted.
            'echo "a" && cd x && git push "origin"',
            # A branch switch earlier in the command moves the checkout the cwd branch was read from.
            "git checkout dev && git push",
            "git switch dev && git push origin HEAD",
            "cd&&git push origin HEAD",
            "bash -lc 'cd ../x && git push'",
            # A shell keyword or wrapper before the move doesn't hide it.
            "if true; then cd x; git push origin HEAD; fi",
            "while true; do cd x; git push origin HEAD; done",
            "! cd x && git push origin HEAD",
            "time cd x; git push",
            "if true; then git checkout dev; git push; fi",
            "env -C x git push",
            "env -u FOO -C x git push",
            # Only a new agent/ branch is exempt from the move rule.
            "git checkout -b feature/x && git push",
            "git switch -c dev && git push -u origin HEAD",
            "git checkout -b dev && git push",
            "git checkout -f dev && git push",
        ],
    )
    def test_denied(self, cwd, tmp_path, command):
        result = self.run(cwd, tmp_path, command, "agent/x")

        assert result.returncode == 2, command
        assert result.stderr.strip() and "\n" not in result.stderr.strip()

    @pytest.mark.parametrize(
        "command", ["gh pr merge 5", "gh pr merge 5 --merge", "gh pr merge 5 --squash --auto --delete-branch"]
    )
    def test_a_merge_into_dev_is_allowed(self, cwd, tmp_path, command):
        result = self.run(cwd, tmp_path, command, "agent/x", gh='[ "$3" = 5 ] && echo dev')

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize("gh", ["echo master", "exit 1", "true"])
    def test_a_merge_into_another_or_unknown_branch_is_denied(self, cwd, tmp_path, gh):
        result = self.run(cwd, tmp_path, "gh pr merge 5 --merge", "agent/x", gh=gh)

        assert result.returncode == 2
        assert "dev only" in result.stderr

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr merge",
            "gh pr merge 5 --admin",
            "gh pr merge 5 --merge -R o/other",
            "gh pr edit 5 --base master && gh pr merge 5 --merge",
            "gh pr merge 5 --merge; gh pr merge 6 --merge",
            "gh pr merge 5 --merge && gh pr review 5 --approve",
        ],
    )
    def test_a_merge_that_is_not_the_whole_plain_command_is_denied(self, cwd, tmp_path, command):
        assert self.run(cwd, tmp_path, command, "agent/x", gh="echo dev").returncode == 2, command

    @pytest.mark.parametrize(
        "command",
        [
            "gh api repos/o/r/code-scanning/alerts --paginate",
            "gh api repos/o/r/rulesets",
            "gh api -X GET repos/o/r/contents/README.md -f ref=dev",
            "gh api repos/o/r/pulls/5/reviews",
            "gh api repos/o/r/contents/x --jq .content | cut -f1",
            "gh api repos/o/r/pulls/5/reviews; rm -f /tmp/x",
            "gh api -X PATCH repos/o/r/code-scanning/alerts/7 -f state=dismissed",
            "gh api repos/o/r/pulls/5/comments/9/replies -f body='fixed in src/reviews/x.py'",
            "gh api graphql -f query='query { viewer { login } }'",
        ],
    )
    def test_other_api_calls_are_allowed(self, cwd, tmp_path, command):
        result = self.run(cwd, tmp_path, command, "agent/x")

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        "command",
        ["git push", "git push origin", "git push -u origin", "git push origin HEAD", "git push -o ci.skip origin"],
    )
    def test_a_push_with_no_named_branch_is_denied_on_a_protected_branch(self, cwd, tmp_path, command):
        assert self.run(cwd, tmp_path, command, "dev").returncode == 2, command

    @pytest.mark.parametrize(
        "command",
        [
            "git push origin agent/dev-tools",
            "git push origin dev-fixes",
            "git push -u origin agent/issue-1",
            "git push",
            "git push origin HEAD",
            "git push origin v1.2.3",
            "git push origin --delete agent/codeql-skip-tests",
            "git push -d origin agent/x",
            "git push origin --delete agent/a agent/b",
            "git push origin --delete feature/y",
            "git push origin :feature/y",
            "git push origin --delete agent/x stevezau/fix-y",
            "git push origin --delete dependabot/github_actions/x",
            "git push origin :agent/x",
            "git push origin :refs/heads/agent/x",
            "cd ../x && git push origin agent/x",
            "git -p push origin agent/x",
            "git push --repo=origin agent/x",
            "git push origin \\\n  agent/x",
            "git push --repo origin agent/x",
            'git commit -m "cd into it" && git push origin agent/x',
            'git commit -m "run cd x" && git push',
            'git commit -m "git checkout dev" && git push',
            'git commit -m "fix; cd x" && git push',
            """git commit -m "don't cd; git checkout x" && git push""",
            "git commit -F - <<'EOF' && git push\nfix it\ncd into the dir first\nEOF\n",
            "git commit -m \"$(cat <<'EOF'\nfix it\ncd into the dir first\nEOF\n)\" && git push",
            # A reset moves the branch's commit, never the branch; a path checkout or an agent/ switch stays on agent/.
            "git reset --soft HEAD~1 && git commit -m x && git push",
            "git -C . reset --hard origin/dev && git push",
            "git checkout -- f && git push",
            "git checkout -f -- f && git push",
            "git checkout agent/x && git push",
            "git switch agent/y && git push",
            # Creating an agent branch puts the checkout on it, so a push after is the agent's own.
            "git checkout -b agent/x && git push",
            "git checkout -b agent/x && git push -u origin HEAD",
            "git switch -c agent/x && git push -u origin HEAD",
            "git checkout -b agent/x origin/dev && git push -u origin HEAD",
            "gh pr create --base dev --draft",
            'gh pr create --draft --base dev --title "feat: enforce the review lifecycle" --body-file b.md',
            'gh pr create --title "fix: merge two helpers"',
            "gh pr view 5 --json reviews",
            'gh pr list --search "review-requested:@me"',
            "gh pr checks 5",
            "gh pr edit 5 --add-label bug --body ai-review-override",
            "gh pr view 5",
            "gh pr edit 5 --add-label bug",
            "gh issue list --search ai-review-override",
            "gh workflow run ci.yml --ref agent/x",
            'git commit -m "docs: say how dev moves"',
        ],
    )
    def test_allowed(self, cwd, tmp_path, command):
        result = self.run(cwd, tmp_path, command, "agent/x")

        assert result.returncode == 0, result.stderr

    @pytest.mark.parametrize(
        "repeated",
        [
            "git" + " --git-dir ---" * 100,
            "git" + " -C" * 100,
            "gh" + " -R" * 100,
            "gh" + " --draft" * 100,
            "env" + " -a" * 100,
            "env -x " * 100,
            "env -x time " * 100,
            "env -c " * 900,
            '\\" ' * 2000,
        ],
    )
    def test_a_repetitive_command_does_not_stall_the_guard(self, cwd, tmp_path, repeated):
        """A hook that runs past its limit in settings.json (10 s) blocks nothing, so the push would go through."""
        command = f"{repeated} !; git push origin dev"
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}

        result = run_hook("no_merge_guard", payload, cwd, tmp_path, timeout=10)

        assert result.returncode == 2

    @pytest.mark.parametrize("command", ["git -C {other} push origin HEAD", "git -C {other} push"])
    def test_a_push_through_dash_c_is_judged_on_that_directory_branch(self, cwd, tmp_path, command):
        other = tmp_path / "other"
        other.mkdir()
        for args in (["init", "-q", "-b", "dev"], ["commit", "-q", "--allow-empty", "-m", "base"]):
            subprocess.run(
                ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                cwd=other,
                check=True,
                capture_output=True,
            )

        result = self.run(cwd, tmp_path, command.format(other=other), "agent/x")

        assert result.returncode == 2, command

    @pytest.mark.parametrize("command", ["git push origin --delete v1.2.3", "git push origin :v1.2.3"])
    def test_deleting_a_tag_by_its_short_name_is_blocked(self, cwd: Path, tmp_path: Path, command: str):
        subprocess.run(["git", "tag", "v1.2.3"], cwd=cwd, check=True, capture_output=True)
        result = self.run(cwd, tmp_path, command, "agent/x")
        assert result.returncode == 2
        assert "tag" in result.stderr

    def test_a_tag_delete_through_dash_c_is_judged_on_that_directory_tags(self, cwd: Path, tmp_path: Path):
        other = tmp_path / "other"
        other.mkdir()
        for args in (["init", "-q", "-b", "dev"], ["commit", "-q", "--allow-empty", "-m", "base"], ["tag", "v1.2.3"]):
            subprocess.run(
                ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                cwd=other,
                check=True,
                capture_output=True,
            )

        result = self.run(cwd, tmp_path, f"git -C {other} push origin --delete v1.2.3", "agent/x")

        assert result.returncode == 2
        assert "tag" in result.stderr

    def test_a_branch_delete_is_refused_when_git_cannot_say_whether_it_is_a_tag(self, cwd: Path, tmp_path: Path):
        no_git = tmp_path / "no-git"
        no_git.mkdir()
        payload = {
            "tool_name": "Bash",
            "tool_input": {"command": "git push origin --delete feature/y"},
            "cwd": str(cwd),
        }

        result = run_hook("no_merge_guard", payload, cwd, tmp_path, PATH=str(no_git))

        assert result.returncode == 2
        assert "tag" in result.stderr

    def run_mcp(self, cwd: Path, tmp_path: Path, tool: str, tool_input: dict):
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(cwd)}
        return run_hook("no_merge_guard", payload, cwd, tmp_path)

    @pytest.mark.parametrize(
        ("tool", "tool_input"),
        [
            # A plugin-installed GitHub server has another prefix, so the settings deny list never sees it.
            ("mcp__plugin_github_github__merge_pull_request", {"pullNumber": 5}),
            ("mcp__plugin_github_github__pull_request_review_write", {"method": "create", "event": "APPROVE"}),
            ("mcp__plugin_github_github__push_files", {"branch": "dev"}),
            ("mcp__github__issue_write", {"method": "update", "labels": ["bug", "ai-review-override"]}),
            # GitHub label names ignore case, so this applies the real label.
            ("mcp__github__issue_write", {"method": "update", "labels": ["AI-Review-Override"]}),
            ("mcp__plugin_github_github__issue_write", {"issue": {"labels": "ai-review-override"}}),
            ("mcp__github__issue_write", {"labels": [{"name": "ai-review-override", "color": "B60205"}]}),
            ("mcp__github__issue_write", {"labels": [" ai-review-override "]}),
            ("mcp__github__issue_write", {"labels": "bug,ai-review-override"}),
            ("mcp__plugin_github_github__create_or_update_file", {"path": "x", "branch": "dev"}),
            ("mcp__plugin_github_github__delete_file", {"path": "x", "branch": "dev"}),
            # The server name is the user's choice; matchers are case-sensitive.
            ("mcp__GitHub__merge_pull_request", {"pullNumber": 5}),
            ("mcp__gh__issue_write", {"labels": ["ai-review-override"]}),
            ("mcp__GitHub__push_files", {"branch": "dev"}),
            ("mcp__github__delete_repository", {"repo": "x"}),
            ("mcp__plugin_github_github__delete_repository", {"repo": "x"}),
            ("mcp__gh__delete_repository", {"repo": "x"}),
            # The merge and review names are GitHub's alone, so any server is refused them.
            ("mcp__fs__merge_pull_request", {"pullNumber": 5}),
            ("mcp__forge__pull_request_review_write", {"method": "create"}),
            # The label is refused under any tool, since a server's name says nothing of what it reaches.
            ("mcp__context7__query-docs", {"labels": ["ai-review-override"]}),
        ],
    )
    def test_github_mcp_merges_writes_and_the_override_label_are_denied(self, cwd, tmp_path, tool, tool_input):
        result = self.run_mcp(cwd, tmp_path, tool, tool_input)

        assert result.returncode == 2, tool
        assert result.stderr.strip() and "\n" not in result.stderr.strip()

    @pytest.mark.parametrize(
        ("tool", "tool_input"),
        [
            ("mcp__github__issue_write", {"method": "update", "labels": ["bug"], "body": "add ai-review-override"}),
            ("mcp__github__update_pull_request", {"pullNumber": 5, "body": "the ai-review-override label"}),
            ("mcp__github__pull_request_read", {"method": "get", "pullNumber": 5}),
            ("mcp__context7__query-docs", {"labels": ["bug"]}),
            # File writes are common tool names; only a server named for GitHub is refused them.
            ("mcp__fs__delete_file", {"path": "x"}),
            ("mcp__fs__delete_repository", {"path": "x"}),
        ],
    )
    def test_other_mcp_calls_are_allowed(self, cwd, tmp_path, tool, tool_input):
        assert self.run_mcp(cwd, tmp_path, tool, tool_input).returncode == 0

    def test_settings_register_the_guard_on_every_mcp_server(self):
        pre = json.loads((REPO / ".claude" / "settings.json").read_text())["hooks"]["PreToolUse"]

        for tool in (
            "mcp__github__issue_write",
            "mcp__plugin_github_github__merge_pull_request",
            "mcp__GitHub__x",
            "mcp__gh__x",
        ):
            commands = [h["command"] for entry in pre if re.fullmatch(entry["matcher"], tool) for h in entry["hooks"]]
            assert any("no_merge_guard.py" in command for command in commands), tool

    def test_settings_deny_review_and_leave_merges_and_the_api_to_the_guard(self):
        deny = json.loads((REPO / ".claude" / "settings.json").read_text())["permissions"]["deny"]

        assert "Bash(gh pr review *)" in deny
        assert not [rule for rule in deny if rule.startswith(("Bash(gh pr merge", "Bash(gh api"))]

    def test_settings_deny_github_mcp_merge_review_and_writes(self):
        deny = json.loads((REPO / ".claude" / "settings.json").read_text())["permissions"]["deny"]

        for tool in ("merge_pull_request", "pull_request_review_write", "push_files", "create_or_update_file"):
            assert f"mcp__github__{tool}" in deny
        assert "mcp__github__delete_file" in deny

    def test_settings_register_the_guard_on_bash(self):
        pre = json.loads((REPO / ".claude" / "settings.json").read_text())["hooks"]["PreToolUse"]

        commands = [h["command"] for entry in pre if entry["matcher"] == "Bash" for h in entry["hooks"]]
        assert any("no_merge_guard.py" in command for command in commands)


class TestPytestSerialize:
    """A pytest run is refused only while another pytest process works on the same project."""

    SLEEPER = (sys.executable, "-c", "import time; time.sleep(30)", "pytest")

    def _hook(self, project: Path, tmp_path: Path, command: str = "pytest tests/unit/test_x.py") -> str:
        payload = {"tool_name": "Bash", "tool_input": {"command": command}}
        done = run_hook("pytest_serialize", payload, project, tmp_path, timeout=30)
        assert done.returncode == 0, done.stderr
        return done.stdout

    @contextlib.contextmanager
    def _running(self, folder: Path, argv: tuple[str, ...] = SLEEPER) -> Iterator[None]:
        folder.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(argv, cwd=folder)
        try:
            yield
        finally:
            proc.kill()
            proc.wait()

    def _name(self, folder: Path, name: str) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n')
        return folder

    @pytest.mark.parametrize(
        "command",
        [
            "pytest tests/unit/test_x.py",
            "python -m pytest x",
            ".venv/bin/pytest tests",
            "pytest; echo done",
            "cd web && pytest&& echo",
            "(cd sub; pytest)",
        ],
    )
    def test_a_python_pytest_in_the_repo_blocks(self, project: Path, tmp_path: Path, command: str) -> None:
        with self._running(project):
            decision = json.loads(self._hook(project, tmp_path, command))["hookSpecificOutput"]

        assert decision["permissionDecision"] == "deny"
        assert "plex" not in decision["permissionDecisionReason"]

    @pytest.mark.parametrize("command", ["cat .claude/hooks/pytest_serialize.py", "ls tests/pytest-serialize"])
    def test_a_command_that_only_names_a_pytest_file_is_not_a_run(
        self, project: Path, tmp_path: Path, command: str
    ) -> None:
        with self._running(project):
            assert self._hook(project, tmp_path, command) == ""

    def test_a_non_python_process_naming_pytest_does_not_block(self, project: Path, tmp_path: Path) -> None:
        # The Claude CLI on GitHub carries `--allowedTools "Bash(pytest *)"` in its argv; it is not a test run.
        # `; :` stops bash from exec'ing into sleep, which would drop that argv.
        with self._running(project, ("bash", "-c", "sleep 30; :", "claude", "--allowedTools", "Bash(pytest *)")):
            assert self._hook(project, tmp_path) == ""

    def test_another_sessions_guard_hook_does_not_block(self, project: Path, tmp_path: Path) -> None:
        guard = (sys.executable, "-c", "import time; time.sleep(30)", ".claude/hooks/pytest_serialize.py")

        with self._running(project, guard):
            assert self._hook(project, tmp_path) == ""

    def test_a_pytest_in_another_checkout_of_this_project_blocks(self, project: Path, tmp_path: Path) -> None:
        """A worktree or a clone: another folder whose pyproject.toml names the same project."""
        self._name(project, tmp_path.name)
        clone = self._name(tmp_path / "clone", tmp_path.name)

        with self._running(clone / "sub"):
            assert '"deny"' in self._hook(project, tmp_path)

    @pytest.mark.parametrize("name", [None, "something-else"])
    def test_a_pytest_in_another_repo_does_not_block(self, project: Path, tmp_path: Path, name: str | None) -> None:
        """The other folder's name starts like the repo's, which a string prefix test would count."""
        self._name(project, tmp_path.name)
        other = tmp_path / f"{project.name}-2"
        if name:
            self._name(other, name)

        with self._running(other):
            assert self._hook(project, tmp_path) == ""


def test_every_hook_command_quotes_the_project_folder():
    """Unquoted, a checkout under a path with a space splits the command and the hook never runs."""
    hooks = json.loads((REPO / ".claude" / "settings.json").read_text())["hooks"]
    commands = [hook["command"] for entries in hooks.values() for entry in entries for hook in entry["hooks"]]

    assert commands
    for command in commands:
        quoted = re.search(r'"\$CLAUDE_PROJECT_DIR/([^"]+)"', command)
        assert quoted, command
        assert (REPO / quoted.group(1)).is_file(), command
