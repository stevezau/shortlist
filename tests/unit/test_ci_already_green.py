"""scripts/ci_already_green.sh: CI skips the suite only when another run already passed on this commit's tree.

Skipping is what publishes an image without running tests, so every doubt must answer "not green".
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "ci_already_green.sh"
SHA = "909f8e02a751f5158417f5d86f5fe376086551c6"
TREE = "a" * 40
THIS_RUN = 500

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq, as the CI runner has")


def _run(
    name: str, event: str, conclusion: str = "success", head_sha: str = SHA, run_id: int = 400, tree_id: str = TREE
) -> dict:
    return {
        "id": run_id,
        "name": name,
        "event": event,
        "conclusion": conclusion,
        "head_sha": head_sha,
        "head_commit": {"id": head_sha, "tree_id": tree_id},
        "html_url": f"https://github.com/o/r/actions/runs/{run_id}",
    }


def _fake_gh(tmp_path: Path, *, body: str, exit_code: int = 0, tree: str | None = TREE) -> Path:
    """A `gh` that answers `gh api URL --jq FILTER` like the real one: jq on success, the raw body on error.

    The commits endpoint answers with `tree` (None makes it fail like an API error).
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (tmp_path / "body.json").write_text(body)
    gh = bin_dir / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "$@" >> "{tmp_path}/calls"\n'
        'if [[ "$2" == */commits/* ]]; then\n'
        + (f'  echo "{tree}"\n' if tree is not None else '  echo \'{"message":"Not Found"}\'; exit 1\n')
        + "  exit 0\nfi\n"
        f'if [[ {exit_code} -ne 0 ]]; then cat "{tmp_path}/body.json"; exit {exit_code}; fi\n'
        'while [[ $# -gt 0 && "$1" != --jq ]]; do shift; done\n'
        f'jq -c "$2" "{tmp_path}/body.json"\n'
    )
    gh.chmod(0o755)
    return bin_dir


def _check(tmp_path: Path, bin_dir: Path, event: str = "push") -> str:
    env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    result = subprocess.run(
        ["bash", str(SCRIPT), "o/r", SHA, str(THIS_RUN), event], env=env, capture_output=True, text=True, check=True
    )
    return result.stdout.strip()


def _runs(*runs: dict) -> str:
    return json.dumps({"total_count": len(runs), "workflow_runs": list(runs)})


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
