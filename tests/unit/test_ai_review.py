"""scripts/ai_review.py: reviewer selection, prompt files and the fail-closed aggregate, run as subprocesses."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "ai_review.py"
OWNER = "owner"


def run_script(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], cwd=cwd, capture_output=True, text=True, timeout=60)


def outputs(done: subprocess.CompletedProcess[str]) -> dict[str, str]:
    assert done.returncode == 0, done.stderr
    return dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q", "-b", "dev")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (root / "README.md").write_text("base\n")
    git("add", ".")
    git("commit", "-qm", "base")
    return root


def commit(root: Path, files: dict[str, str]) -> tuple[str, str]:
    """Commit `files` on a new branch; returns (base sha, head sha)."""
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "change"], cwd=root, check=True, capture_output=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()
    return base, head


def select(
    root: Path,
    shas: tuple[str, str],
    *,
    base_ref: str = "dev",
    action: str = "synchronize",
    label: str | None = None,
    sender: str = OWNER,
    head_repo: str = "o/r",
) -> dict[str, str]:
    event = {
        "action": action,
        "sender": {"login": sender},
        "pull_request": {"head": {"repo": {"full_name": head_repo}}},
    }
    if label:
        event["label"] = {"name": label}
    event_path = root.parent / "event.json"
    event_path.write_text(json.dumps(event))
    done = run_script(
        root,
        "select",
        "--base", shas[0],
        "--head", shas[1],
        "--base-ref", base_ref,
        "--event", str(event_path),
        "--owner", OWNER,
        "--repo", "o/r",
    )  # fmt: skip
    return outputs(done)


class TestSelect:
    def test_a_release_pull_request_gets_only_the_architecture_review(self, repo):
        shas = commit(repo, {"shortlist/engine/x.py": "X = 1\n", "docs/a.md": "words\n"})

        assert json.loads(select(repo, shas, base_ref="master")["reviewers"]) == ["architecture-review"]
        assert json.loads(select(repo, shas, base_ref="main")["reviewers"]) == ["architecture-review"]

    def test_a_normal_pull_request_uses_the_stop_gate_rules(self, repo):
        shas = commit(repo, {"shortlist/engine/x.py": "X = 1\n", "shortlist/server/y.py": "Y = 1\n"})

        result = select(repo, shas)

        assert json.loads(result["reviewers"]) == ["code-review", "safety-review", "architecture-review"]
        assert result["mode"] == "review"

    def test_a_pull_request_with_nothing_to_review_has_no_reviewers(self, repo):
        shas = commit(repo, {"notes.txt": "x\n"})

        result = select(repo, shas)

        assert json.loads(result["reviewers"]) == []
        assert result["mode"] == "review"

    def test_the_owner_adding_the_override_label_overrides(self, repo):
        shas = commit(repo, {"shortlist/engine/x.py": "X = 1\n"})

        assert select(repo, shas, action="labeled", label="ai-review-override")["mode"] == "override"

    @pytest.mark.parametrize(
        ("action", "label", "sender"),
        [
            ("labeled", "ai-review-override", "stranger"),
            ("labeled", "bug", OWNER),
            ("synchronize", "ai-review-override", OWNER),
        ],
    )
    def test_anything_else_is_a_normal_review(self, repo, action, label, sender):
        shas = commit(repo, {"shortlist/engine/x.py": "X = 1\n"})

        assert select(repo, shas, action=action, label=label, sender=sender)["mode"] == "review"

    def test_a_fork_with_reviewers_is_blocked(self, repo):
        shas = commit(repo, {"shortlist/engine/x.py": "X = 1\n"})

        assert select(repo, shas, head_repo="fork/r")["mode"] == "blocked-fork"

    def test_a_fork_with_no_reviewers_is_reviewed(self, repo):
        shas = commit(repo, {"notes.txt": "x\n"})

        assert select(repo, shas, head_repo="fork/r")["mode"] == "review"

    def test_the_gate_files_are_listed(self, repo):
        shas = commit(
            repo,
            {
                ".github/workflows/ai-review.yml": "x\n",
                ".claude/agents/new.md": "x\n",
                ".claude/hooks/stop_gate.py": "X = 1\n",
                "notes.txt": "x\n",
            },
        )

        assert sorted(json.loads(select(repo, shas)["gate_files"])) == [
            ".claude/agents/new.md",
            ".claude/hooks/stop_gate.py",
            ".github/workflows/ai-review.yml",
        ]

    def test_an_ordinary_change_has_no_gate_files(self, repo):
        shas = commit(repo, {"shortlist/engine/x.py": "X = 1\n"})

        assert json.loads(select(repo, shas)["gate_files"]) == []


class TestPrompt:
    def test_it_writes_the_files_and_strips_the_frontmatter(self, repo):
        (repo / ".claude" / "agents").mkdir(parents=True)
        (repo / ".claude" / "agents" / "code-review.md").write_text(
            "---\nname: code-review\nmodel: haiku\ntools:\n  - Read\n---\n\n# Code review\n\nLook hard.\n"
        )
        base, head = commit(repo, {"shortlist/engine/x.py": "X = 1\n"})

        done = run_script(
            repo,
            "prompt", "--agent", "code-review", "--base", base, "--head", head, "--pr", "12",
            "--base-ref", "dev", "--out", ".ai-review",
        )  # fmt: skip

        assert outputs(done)["model"] == "haiku"
        prompt = (repo / ".ai-review" / "prompt.txt").read_text()
        assert "pull request #12" in prompt
        assert f"dev@{base}" in prompt
        assert ".ai-review/diff.patch" in prompt
        assert "no Bash" in prompt
        assert prompt.rstrip().endswith("# Code review\n\nLook hard.")
        assert "name: code-review" not in prompt
        assert "shortlist/engine/x.py" in (repo / ".ai-review" / "diff.patch").read_text()
        assert "shortlist/engine/x.py" in (repo / ".ai-review" / "files.txt").read_text().split()
        schema = json.loads((repo / ".ai-review" / "schema.json").read_text())
        assert schema["required"] == ["findings"]

    def test_an_agent_name_with_a_path_is_refused(self, repo):
        done = run_script(repo, "prompt", "--agent", "../x", "--base", "a", "--head", "b", "--pr", "1", "--out", "o")

        assert done.returncode != 0


def finding(severity: str = "low", **extra) -> dict:
    return {"severity": severity, "file": "shortlist/a.py", "line": 3, "summary": "something", **extra}


def result(findings: list[dict] | None = None, **extra) -> dict:
    data = {
        "is_error": False,
        "num_turns": 7,
        "total_cost_usd": 0.1234,
        "usage": {"input_tokens": 111, "output_tokens": 222, "cache_read_input_tokens": 333},
        "structured_output": {"findings": findings or []},
    }
    data.update(extra)
    return data


class TestAggregate:
    def aggregate(
        self,
        tmp_path: Path,
        results: dict[str, object],
        *,
        reviewers: list[str] | None = None,
        mode: str = "review",
        gate_files: list[str] | None = None,
        select_result: str = "success",
    ):
        results_dir = tmp_path / "results"
        for reviewer, data in results.items():
            folder = results_dir / f"ai-review-{reviewer}"
            folder.mkdir(parents=True)
            (folder / "result.json").write_text(data if isinstance(data, str) else json.dumps(data))
        results_dir.mkdir(exist_ok=True)
        done = run_script(
            tmp_path,
            "aggregate",
            "--dir", str(results_dir),
            "--reviewers", json.dumps(list(results) if reviewers is None else reviewers),
            "--mode", mode,
            "--gate-files", json.dumps(gate_files or []),
            "--select-result", select_result,
            "--summary", str(tmp_path / "summary.md"),
            "--comment", str(tmp_path / "comment.md"),
        )  # fmt: skip
        return done

    def test_no_reviewers_passes(self, tmp_path):
        assert self.aggregate(tmp_path, {}).returncode == 0

    def test_medium_and_low_findings_pass(self, tmp_path):
        done = self.aggregate(tmp_path, {"code-review": result([finding("med"), finding("low")])})

        assert done.returncode == 0

    def test_a_high_finding_fails(self, tmp_path):
        assert self.aggregate(tmp_path, {"code-review": result([finding("high")])}).returncode == 1

    def test_a_missing_result_fails_closed_and_names_the_reviewer(self, tmp_path):
        done = self.aggregate(tmp_path, {"code-review": result()}, reviewers=["code-review", "safety-review"])

        assert done.returncode == 1
        assert "`safety-review`: no valid result: fail closed" in (tmp_path / "comment.md").read_text()

    @pytest.mark.parametrize(
        "data",
        [
            result(is_error=True),
            "",
            "not json",
            "[]",
            {k: v for k, v in result().items() if k != "structured_output"},
            result(structured_output=None),
            result(structured_output={"findings": "x"}),
            result(structured_output={"findings": [finding("critical")]}),
            result(structured_output={"findings": [finding(extra=1)]}),
            result(structured_output={"findings": [{"severity": "low", "file": "a", "line": 1}]}),
            result(structured_output={"findings": [finding(line="3")]}),
            result(structured_output={"findings": [], "extra": 1}),
        ],
    )
    def test_an_unusable_result_fails_closed(self, tmp_path, data):
        assert self.aggregate(tmp_path, {"code-review": data}).returncode == 1

    def test_a_null_line_is_valid(self, tmp_path):
        done = self.aggregate(tmp_path, {"code-review": result([finding(line=None)])})

        assert done.returncode == 0

    def test_a_failed_select_job_fails(self, tmp_path):
        assert self.aggregate(tmp_path, {}, select_result="failure").returncode == 1

    def test_a_fork_with_reviewers_fails_with_the_explanation(self, tmp_path):
        done = self.aggregate(tmp_path, {}, reviewers=["code-review"], mode="blocked-fork")

        assert done.returncode == 1
        assert "ai-review-override" in (tmp_path / "comment.md").read_text()

    def test_an_override_passes_with_a_notice(self, tmp_path):
        done = self.aggregate(tmp_path, {}, reviewers=["code-review"], mode="override", gate_files=["scripts/x.py"])

        assert done.returncode == 0
        assert "::notice::ai-review overridden by the owner" in done.stdout
        assert "overridden by the owner" in (tmp_path / "summary.md").read_text()
        assert "overridden by the owner" in (tmp_path / "comment.md").read_text()

    def test_a_change_to_the_gate_fails_even_with_clean_findings(self, tmp_path):
        done = self.aggregate(tmp_path, {"code-review": result()}, gate_files=[".claude/settings.json"])

        assert done.returncode == 1
        assert "changes the review gate itself" in (tmp_path / "comment.md").read_text()

    def test_the_summary_has_cost_tokens_and_findings(self, tmp_path):
        self.aggregate(tmp_path, {"code-review": result([finding("med", summary="Written twice @someone <b>")])})

        summary = (tmp_path / "summary.md").read_text()
        assert "$0.12" in summary
        assert "111 / 222 / 333" in summary
        assert "| 7 |" in summary
        assert "shortlist/a.py:3" in summary
        assert "@someone" not in summary
        assert "<b>" not in summary

    def test_the_comment_starts_with_the_marker_and_stays_short(self, tmp_path):
        many = [finding("low", summary="x" * 500) for _ in range(300)]

        self.aggregate(tmp_path, {"code-review": result(many)})

        comment = (tmp_path / "comment.md").read_text()
        assert comment.startswith("<!-- ai-review -->\n")
        assert len(comment) < 60_000
