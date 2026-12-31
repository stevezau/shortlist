"""The stand-in program in a plan's folder, and what it was asked."""

from __future__ import annotations

import gc
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from shortlist.engine.curator.base import ToolSpec
from shortlist.server.services.plans.programs.base import Place
from shortlist.server.services.settings.secrets import SecretBox

FAKE = Path(__file__).parents[4] / "fakes" / "fake_plan_program.py"
PROGRAM_IDS = ("codex", "claude", "copilot")

SCHEMA = {"type": "object", "properties": {"genre": {"type": "string"}, "n": {"type": "integer"}}}
TOOLS = (ToolSpec("search_library", "Search the library.", SCHEMA), ToolSpec("build_row", "Finish.", SCHEMA))


@dataclass
class Fake:
    """Installs copies of the stand-in under ``folder``, steers them and reads back what they saw."""

    folder: Path

    @property
    def _log(self) -> Path:
        return self.folder / "fake.log"

    @property
    def _steer(self) -> Path:
        return self.folder / "steer.json"

    def install(self, place: Place, version: str = "9.9") -> Path:
        run = place.root / "program" / version / "run"
        run.parent.mkdir(parents=True, exist_ok=True)
        body = FAKE.read_text().split("\n", 1)[1]
        body = body.replace("__LOG__", str(self._log)).replace("__STEER__", str(self._steer))
        run.write_text(f"#!{sys.executable} -I\n{body}")
        run.chmod(0o755)
        return run

    def steer(self, **how) -> None:
        # Put in place whole: the stand-in reads this every 20 ms, and half a file would end it.
        whole = self._steer.with_name("steer.json.new")
        whole.write_text(json.dumps(how))
        whole.replace(self._steer)

    def seen(self) -> list[dict]:
        if not self._log.exists():
            return []
        return [json.loads(line) for line in self._log.read_text().splitlines()]

    def runs(self) -> list[dict]:
        return [entry for entry in self.seen() if "args" in entry]

    def commands(self) -> list[list[str]]:
        return [entry["command"] for entry in self.seen() if "command" in entry]


def app_state(sessions, folder: Path) -> SimpleNamespace:
    return SimpleNamespace(sessions=sessions, secrets=SecretBox(folder), config_dir=folder, chatgpt_pending=None)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_until(true, *, seconds: float = 15.0) -> None:
    until = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < until, "it never happened"
        gc.collect()
        time.sleep(0.01)
