"""Which reviewers a diff needs, shared by the stop gate and CI's ai-review (.claude/hooks/review_paths.py)."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / ".claude" / "hooks" / "review_paths.py"
spec = importlib.util.spec_from_file_location("review_paths", SCRIPT)
review_paths = importlib.util.module_from_spec(spec)
sys.modules["review_paths"] = review_paths
spec.loader.exec_module(review_paths)


def _reviewers(**stats: int) -> list[str]:
    return review_paths.reviewers_for({path.replace("__", "/"): lines for path, lines in stats.items()})


class TestReviewersFor:
    def test_a_python_file_needs_code_review(self):
        assert review_paths.reviewers_for({"scripts/tool.py": 5}) == ["code-review"]

    def test_an_engine_file_needs_code_and_safety_review(self):
        assert review_paths.reviewers_for({"shortlist/engine/x.py": 5}) == ["code-review", "safety-review"]

    def test_a_server_file_needs_code_and_safety_review(self):
        assert review_paths.reviewers_for({"shortlist/server/x.py": 5}) == ["code-review", "safety-review"]

    def test_a_docs_page_needs_only_docs_review(self):
        assert review_paths.reviewers_for({"docs/guides/x.md": 5}) == ["docs-review"]

    @pytest.mark.parametrize(
        "path", ["docs/x.md", "CONTRIBUTING.md", "README.md", "CHANGELOG.md", "shortlist/NOTES.md"]
    )
    def test_prose_needs_only_docs_review(self, path):
        assert review_paths.reviewers_for({path: 1}) == ["docs-review"]

    @pytest.mark.parametrize(
        "path",
        [
            "AGENTS.md",
            "web/AGENTS.md",
            "web/CLAUDE.md",
        ],
    )
    def test_docs_site_code_and_agent_prompts_need_code_review(self, path):
        assert review_paths.reviewers_for({path: 1}) == ["code-review"]

    @pytest.mark.parametrize(
        "path",
        [
            "web/index.html",
            "web/tailwind.config.ts",
            ".claude/settings.json",
            ".claude/agents/safety-review.md",
            ".agents/skills/x/SKILL.md",
            "unraid-templates/shortlist.xml",
            ".pre-commit-config.yaml",
            ".dockerignore",
        ],
    )
    def test_every_other_path_defaults_to_code_review(self, path):
        assert review_paths.reviewers_for({path: 1}) == ["code-review"]

    @pytest.mark.parametrize(
        "path",
        [
            "CLAUDE.local.md",
            "AGENTS.override.md",
            "docs/sub/CLAUDE.md",
            "GEMINI.md",
            ".github/copilot-instructions.md",
        ],
    )
    def test_agent_instruction_files_are_not_prose(self, path):
        assert review_paths.reviewers_for({path: 1}) == ["code-review"]

    @pytest.mark.parametrize(
        "path",
        [
            "docs/_plugins/x.rb",
            "docs/Gemfile",
            "docs/Gemfile.lock",
            "docs/_includes/head.html",
            "docs/_layouts/default.html",
            "docs/assets/js/a.js",
            "docs/_config.yml",
        ],
    )
    def test_a_non_markdown_docs_file_needs_code_and_docs_review(self, path):
        assert review_paths.reviewers_for({path: 1}) == ["code-review", "docs-review"]

    def test_a_web_source_file_needs_code_and_docs_review(self):
        assert review_paths.reviewers_for({"web/src/pages/x.tsx": 5}) == ["code-review", "docs-review"]

    @pytest.mark.parametrize(
        "path",
        [
            "requirements.lock",
            ".github/workflows/ci.yml",
            ".github/issue-bot/package.json",
            "Dockerfile",
            "docker-compose.yml",
            "compose.yaml",
            "scripts/devrun.sh",
            "scripts/tool.txt",
            "entrypoint.sh",
            "pyproject.toml",
            "web/package.json",
            "web/pnpm-lock.yaml",
            "web/vite.config.ts",
        ],
    )
    def test_build_ci_and_script_files_need_code_review(self, path):
        assert review_paths.reviewers_for({path: 5}) == ["code-review"]

    def test_reviewers_come_in_a_fixed_order(self):
        stats = {"web/src/a.tsx": 5, "shortlist/engine/x.py": 5, "docs/a.md": 5}

        assert review_paths.reviewers_for(stats) == ["code-review", "safety-review", "docs-review"]

    def test_no_changes_need_no_reviewer(self):
        assert review_paths.reviewers_for({}) == []


class TestArchitectureReview:
    def test_five_hundred_counted_lines_need_architecture_review(self):
        assert "architecture-review" in review_paths.reviewers_for({"shortlist/engine/x.py": 500})

    def test_four_hundred_ninety_nine_do_not(self):
        assert "architecture-review" not in review_paths.reviewers_for({"shortlist/engine/x.py": 499})

    def test_lines_add_up_across_files(self):
        stats = {"shortlist/engine/a.py": 300, "shortlist/engine/b.py": 200}

        assert review_paths.reviewers_for(stats)[-1] == "architecture-review"

    @pytest.mark.parametrize(
        "path",
        [
            "tests/unit/test_x.py",
            "docs/big.md",
            "AGENTS.md",
            "requirements.lock",
            "web/pnpm-lock.yaml",
            "web/src/lib/api-schema.d.ts",
            "web/openapi.snapshot.json",
        ],
    )
    def test_tests_markdown_locks_and_generated_files_do_not_count(self, path):
        stats = {"shortlist/engine/a.py": 10, path: 5000}

        assert "architecture-review" not in review_paths.reviewers_for(stats)

    def test_three_modules_need_architecture_review(self):
        stats = {"shortlist/engine/a.py": 1, "shortlist/server/b.py": 1, "web/src/c.tsx": 1}

        assert review_paths.reviewers_for(stats)[-1] == "architecture-review"

    def test_scripts_and_github_are_modules_too(self):
        stats = {"shortlist/engine/a.py": 1, "scripts/b.py": 1, ".github/workflows/c.yml": 1}

        assert review_paths.reviewers_for(stats)[-1] == "architecture-review"

    def test_engine_and_server_alone_do_not(self):
        stats = {"shortlist/engine/a.py": 1, "shortlist/server/b.py": 1}

        assert "architecture-review" not in review_paths.reviewers_for(stats)

    def test_a_test_file_does_not_make_a_module(self):
        stats = {"shortlist/engine/a.py": 1, "shortlist/server/b.py": 1, "tests/unit/test_c.py": 1}

        assert "architecture-review" not in review_paths.reviewers_for(stats)


class TestDiffStats:
    @pytest.fixture
    def repo(self, tmp_path: Path) -> Path:
        def git(*args: str) -> None:
            subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

        git("init", "-q", "-b", "dev")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        (tmp_path / "a.py").write_text("one\n")
        git("add", ".")
        git("commit", "-qm", "base")
        git("switch", "-qc", "agent/x")
        return tmp_path

    def test_committed_changes_are_counted_per_file(self, repo):
        (repo / "b.py").write_text("1\n2\n3\n")
        subprocess.run(["git", "add", "b.py"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "b"], cwd=repo, check=True)

        assert review_paths.diff_stats(repo, "dev") == {"b.py": 3}

    def test_uncommitted_changes_are_included(self, repo):
        (repo / "a.py").write_text("one\ntwo\n")

        assert review_paths.diff_stats(repo, "dev") == {"a.py": 1}

    def test_a_binary_file_counts_as_zero_lines(self, repo):
        (repo / "logo.png").write_bytes(b"\x00\x01\x02\x03")
        subprocess.run(["git", "add", "logo.png"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "img"], cwd=repo, check=True)

        assert review_paths.diff_stats(repo, "dev") == {"logo.png": 0}

    def test_a_rename_counts_as_a_delete_and_an_add(self, repo):
        subprocess.run(["git", "mv", "a.py", "c.py"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "mv"], cwd=repo, check=True)

        assert review_paths.diff_stats(repo, "dev") == {"a.py": 1, "c.py": 1}

    def test_a_missing_base_gives_none(self, repo):
        assert review_paths.diff_stats(repo, "origin/nope") is None

    def test_an_untracked_file_is_counted(self, repo):
        (repo / "shortlist" / "engine").mkdir(parents=True)
        (repo / "shortlist" / "engine" / "new.py").write_text("a\nb\nc")

        stats = review_paths.diff_stats(repo, "dev")

        assert stats == {"shortlist/engine/new.py": 3}
        assert review_paths.reviewers_for(stats) == ["code-review", "safety-review"]

    def test_an_untracked_binary_file_counts_as_zero_lines(self, repo):
        (repo / "logo.png").write_bytes(b"\x00\x01\x02")

        assert review_paths.diff_stats(repo, "dev") == {"logo.png": 0}

    def test_an_untracked_fifo_is_not_read(self, repo):
        os.mkfifo(repo / "pipe.py")

        assert review_paths._untracked_lines(repo, "pipe.py") == 0

    def test_an_untracked_link_to_dev_zero_is_not_read(self, repo):
        (repo / "zero.py").symlink_to("/dev/zero")

        assert review_paths._untracked_lines(repo, "zero.py") == 0

    def test_an_ignored_untracked_file_is_not_counted(self, repo):
        (repo / ".gitignore").write_text("junk.py\n")
        (repo / "junk.py").write_text("x\n")

        assert "junk.py" not in review_paths.diff_stats(repo, "dev")

    def test_the_pull_requests_gitattributes_cannot_hide_a_file(self, repo):
        (repo / ".gitattributes").write_text("shortlist/** -diff\n")
        (repo / "shortlist" / "server").mkdir(parents=True)
        (repo / "shortlist" / "server" / "x.py").write_text("x = 1\n" * 600)
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-qm", "attrs"], cwd=repo, check=True)

        stats = review_paths.diff_stats(repo, "dev")

        assert stats["shortlist/server/x.py"] == 600
        assert "architecture-review" in review_paths.reviewers_for(stats)

    def test_merge_base_is_the_commit_the_branch_left(self, repo):
        expected = subprocess.run(
            ["git", "rev-parse", "dev"], cwd=repo, check=True, capture_output=True, text=True
        ).stdout.strip()

        assert review_paths.merge_base(repo, "dev") == expected
        assert review_paths.merge_base(repo, "origin/nope") is None


class TestNeedsOpusSafety:
    def test_a_privacy_module_needs_opus(self):
        assert review_paths.needs_opus_safety(["tests/unit/test_x.py", "shortlist/engine/privacy.py"])

    def test_a_path_under_a_listed_folder_needs_opus(self):
        assert review_paths.needs_opus_safety(["shortlist/server/db/migrations/versions/0001_x.py"])

    def test_an_unlisted_engine_file_does_not(self):
        assert not review_paths.needs_opus_safety(["shortlist/engine/scoring.py", "web/src/App.tsx"])

    def test_no_paths_do_not(self):
        assert not review_paths.needs_opus_safety([])


class TestCli:
    @pytest.fixture
    def repo(self, tmp_path: Path) -> Path:
        def git(*args: str) -> None:
            subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

        git("init", "-q", "-b", "dev")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        (tmp_path / "a.py").write_text("one\n")
        git("add", ".")
        git("commit", "-qm", "base")
        git("switch", "-qc", "agent/x")
        return tmp_path

    def test_it_lists_the_reviewers_the_branch_needs_one_per_line(self, repo, monkeypatch, capsys):
        (repo / "shortlist" / "engine").mkdir(parents=True)
        (repo / "shortlist" / "engine" / "x.py").write_text("X = 1\n")
        monkeypatch.chdir(repo)

        assert review_paths.main(["dev"]) == 0

        assert capsys.readouterr().out.splitlines() == ["code-review", "safety-review"]

    def test_safety_review_is_marked_opus_when_a_risky_path_changed(self, repo, monkeypatch, capsys):
        (repo / "shortlist" / "engine").mkdir(parents=True)
        (repo / "shortlist" / "engine" / "privacy.py").write_text("X = 1\n")
        monkeypatch.chdir(repo)

        review_paths.main(["dev"])

        assert capsys.readouterr().out.splitlines() == ["code-review", "safety-review (opus)"]

    def test_the_default_base_is_origin_dev(self, repo, monkeypatch, capsys):
        subprocess.run(["git", "update-ref", "refs/remotes/origin/dev", "dev"], cwd=repo, check=True)
        (repo / "b.py").write_text("X = 1\n")
        monkeypatch.chdir(repo)

        assert review_paths.main([]) == 0

        assert capsys.readouterr().out.splitlines() == ["code-review"]

    def test_a_prose_only_diff_prints_only_docs_review(self, repo, monkeypatch, capsys):
        (repo / "docs").mkdir()
        (repo / "docs" / "x.md").write_text("words\n")
        monkeypatch.chdir(repo)

        assert review_paths.main(["dev"]) == 0

        assert capsys.readouterr().out.splitlines() == ["docs-review"]

    def test_a_diff_that_needs_no_reviewer_prints_nothing(self, repo, monkeypatch, capsys):
        monkeypatch.chdir(repo)

        assert review_paths.main(["dev"]) == 0

        assert capsys.readouterr().out == ""

    def test_an_unknown_base_fails(self, repo, monkeypatch, capsys):
        monkeypatch.chdir(repo)

        assert review_paths.main(["origin/nope"]) == 1
        assert "origin/nope" in capsys.readouterr().err
