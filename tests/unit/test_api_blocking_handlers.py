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
MODULES = tuple(sorted(path.stem for path in API.glob("*.py")))
#: What takes SQLite's write lock: inside a session block, or in a job enqueue, which opens its own session.
WRITES = ("commit()", "BEGIN IMMEDIATE", "_audit(", "add_audit(", "store.set(", "SettingsStore(session).set(")


def _runs_here(node: ast.AST):
    """Every node the function runs itself, skipping the functions and lambdas it only defines or hands on."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        yield child
        yield from _runs_here(child)


def _writes_itself(function: ast.AST) -> bool:
    for node in _runs_here(function):
        session_block = isinstance(node, ast.With) and any(
            "sessions()" in ast.unparse(item.context_expr) for item in node.items
        )
        if session_block and any(write in ast.unparse(node).replace("'", "") for write in WRITES):
            return True
        if isinstance(node, ast.Call) and ast.unparse(node.func).rsplit(".", 1)[-1] == "enqueue":
            return True
    return False


@pytest.mark.parametrize("module", MODULES)
def test_no_async_function_writes_to_the_database_on_the_event_loop(module):
    tree = ast.parse((API / f"{module}.py").read_text())
    functions = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
    # A plain helper that writes is as blocking as the block itself when a coroutine calls it directly.
    writers = {node.name for node in functions if isinstance(node, ast.FunctionDef) and _writes_itself(node)}

    offenders = [
        node.name
        for node in functions
        if isinstance(node, ast.AsyncFunctionDef)
        if _writes_itself(node)
        or any(isinstance(n, ast.Call) and getattr(n.func, "id", "") in writers for n in _runs_here(node))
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
