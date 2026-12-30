"""Who gets a plan's program next: the owner's own request first, background work waiting as long as it needs."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from shortlist.engine.curator.base import PlanError
from shortlist.server.services.plans import conversation
from shortlist.server.services.plans.conversation import take_turn
from shortlist.server.services.plans.programs import PROGRAMS
from tests.unit.server.services.plans.plans_support import wait_until

PROGRAM = PROGRAMS["claude"]


class Clock:
    """`time.monotonic`, moved by hand."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(conversation, "time", SimpleNamespace(monotonic=clock.monotonic))
    monkeypatch.setattr(conversation, "_LOOK_S", 0.01)
    return clock


class Caller:
    """A thread that asks for a turn and, once it has it, gives it back."""

    def __init__(self, order: list[str], name: str, **how) -> None:
        self.error = ""

        def ask() -> None:
            try:
                turn = take_turn(PROGRAM, **how)
            except PlanError as error:
                self.error = str(error)
                return
            order.append(name)
            turn.release()

        self.thread = threading.Thread(target=ask)
        self.thread.start()

    def done(self) -> str:
        self.thread.join(timeout=20)
        assert not self.thread.is_alive()
        return self.error


def _waiting() -> int:
    line = conversation._queues[PROGRAM.id]
    return len(line.front) + len(line.back)


def test_two_background_callers_both_finish_though_the_first_takes_minutes(clock):
    held = take_turn(PROGRAM, background=True)
    order: list[str] = []
    callers = []
    callers.append(Caller(order, "first", background=True))
    wait_until(lambda: _waiting() == 1)
    callers.append(Caller(order, "second", background=True))
    wait_until(lambda: _waiting() == 2)

    clock.now += 600
    held.release()

    assert [caller.done() for caller in callers] == ["", ""]
    assert order == ["first", "second"]


def test_the_owner_gives_up_long_before_background_work(clock):
    held = take_turn(PROGRAM)
    order: list[str] = []
    background = Caller(order, "background", background=True)
    owner = Caller(order, "owner")
    wait_until(lambda: _waiting() == 2)

    clock.now += 91

    assert owner.done() == "Claude is busy with another request. Try again in a minute."
    assert background.thread.is_alive()
    clock.now += 3600
    assert background.done() == "Claude is busy with another request. Try again in a minute."
    held.release()


def test_the_owners_request_goes_ahead_of_queued_background_work(clock):
    held = take_turn(PROGRAM)
    order: list[str] = []
    background = Caller(order, "background", background=True)
    wait_until(lambda: _waiting() == 1)
    owner = Caller(order, "owner")
    wait_until(lambda: _waiting() == 2)

    held.release()

    assert (owner.done(), background.done()) == ("", "")
    assert order == ["owner", "background"]


def test_a_cancelled_run_stops_waiting(clock):
    held = take_turn(PROGRAM)
    stop = threading.Event()
    caller = Caller([], "run", background=True, cancelled=stop.is_set)
    wait_until(lambda: _waiting() == 1)

    stop.set()

    assert caller.done() == "The run was cancelled before your Claude plan was free."
    assert _waiting() == 0
    held.release()


def test_a_plan_changed_as_its_program_comes_free_is_not_asked(clock):
    held = take_turn(PROGRAM)
    looks: list[bool] = []

    def still_wanted() -> bool:
        looks.append(not looks)
        if looks == [True]:
            # The owner picks another AI right after this look, and the program is free before the next one.
            held.release()
        return looks[-1]

    caller = Caller([], "run", still_wanted=still_wanted)

    assert caller.done() == "Your Claude plan changed while this waited. Try again."
    take_turn(PROGRAM).release()


def test_asking_again_on_the_thread_that_has_the_turn_fails_at_once(clock):
    held = take_turn(PROGRAM)

    # The clock never moves, so anything that waited would never return.
    with pytest.raises(PlanError, match="busy"):
        take_turn(PROGRAM, background=True)

    held.release()
    take_turn(PROGRAM).release()


def test_nobody_gets_a_turn_while_the_server_shuts_down():
    conversation.closing.set()

    with pytest.raises(PlanError, match="busy"):
        take_turn(PROGRAM)
