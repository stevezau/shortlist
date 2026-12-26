"""scripts/ai_review.py: which findings the comment keeps, where the rest go, and reading the label events."""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[3] / "scripts" / "ai_review.py"
spec = importlib.util.spec_from_file_location("ai_review", SCRIPT)
ai_review = importlib.util.module_from_spec(spec)
# dataclasses looks the module up by name while building Verdict.
sys.modules["ai_review"] = ai_review
spec.loader.exec_module(ai_review)


def _finding(severity: str, summary: str) -> dict:
    return {"severity": severity, "file": "shortlist/x.py", "line": 1, "summary": summary}


def _results(*findings: dict) -> dict:
    return {"code-review": {"subtype": "success", "structured_output": {"findings": list(findings)}}}


def _over_the_cap() -> dict:
    lows = [_finding("low", f"low {n}") for n in range(ai_review.MAX_COMMENT_FINDINGS + 1)]
    return _results(*lows, _finding("high", "::error:: the high one"))


def _verdict() -> "ai_review.Verdict":
    return ai_review.Verdict(False, ["code-review"], "code-review found 1 HIGH.")


def _listed(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("- ")]


def test_a_high_finding_past_the_cap_is_listed_first():
    listed = _listed(ai_review.render_comment(["code-review"], _over_the_cap(), _verdict()))

    assert listed[0].startswith("- HIGH (code-review)")
    assert len(listed) == ai_review.MAX_COMMENT_FINDINGS + 1  # the cap, then the "more" line


def test_the_findings_the_comment_leaves_out_are_in_the_job_log(tmp_path, capsys):
    ai_review._write_comment(tmp_path, _verdict(), ["code-review"], _over_the_cap())

    comment = (tmp_path / "ai-review.md").read_text(encoding="utf-8")
    logged = capsys.readouterr().out.splitlines()
    assert "- ... and 2 more in the job log." in comment
    assert [line.rsplit(": ", 1)[1] for line in logged] == ["low 29", "low 30"]
    # Untrusted text never starts a log line, where `::` would be read as a workflow command.
    assert all(line.startswith("- ") for line in logged)


def test_nothing_is_logged_when_the_comment_holds_every_finding(tmp_path, capsys):
    ai_review._write_comment(tmp_path, _verdict(), ["code-review"], _results(_finding("low", "one")))

    assert capsys.readouterr().out == ""


class TestLabelEvents:
    def _gh(self, monkeypatch, stdout: str, code: int = 0) -> list[list[str]]:
        calls: list[list[str]] = []

        def run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, code, stdout, "HTTP 502")

        monkeypatch.setattr(ai_review.subprocess, "run", run)
        return calls

    def test_every_page_of_events_is_asked_for_and_flattened(self, monkeypatch):
        calls = self._gh(monkeypatch, json.dumps([[{"id": 1}], [{"id": 2}]]))

        assert ai_review._label_events("o/r", 7) == [{"id": 1}, {"id": 2}]
        assert calls == [["gh", "api", "--paginate", "--slurp", "repos/o/r/issues/7/events?per_page=100"]]

    def test_a_failed_read_is_no_events_and_says_so(self, monkeypatch, capsys):
        self._gh(monkeypatch, "", code=1)

        assert ai_review._label_events("o/r", 7) == []
        assert "::warning::could not read the pull request's events: HTTP 502" in capsys.readouterr().out

    @pytest.mark.parametrize("stdout", ["not json", "7"])
    def test_an_answer_that_is_not_pages_of_events_is_no_events(self, monkeypatch, stdout: str):
        self._gh(monkeypatch, stdout)

        assert ai_review._label_events("o/r", 7) == []
