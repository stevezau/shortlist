"""pyproject's pytest settings, and the CI command that relies on them."""

import tomllib
from pathlib import Path

REPO = Path(__file__).parents[3]
PYPROJECT = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))


def test_a_scoped_run_measures_no_coverage():
    # With --cov in addopts, fail_under failed every documented one-file run although its tests passed.
    assert "--cov" not in PYPROJECT["tool"]["pytest"]["ini_options"]["addopts"]


def test_ci_shards_measure_coverage_and_leave_the_gate_to_the_coverage_job():
    workflow = (REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    command = " ".join(workflow.split("pytest -n 4 --splits")[1].split("env:")[0].split())

    assert "--cov=shortlist" in command
    assert "--cov-fail-under=0" in command
    assert PYPROJECT["tool"]["coverage"]["report"]["fail_under"] == 80


def test_no_marker_is_declared_for_tests_that_need_a_real_server():
    markers = PYPROJECT["tool"]["pytest"]["ini_options"]["markers"]

    assert [marker for marker in markers if marker.startswith("plex:")] == []
