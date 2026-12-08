"""The Claude Code hooks in .claude/hooks/, driven as subprocesses with hand-built hook JSON."""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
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
needs_ruff = pytest.mark.skipif(RUFF is None, reason="ruff is not installed")


def run_hook(name: str, payload: dict, project: Path, tmp: Path, **env_extra: str) -> subprocess.CompletedProcess[str]:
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

    def test_settings_turn_the_reviewer_check_on_for_every_session(self):
        settings = json.loads((REPO / ".claude" / "settings.json").read_text())

        assert settings["env"]["SHORTLIST_REQUIRE_REVIEWERS"] == "1"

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

    def test_an_engine_change_without_reviewers_blocks(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")

        result = self.stop(repo, tmp_path)

        assert result.returncode == 2
        assert "code-review" in result.stderr
        assert "safety-review" in result.stderr
        assert "GitHub" not in result.stderr

    def test_a_chat_only_session_on_a_branch_with_a_diff_is_not_blocked(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")

        assert self.stop(repo, tmp_path, work={}).returncode == 0

    def test_a_session_that_ran_git_commit_is_blocked(self, repo, tmp_path):
        self.commit(repo, "shortlist/config/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Bash", "input": {"command": "cd x && git commit -m 'a b'"}}

        result = self.stop(repo, tmp_path, work=work)

        assert result.returncode == 2
        assert "code-review" in result.stderr
        assert "This branch's changes need them" in result.stderr

    @pytest.mark.parametrize("command", ["git -C sub commit -m x", "git -c k=v commit -m x"])
    def test_git_commit_with_options_before_the_verb_is_blocked(self, repo, tmp_path, command):
        self.commit(repo, "shortlist/config/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Bash", "input": {"command": command}}

        assert self.stop(repo, tmp_path, work=work).returncode == 2

    def test_git_status_alone_is_not_a_change(self, repo, tmp_path):
        self.commit(repo, "shortlist/config/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Bash", "input": {"command": "git status && echo commit"}}

        assert self.stop(repo, tmp_path, work=work).returncode == 0

    def test_dispatching_the_implementer_counts_as_changing_the_branch(self, repo, tmp_path):
        self.commit(repo, "shortlist/config/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Agent", "input": {"subagent_type": "implementer"}}

        assert self.stop(repo, tmp_path, work=work).returncode == 2

    def test_a_session_that_edited_a_file_is_blocked(self, repo, tmp_path):
        self.commit(repo, "shortlist/config/x.py", "X = 1\n")
        work = {"type": "tool_use", "name": "Edit", "input": {"file_path": str(repo / "README.md")}}

        assert self.stop(repo, tmp_path, work=work).returncode == 2

    def test_a_branch_with_no_diff_is_not_blocked(self, repo, tmp_path):
        assert self.stop(repo, tmp_path).returncode == 0

    def test_an_engine_change_with_its_reviewers_stops(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")

        assert self.stop(repo, tmp_path, "code-review", "safety-review").returncode == 0

    def test_a_change_across_two_areas_requires_architecture_review(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")
        self.commit(repo, "shortlist/server/y.py", "Y = 1\n")

        blocked = self.stop(repo, tmp_path, "code-review", "safety-review")

        assert blocked.returncode == 2
        assert "architecture-review" in blocked.stderr
        assert self.stop(repo, tmp_path, "code-review", "safety-review", "architecture-review").returncode == 0

    def test_a_docs_change_needs_only_docs_review(self, repo, tmp_path):
        self.commit(repo, "docs/guide.md", "words\n")

        blocked = self.stop(repo, tmp_path)

        assert blocked.returncode == 2
        assert "docs-review" in blocked.stderr
        assert "code-review" not in blocked.stderr
        assert self.stop(repo, tmp_path, "docs-review").returncode == 0

    def test_a_run_with_no_changes_stops(self, repo, tmp_path):
        assert self.stop(repo, tmp_path).returncode == 0

    def test_without_the_switch_nothing_is_required(self, repo, tmp_path):
        self.commit(repo, "shortlist/engine/x.py", "X = 1\n")

        assert self.stop(repo, tmp_path, env=GATE_ENV).returncode == 0


def load_stop_gate():
    sys.path.insert(0, str(HOOKS))
    try:
        import stop_gate
    finally:
        sys.path.remove(str(HOOKS))
    return stop_gate


class TestReviewersFor:
    """The pure path rules: which reviewers a list of (path, added, deleted) changes needs."""

    @pytest.fixture
    def reviewers_for(self):
        return load_stop_gate().reviewers_for

    def test_one_area_and_a_small_diff_needs_no_architecture_review(self, reviewers_for):
        assert reviewers_for([("shortlist/engine/a.py", 10, 2), ("shortlist/engine/b.py", 5, 0)]) == [
            "code-review",
            "safety-review",
        ]

    def test_two_areas_need_architecture_review(self, reviewers_for):
        changes = [("shortlist/engine/a.py", 1, 0), ("shortlist/server/b.py", 1, 0)]

        assert reviewers_for(changes) == ["code-review", "safety-review", "architecture-review"]

    def test_more_than_400_lines_outside_tests_need_architecture_review(self, reviewers_for):
        assert "architecture-review" not in reviewers_for([("shortlist/engine/a.py", 200, 200)])
        assert "architecture-review" in reviewers_for([("shortlist/engine/a.py", 200, 201)])

    def test_lines_under_tests_do_not_count(self, reviewers_for):
        assert reviewers_for([("tests/unit/test_a.py", 1000, 0)]) == ["code-review"]

    def test_a_top_level_module_is_its_own_area(self, reviewers_for):
        changes = [("shortlist/engine/a.py", 1, 0), ("shortlist/utils.py", 1, 0)]

        assert "architecture-review" in reviewers_for(changes)

    def test_the_web_app_is_one_area(self, reviewers_for):
        assert "architecture-review" not in reviewers_for([("web/src/a.tsx", 1, 0), ("web/src/b/c.ts", 1, 0)])
        assert "architecture-review" in reviewers_for([("web/src/a.tsx", 1, 0), ("shortlist/engine/b.py", 1, 0)])

    def test_docs_and_lockfiles_do_not_count_toward_the_size(self, reviewers_for):
        changes = [("CHANGELOG.md", 900, 0), ("web/package-lock.json", 900, 0), ("shortlist/engine/a.py", 1, 0)]

        assert "architecture-review" not in reviewers_for(changes)

    def test_init_and_main_are_not_areas(self, reviewers_for):
        changes = [("shortlist/engine/a.py", 1, 0), ("shortlist/__init__.py", 1, 0), ("shortlist/__main__.py", 1, 0)]

        assert "architecture-review" not in reviewers_for(changes)

    def test_a_numstat_row_with_no_path_is_skipped(self):
        parse = load_stop_gate().parse_numstat

        assert parse("1\t2\ta.py\0003\t4\t\0-\t-\tb.png\000") == [("a.py", 1, 2), ("b.png", 0, 0)]

    def test_a_non_ascii_or_newline_path_is_read_whole(self):
        parse = load_stop_gate().parse_numstat

        assert parse("1\t0\t.github/workflows/\u00fc.yml\0002\t0\ta\nb.py\000") == [
            (".github/workflows/\u00fc.yml", 1, 0),
            ("a\nb.py", 2, 0),
        ]

    def git_repo(self, tmp_path):
        root = tmp_path / "gitrepo"
        root.mkdir()
        env = {
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@e.x",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@e.x",
        }

        def git(*args):
            subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, env={**os.environ, **env})

        git("init", "-q", "-b", "dev")
        (root / "README.md").write_text("x\n")
        git("add", ".")
        git("commit", "-qm", "base")
        return root, git

    def test_a_quoted_name_still_selects_reviewers(self, tmp_path):
        root, git = self.git_repo(tmp_path)
        (root / "shortlist" / "engine").mkdir(parents=True)
        (root / "shortlist" / "engine" / "x_\u00fc.py").write_text("X = 1\n")
        (root / "docs").mkdir()
        (root / "docs" / "\u00fc.md").write_text("words\n")
        git("add", ".")
        git("commit", "-qm", "change")

        needed = load_stop_gate().required_reviewers(root, "HEAD~1")

        assert needed == ["code-review", "safety-review", "docs-review"]

    def test_a_new_untracked_python_file_requires_code_review(self, tmp_path):
        root, _ = self.git_repo(tmp_path)
        (root / "shortlist").mkdir()
        (root / "shortlist" / "new_\u00fc.py").write_text("X = 1\n")

        assert load_stop_gate().required_reviewers(root, "HEAD") == ["code-review"]

    def test_an_untracked_binary_or_ignored_file_adds_nothing(self, tmp_path):
        root, _ = self.git_repo(tmp_path)
        (root / "blob.bin").write_bytes(b"\0\1\2")
        (root / ".gitignore").write_text("skip.py\n")
        (root / "skip.py").write_text("X = 1\n")

        assert load_stop_gate().required_reviewers(root, "HEAD") == []

    def test_untracked_lines_count_toward_the_architecture_size(self, tmp_path):
        root, _ = self.git_repo(tmp_path)
        (root / "shortlist").mkdir()
        (root / "shortlist" / "big.py").write_text("x = 1\n" * 500)

        assert "architecture-review" in load_stop_gate().required_reviewers(root, "HEAD")

    def test_the_order_is_code_safety_docs_architecture(self, reviewers_for):
        changes = [("docs/g.md", 1, 0), ("shortlist/engine/a.py", 1, 0), ("shortlist/server/b.py", 1, 0)]

        assert reviewers_for(changes) == ["code-review", "safety-review", "docs-review", "architecture-review"]


def init_repo(path: Path, branch: str) -> None:
    """A repo on `branch` with one commit (rev-parse needs a commit to name the branch)."""
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=path, check=True)
    subprocess.run(
        ["git", "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-q", "--allow-empty", "-m", "base"],
        cwd=path,
        check=True,
    )


class TestNoMergeGuard:
    """The guard refuses PR merges and protected-branch pushes by searching the whole command string."""

    def guard(self, command: str, project: Path, tmp_path: Path, cwd: Path | None = None):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}}
        if cwd is not None:
            payload["cwd"] = str(cwd)
        return run_hook("no_merge_guard", payload, project, tmp_path)

    @pytest.mark.parametrize(
        "command",
        [
            "gh pr merge 5 --squash",
            "GH_PAGER= gh  pr   merge 5",
            "gh api -X PUT repos/o/r/pulls/5/merge",
            "gh api repos/o/r/merges -f base=dev",
            "gh pr edit 5 --add-label ai-review-override",
            "git push origin dev",
            "git push origin HEAD:dev",
            "git -C . push origin HEAD:dev",
            "git -c push.default=current push origin main",
            "/usr/bin/git push origin main",
            "sh -c 'git push origin main'",
            'bash -lc "cd x && git push -f origin feature"',
            "git push --force-with-lease origin feature",
            "git push --force-with-lease=feature origin feature",
            "git push origin +feature",
            "git push origin :master",
            "echo hi && git push origin refs/heads/dev",
            "git push origin x:refs/heads/main",
            "git push --delete origin master",
            "git push --mirror origin",
            "git --no-pager push origin dev",
            "echo $(git push origin master)",
            "git push -uf origin feature",
            "gh -R o/r pr merge 5",
            "gh pr -R o/r merge 5",
            "gh --repo o/r pr merge 5 --auto",
            "gh api -X PUT \\\n  repos/o/r/pulls/5/merge",
            "gh api -X PUT repos/o/r/pulls/5/merge/",
            "gh api graphql -f query='mutation { mergePullRequest(input: {}) { clientMutationId } }'",
            "gh api graphql -f query='mutation { enablePullRequestAutoMerge(input: {}) { clientMutationId } }'",
            'git push origin "main"',
            'git push origin HEAD:"main"',
            "git push origin 'dev'",
            'bash -c "git push origin main" && echo "done"',
            'git -C "some dir" push origin dev',
            "git -c 'push.default=current' push origin dev",
            "git --git-dir /x/.git --work-tree /x push origin master",
            "git --namespace n push origin dev",
            "gh issue edit 5 --add-label ai-review-override",
            "gh api repos/o/r/issues/5/labels -f 'labels[]=ai-review-override'",
            "cd x && git push origin HEAD",
            "cd x && git push",
            "cd x; git push origin @",
            "pushd /tmp/x && git push -u origin HEAD",
            "git push --repo=origin main",
            "git push --repo origin main",
            "git push --receive-pack=x --repo=origin dev",
            "sh -c 'gh pr merge 5'",
            'bash -lc "gh -R o/r pr merge 5"',
            "GH_TOKEN=x gh pr merge",
            "gh pr merge",
            "gh pr create --title 'x; y' && gh pr merge 5",
        ],
    )
    def test_a_merge_or_protected_push_is_denied(self, command, project, tmp_path):
        result = self.guard(command, project, tmp_path)

        assert result.returncode == 2
        assert result.stderr.count("\n") == 1
        assert "owner's" in result.stderr
        assert "open a PR" in result.stderr

    def test_a_command_that_only_mentions_a_push_is_denied_because_the_guard_is_over_broad_on_strings(
        self, project, tmp_path
    ):
        assert self.guard('echo "git push origin main" > notes.txt', project, tmp_path).returncode == 2

    @pytest.mark.parametrize(
        "command",
        [
            "git push -u origin stevezau/x",
            "git push origin 5.2.3",
            "git push origin HEAD:agent/issue-1",
            "git push origin feature/dev-tools",
            "git push origin v1.2.3",
            "git push --tags",
            "git push --tags origin",
            'git push origin "feature"',
            "grep ai-review-override .github/workflows/ai-review.yml",
            "gh pr view 5 --json mergeable",
            "gh pr view 5",
            "gh pr create --draft",
            'gh pr create --title "merge fix"',
            'gh issue comment 5 -b "pr merge"',
            "gh pr view 5 --json mergeable",
            "cd x && git push origin feature",
            "cd x && git push --tags",
            "git push --repo=origin feature",
            "git push --receive-pack=x origin feature",
            "git status",
            "ls",
        ],
    )
    def test_ordinary_commands_pass(self, command, project, tmp_path):
        result = self.guard(command, project, tmp_path)

        assert result.returncode == 0
        assert result.stderr == ""

    @pytest.mark.parametrize(
        ("branch", "command", "code"),
        [
            ("dev", "git push", 2),
            ("dev", "git push origin", 2),
            ("master", "git push -u origin", 2),
            ("feature", "git push", 0),
            ("feature", "git push origin", 0),
        ],
    )
    def test_a_push_with_no_refspec_depends_on_the_current_branch(self, branch, command, code, project, tmp_path):
        init_repo(project, branch)

        assert self.guard(command, project, tmp_path, cwd=project).returncode == code

    @pytest.mark.parametrize(
        ("branch", "command", "code"),
        [
            ("dev", "git push origin HEAD", 2),
            ("dev", "git push origin @", 2),
            ("feature", "git push origin HEAD", 0),
            ("feature", "git push origin @", 0),
            ("dev", "git push origin HEAD:feature", 0),
            ("dev", "git push --tags", 0),
        ],
    )
    def test_head_means_the_current_branch(self, branch, command, code, project, tmp_path):
        init_repo(project, branch)

        assert self.guard(command, project, tmp_path, cwd=project).returncode == code

    def test_the_dash_c_directory_decides_the_branch(self, project, tmp_path):
        other = project / "other"
        other.mkdir()
        init_repo(other, "dev")
        init_repo(project, "feature")

        assert self.guard(f"git -C {other} push", project, tmp_path, cwd=project).returncode == 2

    def test_a_push_outside_a_repository_is_allowed(self, project, tmp_path):
        assert self.guard("git push", project, tmp_path, cwd=tmp_path).returncode == 0

    @pytest.mark.parametrize("payload", [{}, {"tool_input": {}}, {"tool_input": {"command": 5}}, {"tool_input": 3}])
    def test_an_odd_payload_fails_open(self, payload, project, tmp_path):
        assert run_hook("no_merge_guard", payload, project, tmp_path).returncode == 0

    def test_the_override_label_in_the_guard_is_the_one_ci_checks(self):
        spec = importlib.util.spec_from_file_location("ai_review_for_test", REPO / "scripts" / "ai_review.py")
        ai_review = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ai_review)
        sys.path.insert(0, str(REPO / ".claude" / "hooks"))
        try:
            guard = importlib.import_module("no_merge_guard")
        finally:
            sys.path.remove(str(REPO / ".claude" / "hooks"))

        assert guard.OVERRIDE_LABEL == ai_review.OVERRIDE_LABEL

    def test_settings_register_the_guard_and_deny_the_merge_commands(self):
        settings = json.loads((REPO / ".claude" / "settings.json").read_text())
        commands = [h["command"] for group in settings["hooks"]["PreToolUse"] for h in group["hooks"]]

        assert any("no_merge_guard.py" in command for command in commands)
        assert {"Bash(gh pr merge *)", "Bash(gh pr review *)", "Bash(gh api *)"} <= set(settings["permissions"]["deny"])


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
