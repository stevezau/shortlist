"""One way for a test to run an ASGI app on a loopback port in a daemon thread."""

from __future__ import annotations

import socket
import threading
import time

import httpx
import uvicorn


class UvicornThread(threading.Thread):
    """An ASGI app served from a daemon thread on a socket this object already owns.

    The socket is bound in ``__init__`` and handed to uvicorn, so the port is known (and reserved) before
    the server starts: a caller can put ``url`` into the app's own settings first.

    Args:
        app: The ASGI application.
        port: A specific loopback port to bind; 0 picks a free one.
        sock: An already-bound socket to serve on instead (``port`` is then ignored).
        log_level: uvicorn's log level.
        access_log: Whether uvicorn logs each request.
    """

    def __init__(
        self,
        app,
        port: int = 0,
        *,
        sock: socket.socket | None = None,
        log_level: str = "warning",
        access_log: bool = True,
    ) -> None:
        super().__init__(daemon=True)
        if sock is None:
            sock = socket.socket()
            sock.bind(("127.0.0.1", port))
        # A socket handed to uvicorn is not given TCP_NODELAY the way asyncio's own listeners are, and accepted
        # sockets inherit it. Without it every keep-alive request waits ~40 ms on Nagle + delayed ACK.
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock
        self.port = int(sock.getsockname()[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self.server = uvicorn.Server(uvicorn.Config(app, log_level=log_level, access_log=access_log))

    def run(self) -> None:
        self.server.run(sockets=[self._sock])

    def start(self, timeout_s: float = 15) -> UvicornThread:  # type: ignore[override]
        """Start serving and block until uvicorn reports it is accepting connections.

        Raises:
            RuntimeError: The server exited, or was not ready within ``timeout_s``. It has been told to exit and
                its socket is closed, because a fixture that raises before its ``yield`` runs no teardown.
        """
        super().start()
        deadline = time.monotonic() + timeout_s
        while not self.server.started:
            exited = not self.is_alive()
            if exited or time.monotonic() > deadline:
                # Not stop(): its own error would replace this one.
                self._shut_down(join_s=1)
                reason = "exited before it was ready" if exited else f"did not start within {timeout_s}s"
                raise RuntimeError(f"uvicorn on port {self.port} {reason}")
            time.sleep(0.01)
        return self

    def wait_until_up(self, path: str, timeout_s: float = 20) -> None:
        """Block until ``GET path`` answers; for a server whose readiness is a real endpoint."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                httpx.get(f"{self.url}{path}", timeout=1)
                return
            except httpx.HTTPError:
                time.sleep(0.05)
        raise AssertionError(f"loopback server on port {self.port} did not become ready")

    def stop(self, timeout_s: float = 10) -> None:
        """Ask the server to exit and wait for it.

        Raises:
            RuntimeError: The thread is still running after ``timeout_s``. The socket is closed either way.
        """
        self._shut_down(join_s=timeout_s)
        if self.is_alive():
            raise RuntimeError(f"uvicorn on port {self.port} did not stop within {timeout_s}s")

    def _shut_down(self, join_s: float) -> None:
        self.server.should_exit = True
        if self.is_alive():
            self.join(timeout=join_s)
        self._sock.close()
