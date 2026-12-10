"""The Claude Code hooks in .claude/hooks/, driven as subprocesses with hand-built hook JSON."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HOOKS = REPO / ".claude" / "hooks"
VERSIONS = Path("shortlist/server/db/alembic/versions")
FROZEN_FILE = "0029_run_user_reason.py"

BIN_DIR = str(Path(sys.executable).parent)
RUFF = shutil.which("ruff", path=os.pathsep.join([BIN_DIR, os.environ.get("PATH", "")]))
sys.path.insert(0, str(HOOKS))
from review_paths import _untracked_lines as untracked_lines  # noqa: E402

needs_ruff = pytest.mark.skipif(RUFF is None, reason="ruff is not installed")


def run_hook(name: str, payload: dict, project: Path, tmp: Path, **env_extra: str) -> subprocess.CompletedProcess[str]:
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTEST_", "SHORTLIST_STOP_GATE", "SHORTLIST_REQUIRE_REVIEWERS")) and k != "PYTHONPATH"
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
        timeout=120,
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
PASSING_TEST = "from shortlist import mod\n\n\ndef test_value():\n    assert mod.VALUE == 1\n"
FAILING_TEST = "from shortlist import mod\n\n\ndef test_value():\n    assert mod.VALUE == 2\n"
GATE_ENV = {
    # The passing and failing test files are the same size, so a rewrite within the same second left a .pyc
    # that still looked current and the old test ran (1 in 3 runs flaked).
    "PYTHONDONTWRITEBYTECODE": "1",
    "SHORTLIST_STOP_GATE_PYTEST_ARGS": "-p no:xdist",
    "PYTEST_XDIST_AUTO_NUM_WORKERS": "0",
    "SHORTLIST_STOP_GATE_BUSY_WAIT_S": "0",
}


class TestStopGate:
    @pytest.fixture
    def repo(self, project: Path) -> Path:
        (project / "shortlist").mkdir()
        (project / "shortlist" / "__init__.py").write_text("")
        (project / "shortlist" / "mod.py").write_text(MODULE)
        (project / "tests" / "unit").mkdir(parents=True)
        (project / "conftest.py").write_text("")
        (project / "tests" / "unit" / "test_mod.py").write_text(PASSING_TEST)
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
        return run_hook("stop_gate", payload, repo, tmp_path, **{**GATE_ENV, **env})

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
        return run_hook("stop_gate", payload, repo, tmp_path, **GATE_ENV)

    def test_a_subagent_is_gated_on_its_own_edits(self, repo, tmp_path):
        (repo / "tests" / "unit" / "test_mod.py").write_text(FAILING_TEST)

        result = self.subagent_stop(repo, tmp_path, repo / "shortlist" / "mod.py")

        assert result.returncode == 2
        assert "pytest failed" in result.stderr

    def test_a_subagent_without_python_edits_stops_at_once(self, repo, tmp_path):
        (repo / "tests" / "unit" / "test_mod.py").write_text(FAILING_TEST)

        assert self.subagent_stop(repo, tmp_path).returncode == 0

    def test_a_session_without_python_edits_exits_zero_at_once(self, repo, tmp_path):
        result = self.stop(repo, tmp_path)

        assert result.returncode == 0
        assert result.stderr == ""

    def test_a_failing_mapped_test_blocks_the_stop(self, repo, tmp_path):
        (repo / "tests" / "unit" / "test_mod.py").write_text(FAILING_TEST)

        result = self.stop(repo, tmp_path, repo / "shortlist" / "mod.py")

        assert result.returncode == 2
        assert "pytest failed" in result.stderr
        assert "test_value" in result.stderr

    def test_a_passing_test_lets_the_stop_through(self, repo, tmp_path):
        result = self.stop(repo, tmp_path, repo / "shortlist" / "mod.py")

        assert result.returncode == 0, result.stderr

    def test_a_passing_scoped_run_is_not_failed_by_the_coverage_floor(self, repo, tmp_path):
        """The real pyproject measures coverage on every run and fails one under 80%, which a scoped run
        never reaches: every stop after a Python edit was blocked with all of its tests passing."""
        (repo / "pyproject.toml").write_text(
            '[tool.pytest.ini_options]\naddopts = "--cov=shortlist"\n\n[tool.coverage.report]\nfail_under = 80\n'
        )
        (repo / "shortlist" / "untested.py").write_text("".join(f"V{n} = {n}\n" for n in range(40)))

        result = self.stop(repo, tmp_path, repo / "shortlist" / "mod.py")

        assert result.returncode == 0, result.stderr

    def test_an_edited_test_file_is_run_directly(self, repo, tmp_path):
        test_file = repo / "tests" / "unit" / "test_mod.py"
        test_file.write_text(FAILING_TEST)

        result = self.stop(repo, tmp_path, test_file)

        assert result.returncode == 2

    def test_the_gate_gives_up_after_three_blocks(self, repo, tmp_path):
        (repo / "tests" / "unit" / "test_mod.py").write_text(FAILING_TEST)
        edited = repo / "shortlist" / "mod.py"

        codes = [self.stop(repo, tmp_path, edited).returncode for _ in range(3)]
        fourth = self.stop(repo, tmp_path, edited)

        assert codes == [2, 2, 2]
        assert fourth.returncode == 0
        assert "gave up" in fourth.stderr

    @needs_ruff
    def test_the_next_turn_is_gated_again_after_the_gate_gives_up(self, repo, tmp_path):
        (repo / "tests" / "unit" / "test_mod.py").write_text(FAILING_TEST)
        edited = repo / "shortlist" / "mod.py"
        for _ in range(4):
            self.stop(repo, tmp_path, edited)

        assert self.stop(repo, tmp_path, edited).returncode == 2

    def test_a_passing_run_resets_the_block_count(self, repo, tmp_path):
        test_file = repo / "tests" / "unit" / "test_mod.py"
        edited = repo / "shortlist" / "mod.py"
        test_file.write_text(FAILING_TEST)
        for _ in range(2):
            assert self.stop(repo, tmp_path, edited).returncode == 2
        test_file.write_text(PASSING_TEST)
        assert self.stop(repo, tmp_path, edited).returncode == 0
        test_file.write_text(FAILING_TEST)

        codes = [self.stop(repo, tmp_path, edited).returncode for _ in range(3)]

        assert codes == [2, 2, 2]

    def test_the_opt_out_variable_skips_every_check(self, repo, tmp_path):
        (repo / "tests" / "unit" / "test_mod.py").write_text(FAILING_TEST)

        result = self.stop(repo, tmp_path, repo / "shortlist" / "mod.py", SHORTLIST_STOP_GATE="0")

        assert result.returncode == 0

    @pytest.mark.skipif(shutil.which("pgrep") is None, reason="pgrep is not installed")
    def test_another_running_pytest_blocks_without_running_tests(self, repo, tmp_path):
        (repo / "tests" / "unit" / "test_mod.py").write_text(FAILING_TEST)
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "pytest"], cwd=repo)
        try:
            result = self.stop(repo, tmp_path, repo / "shortlist" / "mod.py")
        finally:
            sleeper.kill()
            sleeper.wait()

        assert result.returncode == 2
        assert "Another pytest is running" in result.stderr
        assert "pytest failed" not in result.stderr

    @pytest.mark.skipif(shutil.which("pgrep") is None, reason="pgrep is not installed")
    def test_a_pytest_that_never_finishes_cannot_trap_the_session(self, repo, tmp_path):
        (repo / "tests" / "unit" / "test_mod.py").write_text(FAILING_TEST)
        edited = repo / "shortlist" / "mod.py"
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "pytest"], cwd=repo)
        try:
            codes = [self.stop(repo, tmp_path, edited).returncode for _ in range(3)]
            fourth = self.stop(repo, tmp_path, edited)
        finally:
            sleeper.kill()
            sleeper.wait()

        assert codes == [2, 2, 2]
        assert fourth.returncode == 0
        assert "gave up" in fourth.stderr

    @pytest.mark.skipif(shutil.which("pgrep") is None, reason="pgrep is not installed")
    def test_the_gate_waits_for_another_pytest_then_runs_the_tests(self, repo, tmp_path):
        (repo / "tests" / "unit" / "test_mod.py").write_text(FAILING_TEST)
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(2)", "pytest"], cwd=repo)
        try:
            result = self.stop(repo, tmp_path, repo / "shortlist" / "mod.py", SHORTLIST_STOP_GATE_BUSY_WAIT_S="30")
        finally:
            sleeper.kill()
            sleeper.wait()

        assert result.returncode == 2
        assert "pytest failed" in result.stderr

    @needs_ruff
    def test_a_ruff_failure_blocks_the_stop(self, repo, tmp_path):
        (repo / "shortlist" / "mod.py").write_text("VALUE   = 1\n")

        result = self.stop(repo, tmp_path, repo / "shortlist" / "mod.py")

        assert result.returncode == 2
        assert "ruff format --check failed" in result.stderr


REVIEW_ENV = {**GATE_ENV, "SHORTLIST_REQUIRE_REVIEWERS": "1", "SHORTLIST_STOP_GATE_BASE": "dev"}


class TestStopGateReviewers:
    """With SHORTLIST_REQUIRE_REVIEWERS=1 a run may not finish a code change its reviewers never saw."""

    @pytest.fixture
    def repo(self, project: Path) -> Path:
        def git(*args: str) -> None:
            subprocess.run(["git", *args], cwd=project, check=True, capture_output=True)

        git("init", "-q", "-b", "dev")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        (project / "README.md").write_text("base\n")
        git("add", ".")
        git("commit", "-qm", "base")
        git("switch", "-qc", "agent/issue-1")
        return project

    def commit(self, repo: Path, relative: str, text: str) -> None:
        path = repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        subprocess.run(["git", "add", relative], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "change"], cwd=repo, check=True)

    def stop(
        self,
        repo: Path,
        tmp_path: Path,
        *agents: str,
        env: dict[str, str] | None = None,
        work: dict | None = None,
    ):
        """Stop with a transcript where the session did `work` (a tool_use block); by default it ran git commit."""
        if work is None:
            work = {"type": "tool_use", "name": "Bash", "input": {"command": "git commit -m 'change'"}}
        lines = [{"type": "user", "message": {"role": "user", "content": "go"}}]
        if work:
            lines.append({"type": "assistant", "message": {"role": "assistant", "content": [work]}})
        for agent in agents:
            block = {"type": "tool_use", "name": "Agent", "input": {"description": "review", "subagent_type": agent}}
            lines.append({"type": "assistant", "message": {"role": "assistant", "content": [block]}})
        transcript = tmp_path / "transcript.jsonl"
        transcript.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
        payload = {"session_id": "r1", "transcript_path": str(transcript), "hook_event_name": "Stop"}
        return run_hook("stop_gate", payload, repo, tmp_path, **(env or REVIEW_ENV))

    def test_settings_turn_the_reviewer_check_on_for_every_session(self):
        settings = json.loads((REPO / ".claude" / "settings.json").read_text())

        assert settings["env"]["SHORTLIST_REQUIRE_REVIEWERS"] == "1"

    def test_a_chat_only_session_on_a_branch_with_a_diff_is_not_blocked(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")

        assert self.stop(repo, tmp_path, work={}).returncode == 0

    def test_a_session_that_ran_git_commit_is_blocked(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Bash", "input": {"command": "cd x && git commit -m 'a b'"}}

        result = self.stop(repo, tmp_path, work=work)

        assert result.returncode == 2
        assert "code-review" in result.stderr
        assert "GitHub" not in result.stderr

    def test_a_session_that_edited_a_file_is_blocked(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Edit", "input": {"file_path": str(repo / "README.md")}}

        assert self.stop(repo, tmp_path, work=work).returncode == 2

    @pytest.mark.parametrize("command", ["git -C sub commit -m x", "git -c k=v commit -m x"])
    def test_git_commit_with_options_before_the_verb_is_blocked(self, repo, tmp_path, command):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Bash", "input": {"command": command}}

        assert self.stop(repo, tmp_path, work=work).returncode == 2

    @needs_ruff
    def test_a_reviewer_block_does_not_run_ruff_on_the_whole_repo(self, repo, tmp_path):
        (repo / "stray.py").write_text("X   =  1\n")
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")

        result = self.stop(repo, tmp_path)

        assert result.returncode == 2
        assert "Reviewers not run" in result.stderr
        assert "ruff" not in result.stderr

    def test_an_edit_outside_the_checkout_is_not_work_on_this_branch(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        elsewhere = tmp_path / "elsewhere" / "a.py"
        work = {"type": "tool_use", "name": "Write", "input": {"file_path": str(elsewhere), "content": "x"}}

        assert self.stop(repo, tmp_path, work=work).returncode == 0

    def add_worktree(self, repo: Path) -> Path:
        other = repo / "wt"
        subprocess.run(["git", "worktree", "add", "-q", "-b", "agent/other", str(other)], cwd=repo, check=True)
        return other

    def test_an_edit_in_another_worktree_is_not_work_on_this_branch(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        other = self.add_worktree(repo)
        work = {"type": "tool_use", "name": "Edit", "input": {"file_path": str(other / "README.md")}}

        assert self.stop(repo, tmp_path, work=work).returncode == 0

    def test_a_commit_naming_another_worktree_is_not_work_on_this_branch(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        other = self.add_worktree(repo)
        work = {"type": "tool_use", "name": "Bash", "input": {"command": f"git -C {other} commit -m x"}}

        assert self.stop(repo, tmp_path, work=work).returncode == 0

    def test_an_untracked_fifo_does_not_hang_the_gate(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        os.mkfifo(repo / "pipe.py")
        assert untracked_lines(repo, "pipe.py") == 0

        result = self.stop(repo, tmp_path)

        assert result.returncode == 2
        assert "Reviewers not run" in result.stderr

    def test_an_untracked_link_to_dev_zero_is_not_read(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        (repo / "zero.py").symlink_to("/dev/zero")
        assert untracked_lines(repo, "zero.py") == 0

        result = self.stop(repo, tmp_path)

        assert result.returncode == 2
        assert "Reviewers not run" in result.stderr

    def test_git_status_alone_is_not_a_change(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Bash", "input": {"command": "git status && echo commit"}}

        assert self.stop(repo, tmp_path, work=work).returncode == 0

    def test_dispatching_the_implementer_counts_as_changing_the_branch(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Agent", "input": {"subagent_type": "implementer"}}

        assert self.stop(repo, tmp_path, work=work).returncode == 2

    def test_a_large_change_needs_architecture_review(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/big.py", "X = 1\n" * 500)

        blocked = self.stop(repo, tmp_path, "code-review", "safety-review")

        assert blocked.returncode == 2
        assert "architecture-review" in blocked.stderr
        assert self.stop(repo, tmp_path, "code-review", "safety-review", "architecture-review").returncode == 0

    def test_an_engine_change_without_reviewers_blocks(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")

        result = self.stop(repo, tmp_path)

        assert result.returncode == 2
        assert "code-review" in result.stderr
        assert "safety-review" in result.stderr

    def test_an_engine_change_with_its_reviewers_stops(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")

        assert self.stop(repo, tmp_path, "code-review", "safety-review").returncode == 0

    def test_a_docs_change_needs_only_docs_review(self, repo, tmp_path):
        self.commit(repo, "docs/guide.md", "words\n")

        blocked = self.stop(repo, tmp_path)

        assert blocked.returncode == 2
        assert "docs-review" in blocked.stderr
        assert "code-review" not in blocked.stderr
        assert self.stop(repo, tmp_path, "docs-review").returncode == 0

    def test_a_run_with_no_changes_stops(self, repo, tmp_path):
        assert self.stop(repo, tmp_path).returncode == 0

    def test_a_diff_that_cannot_be_read_blocks_instead_of_requiring_nothing(self, repo, tmp_path):
        env = {**REVIEW_ENV, "SHORTLIST_STOP_GATE_BASE": "origin/nope"}

        result = self.stop(repo, tmp_path, env=env)

        assert result.returncode == 2
        assert "origin/nope" in result.stderr and "git fetch origin" in result.stderr

    def test_an_unreadable_diff_gives_up_after_the_usual_three_blocks(self, repo, tmp_path):
        env = {**REVIEW_ENV, "SHORTLIST_STOP_GATE_BASE": "origin/nope"}

        codes = [self.stop(repo, tmp_path, env=env).returncode for _ in range(4)]

        assert codes == [2, 2, 2, 0]

    def test_an_unreadable_diff_does_not_block_a_chat_only_session(self, repo, tmp_path):
        env = {**REVIEW_ENV, "SHORTLIST_STOP_GATE_BASE": "origin/nope"}

        assert self.stop(repo, tmp_path, work={}, env=env).returncode == 0

    def test_without_the_switch_nothing_is_required(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")

        assert self.stop(repo, tmp_path, env=GATE_ENV).returncode == 0


class TestNoMergeGuard:
    """Agents don't merge, label past the review gate, or push a protected branch (a guard, not a security boundary)."""

    @pytest.fixture
    def cwd(self, project: Path) -> Path:
        def git(*args: str) -> None:
            subprocess.run(["git", *args], cwd=project, check=True, capture_output=True)

        git("init", "-q", "-b", "dev")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        git("commit", "-q", "--allow-empty", "-m", "base")
        return project

    def run(self, cwd: Path, tmp_path: Path, command: str, branch: str):
        subprocess.run(["git", "switch", "-qC", branch], cwd=cwd, check=True, capture_output=True)
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd)}
        return run_hook("no_merge_guard", payload, cwd, tmp_path)

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr merge 5",
            "gh pr merge",
            "cd x && gh pr merge --squash 5",
            'echo "gh pr merge"',
            "gh api repos/o/r/pulls/5/merge -X PUT",
            "gh api -X POST repos/o/r/merges",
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
            "git push origin --delete feature/y",
            "git push origin :feature/y",
            "git push origin :refs/heads/dev",
            "git push --delete agent/x",
            "git push -d origin",
            "git push origin --delete agent/x feature/y",
            "git push origin --delete HEAD",
            "git push origin --delete refs/heads/dev",
            "git push origin --delete agentx/y",
            "git push origin --delete agent-y",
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
            # Only a new agent/ branch is exempt from the move rule.
            "git checkout -b feature/x && git push",
            "git switch -c dev && git push -u origin HEAD",
            "git checkout dev && git push",
            "git checkout -b dev && git push",
            "git checkout -f dev && git push",
        ],
    )
    def test_denied(self, cwd, tmp_path, command):
        result = self.run(cwd, tmp_path, command, "agent/x")

        assert result.returncode == 2, command
        assert result.stderr.strip() and "\n" not in result.stderr.strip()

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

    def test_settings_deny_merge_review_and_api(self):
        deny = json.loads((REPO / ".claude" / "settings.json").read_text())["permissions"]["deny"]

        for rule in ("Bash(gh pr merge)", "Bash(gh pr merge *)", "Bash(gh pr review *)", "Bash(gh api *)"):
            assert rule in deny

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
    """A pytest run is refused only while another pytest process works in the same repo."""

    PAYLOAD = json.dumps({"tool_name": "Bash", "tool_input": {"command": "pytest tests/unit/test_x.py"}})

    def _hook(self, project: Path) -> str:
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(project)}
        done = subprocess.run(
            ["bash", str(HOOKS / "pytest-serialize.sh")],
            input=self.PAYLOAD,
            capture_output=True,
            text=True,
            env=env,
            cwd=project,
            timeout=30,
        )
        return done.stdout

    def _start(self, project: Path, argv: list[str]) -> subprocess.Popen[bytes]:
        return subprocess.Popen(argv, cwd=project)

    def test_a_python_pytest_in_the_repo_blocks(self, project: Path) -> None:
        proc = self._start(project, [sys.executable, "-c", "import time; time.sleep(30)", "pytest"])
        try:
            assert '"deny"' in self._hook(project)
        finally:
            proc.kill()
            proc.wait()

    def test_a_non_python_process_naming_pytest_does_not_block(self, project: Path) -> None:
        # The Claude CLI on GitHub carries `--allowedTools "Bash(pytest *)"` in its argv; it is not a test run.
        # `; :` stops bash from exec'ing into sleep, which would drop that argv.
        proc = self._start(project, ["bash", "-c", "sleep 30; :", "claude", "--allowedTools", "Bash(pytest *)"])
        try:
            assert self._hook(project) == ""
        finally:
            proc.kill()
            proc.wait()

    def test_a_pytest_in_another_repo_does_not_block(self, project: Path, tmp_path: Path) -> None:
        other = tmp_path / "other"
        other.mkdir()
        proc = self._start(other, [sys.executable, "-c", "import time; time.sleep(30)", "pytest"])
        try:
            assert self._hook(project) == ""
        finally:
            proc.kill()
            proc.wait()


def test_every_hook_script_compiles():
    for script in HOOKS.glob("*.py"):
        compile(script.read_text(), str(script), "exec")
