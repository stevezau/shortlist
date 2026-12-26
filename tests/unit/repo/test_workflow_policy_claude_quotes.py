"""A comment's quoted lines are someone's earlier words, so claude.yml must not read a request out of them."""

import pytest

from tests.unit.repo.workflow_policy_support import READ_ONLY, _mode_outputs, _run_fork_step

# What GitHub's "Quote reply" writes: the quoted lines, a blank line, then the reply, with CRLF line ends.
QUOTED_GO = [
    "> @claude go\nno, wait",
    "> To build it, comment @claude go, and I will open a branch.\r\n\r\nWhat about the migration?",
    "> @claude go\r\n\r\n@claude what would that change?",
    "  > @claude please go\nthanks",
]


@pytest.mark.parametrize("body", QUOTED_GO)
def test_a_go_inside_a_quote_stays_read_only(body, tmp_path):
    assert set(_mode_outputs(body, tmp_path)["deny"].split(",")) >= READ_ONLY


def test_a_go_below_a_quote_may_edit(tmp_path):
    outputs = _mode_outputs("> @claude deliver\r\n\r\n@claude go", tmp_path)

    assert not READ_ONLY & set(outputs["deny"].split(","))


def test_a_review_request_only_quoted_does_not_open_a_fork_run(tmp_path):
    _run_fork_step("someone/repo", "issue_comment", "> @claude review\n\n@claude go", "a.py", 1, False, tmp_path)
