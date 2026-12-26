"""scripts/ci_already_green.sh asks about this commit's tree and this workflow's runs, and nothing else."""

from pathlib import Path

from tests.unit.repo.ci_already_green_support import NEEDS_JQ, SHA, _check, _fake_gh, _run, _runs

pytestmark = NEEDS_JQ


def test_it_reads_this_commits_tree_then_the_ci_workflows_runs(tmp_path: Path):
    bin_dir = _fake_gh(tmp_path, body=_runs(_run("CI", "workflow_dispatch")))

    assert _check(tmp_path, bin_dir) == "green=true"

    asked = [
        call.split()[1].split("?")[0] for call in (tmp_path / "calls").read_text().splitlines() if call[:4] == "api "
    ]
    assert asked == [f"repos/o/r/commits/{SHA}", "repos/o/r/actions/workflows/ci.yml/runs"]
