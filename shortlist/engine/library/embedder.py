"""Turns texts into vectors in a separate, low-priority process (`embed_worker.py`).

A process of its own because its memory goes back when it ends (it peaks near 280 MB), and because a processor too
old to run the model kills the worker, not the server. Starting one costs under a second, so none is kept.
Nothing leaves the server: the model is a folder of files (`scripts/fetch_model.py`).
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import select
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

from loguru import logger

#: What `scripts/fetch_model.py` puts in the folder.
MODEL_FILES = ("model_quantized.onnx", "model_quantized.onnx_data", "tokenizer.json")
#: 256 little-endian float16 numbers.
VECTOR_BYTES = 512
_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
_STALL_S = 120.0
_WORKER = "shortlist.engine.library.embed_worker"


class EmbedderError(RuntimeError):
    """The vectors could not be made."""


def _worker_environment() -> dict[str, str]:
    """Only what Python needs to start. The server's environment holds secrets the worker must never see."""
    env = {name: os.environ[name] for name in ("PATH", "LD_LIBRARY_PATH", "PYTHONHOME") if name in os.environ}
    return env | {
        # The folder this package is in, so the worker runs the same code as its caller.
        "PYTHONPATH": str(Path(__file__).resolve().parents[3]),
        "OMP_NUM_THREADS": "2",
        "HF_HUB_OFFLINE": "1",
        "TOKENIZERS_PARALLELISM": "false",
    }


def _lines(pipe) -> Iterator[bytes]:
    """The worker's output line by line, giving up when none comes for `_STALL_S`."""
    fd = pipe.fileno()
    buffer = b""
    deadline = time.monotonic() + _STALL_S
    while True:
        line, newline, rest = buffer.partition(b"\n")
        if newline:
            buffer = rest
            yield line
            deadline = time.monotonic() + _STALL_S
            continue
        if not select.select([fd], [], [], max(0.0, deadline - time.monotonic()))[0]:
            raise EmbedderError(f"the model process sent nothing for {_STALL_S:.0f} seconds")
        chunk = os.read(fd, 65536)
        if not chunk:
            return
        buffer += chunk


def _decode(line: bytes) -> list[bytes]:
    try:
        vectors = [base64.b64decode(item, validate=True) for item in json.loads(line)]
    except (ValueError, TypeError, binascii.Error) as e:
        raise EmbedderError("the model process sent something unreadable") from e
    if not vectors or any(len(vector) != VECTOR_BYTES for vector in vectors):
        raise EmbedderError("the model process sent something unreadable")
    return vectors


class Embedder:
    """Make vectors with the model in ``model_dir``."""

    def __init__(self, model_dir: Path):
        self.model_dir = Path(model_dir)

    def why_not(self) -> str | None:
        """Why vectors cannot be made here, or None."""
        missing = [name for name in MODEL_FILES if not (self.model_dir / name).is_file()]
        if missing:
            logger.debug("title model: {} missing from {}", ", ".join(missing), self.model_dir)
            return "Shortlist's title model is missing. Pull the Docker image again, then restart."
        return None

    def embed(
        self,
        texts: Sequence[str],
        *,
        query: bool = False,
        on_batch: Callable[[list[bytes]], None] | None = None,
        stop_after_s: float | None = None,
    ) -> list[bytes]:
        """One vector per text, in order.

        Args:
            texts: What to read.
            query: The texts are searches, not titles; the model is told so.
            on_batch: Called with each batch of vectors as it arrives.
            stop_after_s: Stop after the batch that passes this, returning fewer vectors than texts.

        Returns:
            The vectors, 512 bytes each.

        Raises:
            EmbedderError: The model is missing, or its process died, stalled or sent something unreadable.
        """
        if not texts:
            return []
        if why := self.why_not():
            raise EmbedderError(why)
        prefix = _QUERY_PREFIX if query else ""
        request = {"texts": [(prefix + text).encode("utf-8", "replace").decode("utf-8") for text in texts]}
        started = time.monotonic()
        vectors: list[bytes] = []
        # Files, not pipes, for what goes in and for errors: neither can then block the worker or this thread.
        with tempfile.TemporaryFile() as stdin, tempfile.TemporaryFile() as stderr:
            stdin.write(json.dumps(request).encode() + b"\n")
            stdin.seek(0)
            try:
                worker = subprocess.Popen(
                    [sys.executable, "-P", "-m", _WORKER, str(self.model_dir.resolve())],
                    stdin=stdin,
                    stdout=subprocess.PIPE,
                    stderr=stderr,
                    env=_worker_environment(),
                )
            except OSError as e:
                raise EmbedderError(f"the model process could not be started: {e}") from e
            assert worker.stdout is not None  # asked for above
            try:
                for line in _lines(worker.stdout):
                    batch = _decode(line)
                    if len(vectors) + len(batch) > len(texts):
                        raise EmbedderError("the model process sent more vectors than it was asked for")
                    vectors += batch
                    if on_batch is not None:
                        on_batch(batch)
                    if len(vectors) == len(texts):
                        break
                    if stop_after_s is not None and time.monotonic() - started >= stop_after_s:
                        return vectors
                if len(vectors) < len(texts):
                    raise EmbedderError(f"the model process ended early (exit code {worker.wait(timeout=_STALL_S)})")
            except (EmbedderError, subprocess.TimeoutExpired) as e:
                stderr.seek(0)
                last = stderr.read().decode("utf-8", "replace").strip().rsplit("\n", 1)[-1]
                logger.warning("embedder: {}; its last words: {}", e, last or "none")
                raise EmbedderError(str(e)) from e
            finally:
                worker.kill()
                worker.wait()
                worker.stdout.close()
        return vectors
