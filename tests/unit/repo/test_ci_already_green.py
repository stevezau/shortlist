"""scripts/ci_already_green.sh: CI skips the suite only when another run already passed on this commit's tree.

Skipping is what publishes an image without running tests, so every doubt must answer "not green".
"""

from pathlib import Path

import pytest

from tests.unit.repo.ci_already_green_support import NEEDS_JQ, THIS_RUN, _check, _fake_gh, _run, _runs

pytestmark = NEEDS_JQ


class TestAlreadyGreen:
    def test_a_green_branch_run_on_this_commit_skips_the_suite(self, tmp_path: Path):
        bin_dir = _fake_gh(tmp_path, body=_runs(_run("CI", "workflow_dispatch")))

        assert _check(tmp_path, bin_dir) == "green=true"

    @pytest.mark.parametrize(
        "other",
        [
            _run("CI", "workflow_dispatch", conclusion="failure"),
            _run("CI", "workflow_dispatch", tree_id="b" * 40),
            _run("CI", "pull_request"),
            _run("CI", "push", run_id=THIS_RUN),
        ],
        ids=["failed", "another-tree", "pull-request", "this-run-itself"],
    )
    def test_no_other_passing_push_or_dispatch_run_means_not_green(self, tmp_path: Path, other: dict):
        bin_dir = _fake_gh(tmp_path, body=_runs(other))

        assert _check(tmp_path, bin_dir) == "green=false"

    def test_a_green_run_on_another_commit_with_the_same_tree_skips_the_suite(self, tmp_path: Path):
        # A release's merge commit has dev's tree, so the dev run's result covers the tag.
        bin_dir = _fake_gh(tmp_path, body=_runs(_run("CI", "push", head_sha="1" * 40)))

        assert _check(tmp_path, bin_dir) == "green=true"

    @pytest.mark.parametrize("tree", [None, "", "not-a-tree", "a" * 39], ids=["api-error", "empty", "junk", "short"])
    def test_a_tree_that_cannot_be_read_means_not_green(self, tmp_path: Path, tree: str | None):
        bin_dir = _fake_gh(tmp_path, body=_runs(_run("CI", "workflow_dispatch")), tree=tree)

        assert _check(tmp_path, bin_dir) == "green=false"

    def test_an_api_error_means_not_green(self, tmp_path: Path):
        # gh prints the error body to stdout and ignores --jq; that body holds a docs URL.
        error = '{"message":"Not Found","documentation_url":"https://docs.github.com/rest","status":"404"}'
        bin_dir = _fake_gh(tmp_path, body=error, exit_code=1)

        assert _check(tmp_path, bin_dir) == "green=false"

    def test_output_that_is_not_a_count_means_not_green(self, tmp_path: Path):
        bin_dir = _fake_gh(tmp_path, body='"https://example.com"')

        assert _check(tmp_path, bin_dir) == "green=false"

    def test_only_a_push_may_skip(self, tmp_path: Path):
        bin_dir = _fake_gh(tmp_path, body=_runs(_run("CI", "workflow_dispatch")))

        assert _check(tmp_path, bin_dir, event="workflow_dispatch") == "green=false"
        assert not (tmp_path / "calls").exists()
