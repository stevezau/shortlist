"""One conversation's tools, offered to a plan's program over MCP.

The program runs its own loop and calls tools when it wants them. Each call waits here until whoever runs the
conversation has answered it, so Shortlist's own loop stays in charge of what a tool does.
"""

from __future__ import annotations

import asyncio
import secrets
import socket
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from dataclasses import dataclass, field

import uvicorn
from mcp.server.lowlevel import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool, ToolAnnotations

from shortlist.engine.curator.base import ToolCall, ToolResult, ToolSpec

#: What the program calls this server, and so the prefix of every tool's name there.
NAME = "shortlist"


@dataclass(frozen=True)
class WaitingCall:
    """A tool the program called. It waits until ``answer`` is set."""

    call: ToolCall
    answer: Future[ToolResult] = field(default_factory=Future)


class ToolServer:
    """Listens on this machine only, at an address with a secret in it, until ``close``."""

    def __init__(self, tools: Sequence[ToolSpec], on_call: Callable[[WaitingCall], None]):
        offered = [
            # Read-only, so that a program may make several calls at once. None of them changes anything by itself.
            Tool(
                name=t.name,
                description=t.description,
                input_schema=t.schema,
                annotations=ToolAnnotations(read_only_hint=True),
            )
            for t in tools
        ]

        async def list_tools(_context, _params) -> ListToolsResult:
            return ListToolsResult(tools=offered)

        async def call_tool(_context, params) -> CallToolResult:
            waiting = WaitingCall(ToolCall(secrets.token_hex(8), params.name, dict(params.arguments or {})))
            on_call(waiting)
            result = await asyncio.wrap_future(waiting.answer)
            return CallToolResult(content=[TextContent(type="text", text=result.text)], is_error=result.is_error)

        path = f"/{secrets.token_urlsafe(32)}"
        app = Server(NAME, on_list_tools=list_tools, on_call_tool=call_tool).streamable_http_app(
            streamable_http_path=path, stateless_http=True
        )
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._socket.getsockname()[1]}{path}"
        # No access log: the address is the secret. No log config: uvicorn's would replace the app's own.
        self._server = uvicorn.Server(
            uvicorn.Config(app, log_config=None, access_log=False, log_level="error", timeout_graceful_shutdown=1)
        )
        threading.Thread(
            target=self._server.run, kwargs={"sockets": [self._socket]}, name="plan-tools", daemon=True
        ).start()

    def close(self) -> None:
        self._server.should_exit = True
