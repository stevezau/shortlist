"""Loguru configuration for the server."""

import logging
import sys
import traceback
from contextlib import suppress
from typing import Literal, get_args

from loguru import logger

from shortlist.engine.clients.http_retry import redact

# The levels the UI/API accept, quietest → loudest. TRACE adds full AI prompts + responses;
# DEBUG adds per-source candidate counts, cache hits, throttle waits, and per-row/per-user timing.
LogLevel = Literal["TRACE", "DEBUG", "INFO", "WARNING", "ERROR"]
LOG_LEVELS: tuple[LogLevel, ...] = get_args(LogLevel)

# Remember the file sink between reconfigurations so a live level change (settings PUT) can rebuild
# the stderr sink without losing — or duplicating — the rotating debug file.
_log_file: str | None = None
# The sinks `configure_logging` added. A reconfigure replaces only these: a run captures its own warnings through
# a sink that has to survive a level change.
_sink_ids: list[int] = []

# The stdlib→loguru bridge is installed once (not per reconfigure) so a live level change can't
# stack duplicate root handlers.
_stdlib_bridged = False


class _InterceptHandler(logging.Handler):
    """Route stdlib ``logging`` records into loguru.

    APScheduler (job misfires, "maximum number of running instances reached"), plexapi, and
    SQLAlchemy log via the stdlib root logger — none of which reaches loguru's rotating file
    otherwise. When the 03:30 run doesn't fire, the APScheduler misfire line is exactly what the
    operator needs, and it would never touch ``/config/logs`` without this bridge.
    """

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno
        # Walk back past the stdlib logging frames so loguru attributes the real caller.
        frame, depth = logging.currentframe(), 2
        while frame and frame.f_code.co_filename == logging.__file__:
            frame = frame.f_back
            depth += 1
        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def _bridge_stdlib_logging() -> None:
    """Install the stdlib→loguru bridge once (idempotent)."""
    global _stdlib_bridged
    if _stdlib_bridged:
        return
    logging.basicConfig(handlers=[_InterceptHandler()], level=logging.INFO, force=True)
    # httpx logs a line per request at INFO; our own http_retry already narrates calls at DEBUG.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    # asyncio warns "socket.send() raised exception" every time an SSE/HTTP client disconnects
    # mid-stream — harmless, but noisy now that the bridge surfaces it. Keep real asyncio errors.
    logging.getLogger("asyncio").setLevel(logging.ERROR)
    # APScheduler logs TWO INFO lines for every firing of every scheduled job ("Running job…" and
    # "…executed successfully"). The job-queue drain fires on a short interval, so at INFO that alone
    # produced a pair of lines every few seconds — thousands a day, burying every real event in the
    # log the operator actually reads. Real problems still surface: a job that raises is logged by
    # APScheduler at ERROR, and each Shortlist job records its own outcome to the `jobs` table.
    logging.getLogger("apscheduler.executors.default").setLevel(logging.WARNING)
    logging.getLogger("apscheduler.scheduler").setLevel(logging.WARNING)
    _stdlib_bridged = True


# Loguru's default layout, with the message and traceback masked. `services/log_reader` parses it back.
_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{extra[masked]}</level>\n"
)


def _masked_format(record) -> str:
    """The sinks' format: an exception's text, traceback included, is masked before it is written (rule 9).

    Loguru appends a traceback itself only for a plain string format, so returning the template from a
    function keeps the unmasked one out.
    """
    text = record["message"]
    if record["exception"] is not None:
        text += "\n" + "".join(traceback.format_exception(*record["exception"])).rstrip("\n")
    record["extra"]["masked"] = redact(text)
    return _FORMAT


def normalize_level(level: str | None) -> str:
    """Coerce any input to a valid loguru level name, defaulting to INFO."""
    candidate = (level or "").strip().upper()
    return candidate if candidate in LOG_LEVELS else "INFO"


def configure_logging(level: str = "INFO", log_file: str | None = None) -> None:
    """(Re)configure loguru sinks. Idempotent — safe to call again on a live level change.

    Args:
        level: Minimum level for the stderr sink (console / `docker logs`).
        log_file: Optional rotating file sink path (the server writes under /config/logs/).
            The file sink always captures DEBUG so the on-disk log stays useful even when the
            console is quiet. Passing None keeps the file sink from the previous call.
    """
    global _log_file
    if log_file is not None:
        _log_file = log_file
    # 0 is loguru's own default stderr sink, which would otherwise print every line a second time, unmasked.
    for sink_id in (0, *_sink_ids):
        with suppress(ValueError):  # already gone
            logger.remove(sink_id)
    _sink_ids.clear()
    _sink_ids.append(
        logger.add(sys.stderr, level=normalize_level(level), format=_masked_format, backtrace=False, diagnose=False)
    )
    if _log_file:
        file_sink = logger.add(
            _log_file,
            level="DEBUG",
            format=_masked_format,
            rotation="10 MB",
            retention=10,
            backtrace=False,
            diagnose=False,
        )
        _sink_ids.append(file_sink)
    _bridge_stdlib_logging()
