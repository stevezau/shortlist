"""The order `main._shutdown_services` stops things in."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from shortlist.server import main
from shortlist.server.services import jobs


def test_runs_are_told_to_stop_before_anything_is_waited_on(monkeypatch):
    """A run that is not told at once keeps delivering while the listener and the jobs wind down."""
    calls: list[str] = []

    async def stop_jobs(state) -> None:
        calls.append("jobs")

    async def stop_runs() -> None:
        calls.append("runs")

    class Stream:
        def stop(self) -> None:
            calls.append("stream")

        async def shutdown(self) -> None:
            calls.append("stream closed")

    class NewAccounts:
        async def stop(self) -> None:
            calls.append("new accounts")

    class Feed:
        async def stop(self) -> None:
            calls.append("watchlist feed")

    monkeypatch.setattr(jobs, "shutdown_background", stop_jobs)
    runs = SimpleNamespace(request_stop=lambda: calls.append("request_stop"), shutdown=stop_runs)
    app = SimpleNamespace(state=SimpleNamespace(run_service=runs))
    bus = SimpleNamespace(close=lambda: calls.append("bus"))
    engine = SimpleNamespace(dispose=lambda: calls.append("disposed"))

    asyncio.run(main._shutdown_services(app, bus, None, Stream(), None, None, engine, [NewAccounts(), Feed()]))

    assert calls == [
        "request_stop",
        "bus",
        "stream",
        "new accounts",
        "watchlist feed",
        "stream closed",
        "jobs",
        "runs",
        "disposed",
    ]
