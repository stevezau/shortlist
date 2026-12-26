"""A stream the bus stopped feeding ends, so its browser reconnects."""

from __future__ import annotations

import asyncio

from shortlist.server.services.sse import EventBus


def test_an_overflowed_stream_sends_what_was_queued_and_then_ends_without_close():
    async def scenario():
        bus = EventBus(max_queue=1)
        stream = bus.stream()
        await stream.__anext__()  # hello
        bus.publish("run.progress", {"n": 1})
        bus.publish("run.progress", {"n": 2})  # queue full: dropped from publishing

        async def drain():
            return [frame async for frame in stream]

        assert await asyncio.wait_for(drain(), timeout=1) == ['event: run.progress\ndata: {"n": 1}\n\n']

    asyncio.run(scenario())
