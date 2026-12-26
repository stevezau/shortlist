"""The run log a reader gets: every line of a run, from the live tail and the stored rows together."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import sessionmaker

from shortlist.server.db.models import Run
from shortlist.server.services.runs.log import RunLogBuffer

#: More lines than the live tail holds.
LINES = 2100


@pytest.fixture
def buffer(sessions: sessionmaker) -> RunLogBuffer:
    with sessions() as session:
        session.add(Run(id=1, trigger="manual", status="running", started_at=datetime(2026, 8, 4, tzinfo=UTC)))
        session.commit()
    buffer = RunLogBuffer(sessions)
    sink = buffer.start(1)
    for i in range(LINES):
        sink({"ts": "2026-08-04T10:00:00+00:00", "run_id": 1, "user": "sarah", "stage": f"s{i}", "counts": {}})
    return buffer


@pytest.mark.parametrize(("after_seq", "first"), [(None, 0), (9, 10), (99, 100), (1999, 2000), (LINES - 1, None)])
def test_a_run_longer_than_the_live_tail_is_returned_whole(buffer, after_seq, first):
    seqs = [line["seq"] for line in buffer.lines(1, after_seq=after_seq)]

    assert seqs == ([] if first is None else list(range(first, LINES)))


def test_the_earlier_lines_read_the_same_as_the_live_ones(buffer):
    lines = buffer.lines(1)

    assert lines[0]["stage"] == "s0"
    assert lines[0]["user"] == "sarah"
