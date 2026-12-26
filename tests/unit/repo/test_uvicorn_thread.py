"""`tests/uvicorn_thread.py` must not leave a thread or a socket behind when a server misbehaves."""

from __future__ import annotations

import asyncio
import threading

import pytest

from tests.uvicorn_thread import UvicornThread

# uvicorn ends a failed start-up by raising in its own thread, which is the situation under test.
pytestmark = pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")


def _app(*, startup: str = "ok", release: threading.Event | None = None, hold: str = ""):
    """A lifespan-only ASGI app. `startup="fail"` refuses to start; `hold` blocks that phase until `release`."""

    async def app(scope, receive, send):
        for phase in ("startup", "shutdown"):
            await receive()
            while hold == phase and not release.is_set():
                await asyncio.sleep(0.01)
            if phase == "startup" and startup == "fail":
                await send({"type": "lifespan.startup.failed", "message": "no"})
                return
            await send({"type": f"lifespan.{phase}.complete"})

    return app


def test_a_server_that_exits_during_start_up_says_so_and_closes_its_socket():
    server = UvicornThread(_app(startup="fail"), log_level="critical")

    with pytest.raises(RuntimeError, match="exited before it was ready"):
        server.start()

    assert server._sock.fileno() == -1
    assert not server.is_alive()


def test_a_server_that_is_too_slow_to_start_is_told_to_exit():
    release = threading.Event()
    server = UvicornThread(_app(release=release, hold="startup"), log_level="critical")

    try:
        with pytest.raises(RuntimeError, match="did not start within"):
            server.start(timeout_s=0.2)

        assert server.server.should_exit
        assert server._sock.fileno() == -1
    finally:
        release.set()
        server.join(timeout=10)
    assert not server.is_alive()


def test_a_server_that_will_not_stop_is_reported():
    release = threading.Event()
    server = UvicornThread(_app(release=release, hold="shutdown"), log_level="critical").start()

    try:
        with pytest.raises(RuntimeError, match="did not stop"):
            server.stop(timeout_s=0.2)

        assert server._sock.fileno() == -1
    finally:
        release.set()
        server.join(timeout=10)
    assert not server.is_alive()
