"""The counter behind every sliding-window limit."""

from __future__ import annotations

from shortlist.server import rate_limit


def test_it_never_holds_more_hits_than_its_limit():
    window = rate_limit.SlidingWindow(3, 60)

    for _ in range(50):
        window.record()

    assert len(window) == 3


def test_try_record_counts_only_what_it_lets_in_and_recovers_after_the_window(monkeypatch):
    clock = {"now": 1000.0}
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock["now"])
    window = rate_limit.SlidingWindow(2, 60)

    assert [window.try_record() for _ in range(3)] == [True, True, False]
    clock["now"] += 61

    assert window.try_record()
    assert len(window) == 1
