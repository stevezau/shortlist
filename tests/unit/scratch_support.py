"""Runs a throwaway pytest project to check where test scratch goes."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]


_SAMPLE = """
from pathlib import Path

def test_scratch(tmp_path):
    (tmp_path / "payload").write_text("test-owned data")
    Path("allocated.txt").write_text(str(tmp_path))
"""


def _run_pytest(
    project: Path,
    scratch: Path | None,
    *,
    source: str = _SAMPLE,
    args: tuple[str, ...] = (),
    conftest: str = "",
    filename: str = "test_sample.py",
) -> subprocess.CompletedProcess[str]:
    project.mkdir(exist_ok=True)
    (project / "pytest.ini").write_text(
        "[pytest]\ntmp_path_retention_count = 2\ntmp_path_retention_policy = failed\n"
        "markers = real_migrations: requires an empty database directory\n"
    )
    (project / filename).write_text(textwrap.dedent(source))
    (project / "conftest.py").write_text(conftest)
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    env.update(
        PYTHONPATH=str(_REPO_ROOT),
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    )
    if scratch is not None:
        env["PYTEST_DEBUG_TEMPROOT"] = str(scratch)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.scratch", "-c", "pytest.ini", "-q", *args, filename],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _assert_exit(result: subprocess.CompletedProcess[str], code: int) -> None:
    assert result.returncode == code, result.stdout + result.stderr
