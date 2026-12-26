"""A fake `gh` and the runner for scripts/ci_already_green.sh."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[3] / "scripts" / "ci_already_green.sh"


SHA = "909f8e02a751f5158417f5d86f5fe376086551c6"


TREE = "a" * 40


THIS_RUN = 500


NEEDS_JQ = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq, as the CI runner has")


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
