"""Run-log buffering — a run's narration, live in memory and durable in `run_log_lines`.

The engine's progress hook fires thousands of times over a run. `RunLogBuffer` keeps a short
in-memory tail for the most recent runs (what the SSE stream and a mid-run page reload read) and
batches the durable INSERTs behind it, so narration never puts a write on the hot path of a stage
transition. Reads fall back to the DB rows for any run this process didn't handle.
"""

from __future__ import annotations

import threading
from collections import OrderedDict, deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime

from loguru import logger
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.clients.http_retry import redact
from shortlist.server.db.models import RunLogLine, iso_utc

#: The loguru `extra` key that marks a record as this run's work. Set with `contextualize`, which is a
#: contextvar — so it is per thread, and reaches the engine's worker threads only because the engine
#: copies its caller's context into them. Other work in the process (jobs, the watch stream, the event
#: loop) never carries it, which is the whole of the scoping.
_RUN_KEY = "shortlist_run_log"

#: Bound by `plex_pms._TimingHTTPAdapter` on its `PMS SLOW` line. Those were 423 of 457 WARNING/ERROR
#: lines on a real server: they are for reading lock-wait in the container log, and on the Runs page
#: they would bury every warning that matters.
_TIMING_KEY = "timing"

# Set while a forwarded record is being appended. The append can flush to the DB, and anything logged
# during that must not be forwarded again: loguru refuses re-entry into a handler it is already inside.
_forwarding = threading.local()


def problem_line(run_id: int, level: str, reason: str, at: datetime | None = None) -> dict:
    """A warning or error as a run-log line: no person, and the level as its stage.

    Args:
        run_id: The run whose log receives the line.
        level: `"warning"` or `"error"`.
        reason: What happened. Scrubbed here, because the Logs page serves it (rule 9).
        at: When, defaulting to now.
    """
    return {
        "ts": iso_utc(at or datetime.now(UTC)),
        "run_id": run_id,
        "user": "",
        "stage": level,
        "counts": {},
        "reason": redact(reason),
        "level": level,
    }


@contextmanager
def capture_warnings(run_id: int, sink: Callable[[dict], None]) -> Iterator[None]:
    """Copy every WARNING and ERROR logged by this run's own work into the run's activity log.

    Enter it on the thread that runs the engine. Lines land with `user` blank (a log record names no
    person), `stage` and `level` both the level, and the message as `reason` — so the Runs page's
    existing "error" styling and filter pick up an error line with no special case.

    Args:
        run_id: The run whose log receives the lines.
        sink: That run's append sink, from `RunLogBuffer.start`.
    """

    def forward(message) -> None:
        record = message.record
        level = "error" if record["level"].no >= logger.level("ERROR").no else "warning"
        _forwarding.active = True
        try:
            sink(problem_line(run_id, level, record["message"], record["time"].astimezone(UTC)))
        finally:
            _forwarding.active = False

    def ours(record) -> bool:
        extra = record["extra"]
        return (
            extra.get(_RUN_KEY) == run_id and not extra.get(_TIMING_KEY) and not getattr(_forwarding, "active", False)
        )

    handler_id = logger.add(forward, level="WARNING", filter=ours, format="{message}")
    try:
        with logger.contextualize(**{_RUN_KEY: run_id}):
            yield
    finally:
        # A live log-level change mid-run rebuilds loguru's sinks with a blanket `logger.remove()`,
        # which takes this handler with it; the rest of that run's warnings reach the container only.
        with suppress(ValueError):
            logger.remove(handler_id)


def _parse_ts(value: str | None) -> datetime:
    """The progress hook stamps `iso_utc()` strings; turn one back into a datetime for the DB.
    A malformed or missing stamp falls back to now rather than dropping the line."""
    if not value:
        return datetime.now(UTC)
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return datetime.now(UTC)


