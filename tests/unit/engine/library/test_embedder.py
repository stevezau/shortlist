from __future__ import annotations

import base64
import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest
from loguru import logger

from shortlist.engine.library import embedder as embedder_module
from shortlist.engine.library.embedder import MODEL_FILES, Embedder, EmbedderError

REAL_MODEL = Path(__file__).parents[4] / ".model"
#: One line of one vector, as the worker writes it.
LINE = '["' + base64.b64encode(bytes(512)).decode() + '"]'


@pytest.fixture
def model(tmp_path: Path) -> Embedder:
    for name in MODEL_FILES:
        (tmp_path / name).write_bytes(b"")
    return Embedder(tmp_path)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch):
    """Run ``script`` in the worker's place, with its pipes and environment. Returns the processes started."""
    started: list[subprocess.Popen] = []
    real = subprocess.Popen

    def use(script: str) -> list[subprocess.Popen]:
        def popen(argv, **kwargs):
            started.append(real([sys.executable, "-c", script], **kwargs))
            return started[-1]

        monkeypatch.setattr(embedder_module.subprocess, "Popen", popen)
        return started

    return use


def lines(count: int, then: str = "") -> str:
    return f"import time\nfor _ in range({count}):\n    print('{LINE}', flush=True)\n{then}"


def test_a_missing_model_says_what_to_do_and_the_log_names_the_files(tmp_path: Path):
    logged: list[str] = []
    sink = logger.add(lambda message: logged.append(str(message)), level="DEBUG")
    try:
        assert "Pull the Docker image" in Embedder(tmp_path).why_not()
    finally:
        logger.remove(sink)
    assert any("tokenizer.json" in line for line in logged)
    with pytest.raises(EmbedderError, match="missing"):
        Embedder(tmp_path).embed(["a"])


def test_each_batch_is_handed_over_as_it_comes(model: Embedder, worker):
    worker(lines(2))
    batches: list = []

    assert len(model.embed(["a", "b"], on_batch=batches.append)) == 2
    assert [len(b) for b in batches] == [1, 1]


@pytest.mark.parametrize(
    "script",
    [
        "import sys; sys.exit(3)",
        lines(1, "raise SystemExit(1)"),
        "print('not json', flush=True)",
        "print('[\"c2hvcnQ=\"]', flush=True)",
        # Three vectors in one batch, for two texts.
        f"print('{LINE[:-1]},{LINE[1:-1]},{LINE[1:]}', flush=True)",
    ],
    ids=["dies", "dies-half-way", "rubbish", "short-vector", "too-many"],
)
def test_a_bad_worker_raises(model: Embedder, worker, script: str):
    worker(script)

    with pytest.raises(EmbedderError):
        model.embed(["a", "b"])


def test_a_silent_worker_is_killed(model: Embedder, worker, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(embedder_module, "_STALL_S", 0.5)
    started = worker("import time; time.sleep(60)")

    with pytest.raises(EmbedderError, match="nothing"):
        model.embed(["a"])

    assert started[0].poll() is not None


def test_out_of_time_returns_what_is_done(model: Embedder, worker):
    started = worker(lines(1, "time.sleep(60)"))

    assert len(model.embed(["a", "b"], stop_after_s=0)) == 1
    assert started[0].poll() is not None


def test_the_worker_is_reaped_when_the_caller_raises(model: Embedder, worker):
    started = worker(lines(1, "time.sleep(60)"))

    def fail(batch):
        raise ValueError("no room")

    with pytest.raises(ValueError):
        model.embed(["a", "b"], on_batch=fail)

    assert started[0].poll() is not None


def test_the_worker_never_gets_our_secrets(model: Embedder, worker, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SHORTLIST_PLEX_TOKEN", "made-up-secret")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "made-up-secret")
    seen = tmp_path / "env"
    worker(f"import os; open({str(seen)!r}, 'w').write('\\n'.join(os.environ))\n" + lines(1))

    model.embed(["a"])

    allowed = {"PATH", "LD_LIBRARY_PATH", "PYTHONHOME", "PYTHONPATH", "OMP_NUM_THREADS", "HF_HUB_OFFLINE"}
    # LC_CTYPE is set by Python itself in a bare environment.
    assert set(seen.read_text().split("\n")) <= allowed | {"TOKENIZERS_PARALLELISM", "LC_CTYPE"}


@pytest.mark.skipif(
    not all((REAL_MODEL / name).is_file() for name in MODEL_FILES),
    reason="the model is not here: python scripts/fetch_model.py",
)
def test_the_real_model_puts_alike_plots_closest():
    model = Embedder(Path(os.environ.get("SHORTLIST_MODEL_DIR", REAL_MODEL)))
    plots = [
        "A crew of thieves plans one last bank robbery.",
        "A shy gardener grows prize roses for the village fair.",
        "Burglars set out to crack the vault of a casino.",
        # Over 16 texts, so more than one batch, of very different lengths.
        *[f"Number {i}. " + "A long story. " * (i * 5) for i in range(17)],
    ]

    vectors = [struct.unpack("<256e", v) for v in model.embed(plots)]

    def alike(a, b):
        return sum(x * y for x, y in zip(a, b, strict=True))

    assert len(vectors) == len(plots)
    assert all(abs(alike(v, v) - 1) < 0.01 for v in vectors)
    assert alike(vectors[0], vectors[2]) > alike(vectors[0], vectors[1])
    assert len(model.embed(["a heist"], query=True)) == 1
