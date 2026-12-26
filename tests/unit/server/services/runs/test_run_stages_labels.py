"""Every stage the engine reports has a label in the web app, which otherwise prints the raw stage name."""

from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[5]
RUN_STAGES_TS = ROOT / "web" / "src" / "lib" / "runs" / "run-stages.ts"


def _emitted_stages() -> set[str]:
    """The stage names passed to `emit(ctx, subject, stage, ...)` anywhere in the engine."""
    stages: set[str] = set()
    for path in (ROOT / "shortlist" / "engine").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "emit":
                stage = node.args[2]
                assert isinstance(stage, ast.Constant), f"{path.name}:{node.lineno} passes a computed stage name"
                stages.add(stage.value)
    return stages


def test_every_emitted_stage_has_a_label() -> None:
    source = RUN_STAGES_TS.read_text(encoding="utf-8")
    block = re.search(r"^export const STAGE_LABELS[^{]*\{(.*?)^\};", source, re.MULTILINE | re.DOTALL)
    assert block, "STAGE_LABELS is not in run-stages.ts any more"
    labelled = {
        quoted or bare for quoted, bare in re.findall(r'^\s*(?:"([^"]+)"|(\w+)):', block.group(1), re.MULTILINE)
    }
    emitted = _emitted_stages()

    assert emitted, "no emit calls found in shortlist/engine"
    assert emitted - labelled == set()