class RunLogBuffer:
    """The live tail + durable writer for run narration, keyed by run id."""

    #: Flush the narration in batches. A chatty run emits thousands of lines; one INSERT each would
    #: put a write on the hot path of every stage transition for no benefit — nothing reads the
    #: durable copy while the run is live (the SSE tail serves that).
    _LOG_FLUSH_EVERY = 50

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sessions = session_factory
        # run_id -> the run's stage activity log, in memory as the LIVE tail: the SSE stream and a
        # reload during the run read from here. The durable copy lands in `run_log_lines` (see
        # `start`), which is what any later read uses.
        self._run_logs: OrderedDict[int, deque[dict]] = OrderedDict()
        self._run_log_runs = 10  # keep the in-memory tail for this many most-recent runs
        self._log_seq: dict[int, int] = {}  # run_id -> next seq
        self._log_buffer: dict[int, list[dict]] = {}  # run_id -> lines not yet flushed
        self._log_lock = threading.Lock()

    def start(self, run_id: int) -> Callable[[dict], None]:
        """Start (or reset) a run's activity buffer and return an append sink for the progress hook.

        The sink stamps a monotonic `seq` (a timestamp is not unique enough to dedupe on — several
        lines land in the same millisecond), appends to the live tail, and buffers for the DB.
        """
        log: deque[dict] = deque(maxlen=2000)
        # Under the same lock every other reader and writer of these dicts takes. Serialized by the
        # run lock today (one run at a time), so this is latent rather than live — but "latent" is
        # what the eviction below makes it: it DROPS another run's buffer, which `flush` may
        # be reading from a worker thread at that moment.
        with self._log_lock:
            self._run_logs[run_id] = log
            self._run_logs.move_to_end(run_id)
            while len(self._run_logs) > self._run_log_runs:
                evicted, _ = self._run_logs.popitem(last=False)
                self._log_seq.pop(evicted, None)
                self._log_buffer.pop(evicted, None)
            self._log_seq[run_id] = 0
            self._log_buffer[run_id] = []

        def sink(entry: dict) -> None:
            with self._log_lock:
                seq = self._log_seq.get(run_id, 0)
                self._log_seq[run_id] = seq + 1
                entry["seq"] = seq
                entry.setdefault("level", "info")
                log.append(entry)
                buffered = self._log_buffer.setdefault(run_id, [])
                buffered.append(entry)
                due = len(buffered) >= self._LOG_FLUSH_EVERY
            if due:
                self.flush(run_id)

        return sink

    def flush(self, run_id: int) -> None:
        """Write buffered narration to `run_log_lines`. Best-effort: losing a log line must never
        fail a run that has already written to Plex."""
        with self._log_lock:
            pending = self._log_buffer.get(run_id) or []
            self._log_buffer[run_id] = []
        if not pending:
            return
        try:
            with self._sessions() as session:
                session.add_all(
                    [
                        RunLogLine(
                            run_id=run_id,
                            seq=entry["seq"],
                            ts=_parse_ts(entry.get("ts")),
                            user_slug=entry.get("user") or "",
                            stage=entry.get("stage") or "",
                            counts=entry.get("counts") or {},
                            reason=(entry.get("reason") or "")[:1024],
                            level=entry.get("level") or "info",
                        )
                        for entry in pending
                    ]
                )
                session.commit()
        except Exception:
            logger.exception("could not persist {} run-log line(s) for run {}", len(pending), run_id)

    def lines(self, run_id: int, after_seq: int | None = None) -> list[dict]:
        """A run's activity log, newest-last.

        The newest lines come from the live in-memory tail. Anything older than the tail holds, and every
        line of a run this process didn't handle, comes from the durable `run_log_lines` rows.
        """
        with self._log_lock:
            live = list(self._run_logs.get(run_id, ()))
        if not live:
            return self._stored_lines(run_id, after_seq)
        # The tail is small and already materialised, so trimming it in Python costs nothing. The durable
        # read cannot afford that — the poller asks every second.
        tail = [e for e in live if after_seq is None or e["seq"] > after_seq]
        # A long run has pushed its first lines off the tail. They were flushed long before that happened.
        first = live[0]["seq"]
        if first > 0 and (after_seq is None or after_seq < first - 1):
            return self._stored_lines(run_id, after_seq, before_seq=first) + tail
        return tail

    def _stored_lines(self, run_id: int, after_seq: int | None, *, before_seq: int | None = None) -> list[dict]:
        """The stored lines of a run with a `seq` after ``after_seq`` and before ``before_seq``."""
        with self._sessions() as session:
            query = session.query(RunLogLine).filter(RunLogLine.run_id == run_id)
            if after_seq is not None:
                query = query.filter(RunLogLine.seq > after_seq)
            if before_seq is not None:
                query = query.filter(RunLogLine.seq < before_seq)
            rows = query.order_by(RunLogLine.seq).all()
        return [
            {
                "seq": row.seq,
                "ts": iso_utc(row.ts),
                "run_id": run_id,
                "user": row.user_slug,
                "stage": row.stage,
                "counts": row.counts or {},
                **({"reason": row.reason} if row.reason else {}),
                "level": row.level or "info",
            }
            for row in rows
        ]
