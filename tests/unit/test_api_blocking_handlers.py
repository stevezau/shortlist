"""Handlers that write to the database must not do it on the event loop.

A write waits up to SQLite's busy timeout for the lock, and on the loop that stalls every request and
stream. A handler with nothing to await is a plain `def`; one that awaits puts its session block in a nested
function run by `asyncio.to_thread`.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

API = Path(__file__).resolve().parents[2] / "shortlist" / "server" / "api"
#: The routers held to the rule.
MODULES = ("notifications", "runs", "schedule", "setup", "sso", "support", "users")
#: Calls inside a session block that take SQLite's write lock.
WRITES = ("commit", "BEGIN IMMEDIATE", "_audit(", "add_audit(", ".set(")


#: Still on the loop: `test_shared_row_watches.py` awaits it against an in-memory database, which a worker
#: thread cannot see.
EXEMPT = {"remove_departed_user"}


def _is_route(node: ast.AsyncFunctionDef) -> bool:
    return any(
        isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and getattr(d.func.value, "id", "") == "router"
        for d in node.decorator_list
    )


def _session_blocks_on_the_loop(node: ast.AST):
    """Every `with ...sessions()` block the coroutine runs itself, skipping nested functions."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.Lambda)):
            continue
        if isinstance(child, ast.With) and any("sessions()" in ast.unparse(i.context_expr) for i in child.items):
            yield child
        yield from _session_blocks_on_the_loop(child)


@pytest.mark.parametrize("module", MODULES)
def test_no_async_route_writes_to_the_database_on_the_event_loop(module):
    tree = ast.parse((API / f"{module}.py").read_text())

    offenders = [
        node.name
        for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and _is_route(node)
        if node.name not in EXEMPT
        for block in _session_blocks_on_the_loop(node)
        if any(write in ast.unparse(block).replace("'", "") for write in WRITES)
    ]

    assert offenders == []


@pytest.mark.parametrize(
    "path",
    [
        "/api/notifications",
        "/api/notifications/dismiss",
        "/api/runs/{run_id}",
        "/api/users/{user_id}/blocked-seeds",
    ],
)
def test_handlers_that_can_block_run_in_a_worker_thread(path, tmp_path, monkeypatch):
    """The notifications poll can fetch GitHub, and these others read or write under SQLite's lock."""
    import inspect

    from fastapi.routing import APIRoute

    from shortlist.server.api import notifications, runs, users

    routes = [
        route
        for module in (notifications, runs, users)
        for route in module.router.routes
        if isinstance(route, APIRoute) and f"/api{route.path}" == path
    ]

    assert routes
    assert not [r.name for r in routes if inspect.iscoroutinefunction(r.endpoint) and "DELETE" not in r.methods]


def test_the_version_check_runs_in_a_worker_thread():
    """It can fetch GitHub. Its router nests under the exported one, so the route walk above does not see it."""
    import inspect

    from shortlist.server.api import system

    assert not inspect.iscoroutinefunction(system.version)
