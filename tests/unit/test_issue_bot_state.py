"""scripts/issue_bot.py reads the issue as it is now, not as it was when the run was queued.

The jobs for one issue can overlap, and only one run of a job waits per issue, so a newer comment cancels the
waiting one. Each run therefore makes good what an earlier one missed.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "issue_bot.py"
spec = importlib.util.spec_from_file_location("issue_bot_state", SCRIPT)
issue_bot = importlib.util.module_from_spec(spec)
# dataclasses looks the module up by name while building Actions.
sys.modules[spec.name] = issue_bot
spec.loader.exec_module(issue_bot)

ASKED_AT = "2020-01-02T10:00:00Z"
BEFORE, AFTER = "2020-01-02T09:00:00Z", "2020-01-02T11:00:00Z"
RESULT = {"labels": ["bug"], "missing": ["version"]}


def _comment(login: str, association: str = "NONE") -> dict:
    return {"author": {"login": login}, "authorAssociation": association}


def _run(command: str, monkeypatch, tmp_path, *, gh: dict, env: dict) -> list[list[str]]:
    """Run one subcommand with a fake `gh` that answers reads from `gh` and records the writes."""
    writes: list[list[str]] = []

    def fake_run(args, **kwargs):
        if args[1:3] == ["issue", "edit"] or args[1:3] == ["issue", "comment"]:
            writes.append(args)
            out = ""
        elif args[1:3] == ["issue", "list"]:
            out = "[]"
        elif args[1:3] == ["issue", "view"] and "comments" in args[args.index("--json") + 1]:
            out = json.dumps(gh["issue"])
        elif args[1:3] == ["issue", "view"]:
            out = json.dumps(gh["labels"])
        elif args[1] == "api" and args[-3].endswith("/events"):
            out = "".join(f"{when}\n" for when in gh.get("asked", []))
        elif args[1] == "api" and args[-3].endswith("/comments"):
            out = "".join(f"{when}\t{login}\n" for login, when in gh.get("comments", []))
        else:
            raise AssertionError(f"unexpected gh call: {args}")
        return type("Done", (), {"stdout": out})()

    monkeypatch.setattr(issue_bot.subprocess, "run", fake_run)
    for name, value in {"REPO": "o/r", "NUMBER": "41", "AUTHOR_ASSOCIATION": "NONE", **env}.items():
        monkeypatch.setenv(name, value)
    assert issue_bot.main(["issue_bot.py", command]) == 0
    return writes


def _labels(writes: list[list[str]], flag: str) -> list[str]:
    return next((w[w.index(flag) + 1].split(",") for w in writes if flag in w), [])


def _new(monkeypatch, tmp_path, state: str = "OPEN", comments: list[dict] | None = None) -> list[list[str]]:
    issue = {"state": state, "author": {"login": "sam"}, "comments": comments or []}
    return _run("new", monkeypatch, tmp_path, gh={"issue": issue}, env={"RESULT": json.dumps(RESULT)})


def test_an_untouched_issue_is_asked_for_details(monkeypatch, tmp_path):
    writes = _new(monkeypatch, tmp_path, comments=[_comment("passerby")])

    assert _labels(writes, "--add-label") == ["bug", "waiting response"]
    assert any(w[1:3] == ["issue", "comment"] for w in writes)


@pytest.mark.parametrize(
    "seen", [{"state": "CLOSED"}, {"comments": [_comment("maintainer", "OWNER")]}], ids=["closed", "owner replied"]
)
def test_an_issue_nobody_is_waiting_on_gets_topic_labels_only(seen, monkeypatch, tmp_path):
    writes = _new(monkeypatch, tmp_path, **seen)

    assert _labels(writes, "--add-label") == ["bug"]
    assert len(writes) == 1


def test_an_author_who_already_commented_is_not_asked_again(monkeypatch, tmp_path):
    writes = _new(monkeypatch, tmp_path, comments=[_comment("sam")])

    assert _labels(writes, "--add-label") == ["bug", "needs reply"]
    assert len(writes) == 1


@pytest.mark.parametrize(("commented", "cleared"), [(AFTER, True), (BEFORE, False)])
def test_a_later_comment_makes_good_a_cancelled_run_of_the_authors(commented, cleared, monkeypatch, tmp_path):
    gh = {
        "labels": ["waiting response", "needs reply"],
        "asked": [ASKED_AT],
        "comments": [("sam", commented), ("passerby", AFTER)],
    }
    env = {"ISSUE_AUTHOR": "sam", "COMMENT_AUTHOR": "passerby"}

    writes = _run("comment", monkeypatch, tmp_path, gh=gh, env=env)

    assert _labels(writes, "--remove-label") == (["waiting response"] if cleared else [])


def test_the_authors_answer_counts_from_the_latest_time_the_bot_waited(monkeypatch, tmp_path):
    gh = {"labels": ["waiting response"], "asked": [BEFORE, AFTER], "comments": [("sam", ASKED_AT)]}
    env = {"ISSUE_AUTHOR": "sam", "COMMENT_AUTHOR": "passerby"}

    writes = _run("comment", monkeypatch, tmp_path, gh=gh, env=env)

    assert _labels(writes, "--remove-label") == []
