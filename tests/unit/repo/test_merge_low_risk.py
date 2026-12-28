"""scripts/merge_low_risk.py: what an agent may merge itself, and everything that must wait for the owner."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[3]
sys.path.insert(0, str(ROOT / "scripts"))
import ai_review  # noqa: E402
import merge_low_risk  # noqa: E402

COMMIT = "a1" * 20


def _result(*findings: dict, not_reviewed: tuple[str, ...] = ()) -> dict:
    return {
        "subtype": "success",
        "structured_output": {"findings": list(findings), "not_reviewed": list(not_reviewed)},
    }


def _finding(severity: str) -> dict:
    return {"severity": severity, "file": "web/src/a.tsx", "line": 1, "summary": "a problem"}


def _comment(results: dict | None = None, commit: str = COMMIT, author: str = "github-actions") -> dict:
    """The comment ai-review itself writes for these results, so a change to its wording fails here."""
    results = results or {"code-review": _result(), "docs-review": _result()}
    verdict = ai_review.aggregate(list(results), results)
    body = ai_review.render_comment(list(results), results, verdict, commit=commit)
    return {"author": {"login": author}, "body": body}


def _pull(**changes) -> dict:
    return {
        "state": "OPEN",
        "isDraft": False,
        "isCrossRepository": False,
        "baseRefName": "dev",
        "headRefOid": COMMIT,
        "author": {"login": "stevezau"},
        "mergeStateStatus": "CLEAN",
        "labels": [],
        "comments": [_comment()],
        **changes,
    }


class TestRisks:
    @pytest.mark.parametrize(
        "path",
        [
            "web/src/components/runs/run-stat-tiles.tsx",
            "web/src/test/pages/login.test.tsx",
            "docs/guides/requests.md",
            "docs/images/rows.png",
            "docs/llms-full.txt",
            "tests/unit/engine/test_pipeline.py",
            "CHANGELOG.md",
        ],
    )
    def test_low_risk_paths_go_in(self, path):
        assert merge_low_risk.risks({path: 10}) == []

    @pytest.mark.parametrize(
        "path",
        [
            "shortlist/engine/plex/privacy.py",
            "shortlist/server/services/report_service.py",
            "shortlist/server/db/alembic/versions/0150_x.py",
            "shortlist/README.md",
            "web/src/pages/login.tsx",
            "web/src/pages/setup/step-users.tsx",
            "web/src/pages/uninstall.tsx",
            "web/src/lib/privacy/privacy-words.ts",
            "web/src/components/settings/single-sign-on-card.tsx",
            "web/src/components/settings/email-account.tsx",
            "web/package.json",
            "web/pnpm-lock.yaml",
            "web/vite.config.ts",
            "docs/_config.yml",
            "docs/Gemfile.lock",
            "docs/_layouts/default.html",
            "pyproject.toml",
            "requirements.lock",
            "Dockerfile",
            ".github/workflows/ci.yml",
            ".claude/rules/python.md",
            ".claude/docs/design.md",
            "AGENTS.md",
            "docs/AGENTS.md",
            "web/src/CLAUDE.md",
            "scripts/merge_low_risk.py",
            "a-new-folder/file.md",
        ],
    )
    def test_everything_else_waits_even_beside_low_risk_files(self, path):
        reasons = merge_low_risk.risks({"docs/faq.md": 1, path: 1})

        assert len(reasons) == 1 and path in reasons[0] and "faq" not in reasons[0]

    def test_the_line_limit_leaves_out_what_a_tool_wrote(self):
        most = {"web/src/a.tsx": merge_low_risk.MAX_LINES}

        assert merge_low_risk.risks({**most, "docs/llms-full.txt": 5000}) == []
        assert "over 800" in merge_low_risk.risks({**most, "tests/unit/test_a.py": 1})[0]

    def test_an_empty_diff_waits(self):
        assert merge_low_risk.risks({})


class TestReviewProblems:
    def test_a_finished_review_with_only_low_findings_is_clean(self):
        comment = _comment({"code-review": _result(_finding("low"))})

        assert merge_low_risk.review_problems([comment], COMMIT) == []

    @pytest.mark.parametrize("severity", ["high", "med"])
    def test_a_finding_above_low_waits(self, severity):
        comment = _comment({"code-review": _result(_finding(severity), _finding("low"))})

        assert merge_low_risk.review_problems([comment], COMMIT)

    def test_a_high_the_verifier_did_not_confirm_waits_too(self):
        results = {"code-review": _result(_finding("high"))}
        dropped = {("code-review", 0): "not real"}
        verdict = ai_review.aggregate(["code-review"], results, dropped)
        body = ai_review.render_comment(["code-review"], results, verdict, dropped, commit=COMMIT)

        assert verdict.passed
        assert merge_low_risk.review_problems([{"author": {"login": "github-actions"}, "body": body}], COMMIT)

    def test_a_reviewer_that_did_not_finish_waits_though_the_check_passed(self):
        comment = _comment({"code-review": _result(), "docs-review": None})

        assert "ai-review passed" in comment["body"]
        assert "did not finish" in merge_low_risk.review_problems([comment], COMMIT)[0]

    @pytest.mark.parametrize(
        "comments",
        [
            [],
            [_comment(commit="b2" * 20)],
            [_comment(commit="")],
            [_comment(author="a-stranger")],
        ],
        ids=["none", "an earlier push", "no commit named", "written by someone else"],
    )
    def test_no_result_for_this_commit_waits(self, comments):
        assert "no result" in merge_low_risk.review_problems(comments, COMMIT)[0]

    def test_a_pass_without_a_review_waits(self):
        verdict = ai_review.Verdict(True, [], "Passed by the owner's ai-review-override label.")
        body = ai_review.render_comment([], {}, verdict, commit=COMMIT)

        assert merge_low_risk.review_problems([{"author": {"login": "github-actions"}, "body": body}], COMMIT)


class TestPullProblems:
    def test_a_clean_pull_request_has_none(self):
        assert merge_low_risk.pull_problems(_pull()) == []

    @pytest.mark.parametrize(
        "changes",
        [
            {"state": "MERGED"},
            {"isDraft": True},
            {"isCrossRepository": True},
            {"baseRefName": "master"},
            {"author": {"login": "app/dependabot"}},
            {"mergeStateStatus": "BLOCKED"},
            {"mergeStateStatus": "UNSTABLE"},
            {"mergeStateStatus": "DIRTY"},
            {"labels": [{"name": "AI-Review-Override"}]},
        ],
        ids=str,
    )
    def test_anything_else_waits(self, changes):
        assert len(merge_low_risk.pull_problems(_pull(**changes))) == 1


class TestMain:
    @pytest.fixture
    def state(self, monkeypatch) -> dict:
        """A clean pull request with one docs file, for `main` to read; `ran` records the commands it runs."""
        state = {"pull": _pull(), "stats": {"docs/faq.md": 3}, "ran": []}

        def run(*command: str) -> str:
            state["ran"].append(command)
            return json.dumps(state["pull"]) if command[:3] == ("gh", "pr", "view") else ""

        monkeypatch.setattr(merge_low_risk, "_run", run)
        monkeypatch.setattr(merge_low_risk, "diff_stats", lambda *_: state["stats"])
        return state

    def _merges(self, state: dict) -> list[tuple[str, ...]]:
        return [command for command in state["ran"] if command[:3] == ("gh", "pr", "merge")]

    def test_a_clean_low_risk_pull_request_is_merged_at_the_commit_checked(self, state):
        assert merge_low_risk.main(["7"]) == 0

        (merge,) = self._merges(state)
        assert merge[3] == "7" and merge[-2:] == ("--match-head-commit", COMMIT)

    def test_check_merges_nothing(self, state):
        assert merge_low_risk.main(["7", "--check"]) == 0
        assert self._merges(state) == []

    @pytest.mark.parametrize(
        "change",
        [
            {"stats": {"shortlist/engine/pipeline.py": 1}},
            {"stats": None},
            {"pull": _pull(isDraft=True)},
            {"pull": _pull(comments=[])},
        ],
        ids=["risky file", "unreadable diff", "draft", "no review"],
    )
    def test_nothing_else_is_merged(self, state, change, capsys):
        state.update(change)

        assert merge_low_risk.main(["7"]) == 1
        assert self._merges(state) == []
        assert capsys.readouterr().out.startswith("#7 waits for the owner: ")

    def test_a_failed_command_waits_for_the_owner(self, state, monkeypatch, capsys):
        def fail(*command: str) -> str:
            raise subprocess.CalledProcessError(1, command, stderr="not signed in")

        monkeypatch.setattr(merge_low_risk, "_run", fail)

        assert merge_low_risk.main(["7"]) == 1
        assert "not signed in" in capsys.readouterr().out
