"""Builders and waits shared by the run, report and retention API tests."""

from __future__ import annotations

import time
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from shortlist.server.db.models import PickRow, Run


def add_run(session: Session, **fields: Any) -> Run:
    """A finished manual run, flushed so it has an id; `fields` override any column."""
    run = Run(**{"trigger": "manual", "status": "ok", **fields})
    session.add(run)
    session.flush()
    return run


def pick_row(run: Run, user_id: int, tmdb_id: int, **fields: Any) -> PickRow:
    """One delivered movie pick titled `T<tmdb_id>`, not yet added to a session; `fields` override any column."""
    defaults = {"media_type": "movie", "rating_key": tmdb_id, "rank": 1, "title": f"T{tmdb_id}"}
    return PickRow(run_id=run.id, user_id=user_id, tmdb_id=tmdb_id, **{**defaults, **fields})


def wait_for_run(client: TestClient, run_id: int, timeout_s: float = 60) -> dict:
    """The run's list entry once it has finished; raises, naming the last status, if it never does."""
    deadline = time.monotonic() + timeout_s
    status = None
    while time.monotonic() < deadline:
        entry = next((r for r in client.get("/api/runs").json() if r["id"] == run_id), None)
        status = entry["status"] if entry else None
        if status in ("ok", "error", "aborted"):
            return entry
        time.sleep(0.05)
    raise AssertionError(f"run {run_id} did not finish within {timeout_s}s; last status {status!r}")
