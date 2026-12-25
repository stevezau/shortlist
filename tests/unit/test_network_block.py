"""The suite's network block (tests/conftest.py): a connection that looks up no name is refused too.

192.0.2.1 is TEST-NET-1 (RFC 5737), so nothing can answer it even with the block gone.
"""

from __future__ import annotations

import asyncio
import errno
import socket

import httpx
import pytest

OUTSIDE = "192.0.2.1"


@pytest.mark.parametrize(
    ("family", "host"),
    [(socket.AF_INET, OUTSIDE), (socket.AF_INET6, "2001:db8::1"), (socket.AF_INET, "nas.example")],
)
def test_a_socket_cannot_connect_outside_this_machine(family: int, host: str) -> None:
    with socket.socket(family) as sock:
        sock.settimeout(1)
        with pytest.raises(ConnectionRefusedError, match=r"tests/conftest\.py"):
            sock.connect((host, 80))
        assert sock.connect_ex((host, 80)) == errno.ECONNREFUSED


def test_a_sync_client_given_an_ip_address_is_refused() -> None:
    with pytest.raises(httpx.ConnectError, match=r"tests/conftest\.py"):
        httpx.get(f"http://{OUTSIDE}/", timeout=1)


def test_an_async_client_given_an_ip_address_is_refused() -> None:
    """asyncio resolves no name for an IP address, so the name-lookup block never saw this one."""

    async def fetch() -> None:
        async with httpx.AsyncClient(timeout=1) as client:
            await client.get(f"http://{OUTSIDE}/")

    with pytest.raises(httpx.ConnectError):
        asyncio.run(fetch())


def test_loopback_stays_open() -> None:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen()
        with socket.socket() as client:
            client.connect(server.getsockname())


def test_a_unix_socket_is_left_alone(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    path = "s"  # relative: an AF_UNIX path holds only about 100 characters
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path)
        server.listen()
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(path)
