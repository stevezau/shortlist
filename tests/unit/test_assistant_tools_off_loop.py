"""Assistant tools and token checks wait on locks and services, so none of it may run on the server's event loop."""

import asyncio
import threading
from contextlib import nullcontext
from unittest.mock import MagicMock

import pytest
from mcp.server.mcpserver import MCPServer

from shortlist.server.assistant import tools
from shortlist.server.assistant_auth.verifier import AssistantTokenVerifier
from shortlist.server.services import jobs


class _Policy:
    def current_grant(self, *_args):
        return MagicMock()


def _registered(monkeypatch, state) -> MCPServer:
    monkeypatch.setattr(tools, "resolve_mcp_principal", lambda _repository: MagicMock())
    monkeypatch.setattr(tools, "AuthGrantPolicy", _Policy)
    state.sessions = lambda: nullcontext(MagicMock())
    server = MCPServer("test")
    tools.register_tools(server, state)
    return server


def _blocks_until_the_loop_runs(served: threading.Event, result):
    def work(*_args, **_kwargs):
        assert served.wait(5), "the event loop did nothing while the tool was working"
        return result

    return work


async def _serve_something_else(served: threading.Event) -> None:
    await asyncio.sleep(0.05)
    served.set()


@pytest.mark.parametrize(
    ("tool", "arguments", "service"),
    [
        ("shortlist_apply_change", {"change_id": "chg_1", "idempotency_key": "key-12345"}, "apply"),
        ("shortlist_get_operation", {"operation_id": "op_1"}, "get_operation"),
    ],
)
def test_a_tool_waiting_on_a_lock_leaves_the_loop_serving(monkeypatch, tool, arguments, service):
    served = threading.Event()
    state = MagicMock()
    setattr(state.assistant_changes, service, _blocks_until_the_loop_runs(served, {"operation_id": "op_1"}))
    drained_on_a_loop = []
    monkeypatch.setattr(
        jobs, "drain_in_background", lambda *_args: drained_on_a_loop.append(asyncio.get_running_loop())
    )
    server = _registered(monkeypatch, state)

    async def scenario() -> None:
        await asyncio.gather(server.call_tool(tool, {"request": arguments}), _serve_something_else(served))

    asyncio.run(scenario())

    # The job drain creates a task, so it must still be started from the loop itself.
    assert len(drained_on_a_loop) == (1 if service == "apply" else 0)


def test_checking_a_token_leaves_the_loop_serving():
    served = threading.Event()
    oauth = MagicMock()
    oauth.verify_access_token = _blocks_until_the_loop_runs(served, None)
    oauth.repository.authenticate_local_credential.return_value = None

    async def scenario():
        return await asyncio.gather(AssistantTokenVerifier(oauth).verify_token("opaque"), _serve_something_else(served))

    token, _ = asyncio.run(scenario())

    assert token is None
