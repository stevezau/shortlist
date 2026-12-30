from __future__ import annotations

import threading

import pytest

from shortlist.server.services.plans import conversation, process
from tests.unit.server.services.plans.plans_support import Fake


@pytest.fixture
def fake(tmp_path, monkeypatch) -> Fake:
    """The stand-in is a Python script, and the interpreter running the tests may live where a confined program can't
    reach. `test_plan_confine.py` holds the confinement itself."""
    monkeypatch.setattr(process, "confined", lambda command, _folder: command)
    return Fake(tmp_path)


@pytest.fixture(autouse=True)
def _nobody_is_busy(monkeypatch) -> None:
    monkeypatch.setattr(conversation, "_queues", {})
    monkeypatch.setattr(conversation, "closing", threading.Event())
    monkeypatch.setattr(conversation, "_running", {})
