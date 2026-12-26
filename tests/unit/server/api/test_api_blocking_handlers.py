"""Handlers that write to the database must not do it on the event loop.

A write waits up to SQLite's busy timeout for the lock, and on the loop that stalls every request and
stream. A handler with nothing to await is a plain `def`; one that awaits puts its session block in a nested
function run by `asyncio.to_thread`.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[4] / "shortlist" / "server"
SOURCES = (*SERVER.glob("api/*.py"), *SERVER.glob("assistant/**/*.py"))
MODULES = tuple(sorted(str(path.relative_to(SERVER).with_suffix("")) for path in SOURCES))
#: What takes SQLite's write lock: inside a session block, or in a call that opens its own session.
WRITES = ("commit()", "BEGIN IMMEDIATE", "_audit(", "add_audit(", "store.set(", "SettingsStore(session).set(")
WRITING_CALLS = ("enqueue",)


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
        if isinstance(node, ast.Call) and ast.unparse(node.func).rsplit(".", 1)[-1] in WRITING_CALLS:
            return True
    return False


def _functions(module: str) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    """Every function in the module, the assistant's nested tool handlers included."""
    tree = ast.parse((SERVER / f"{module}.py").read_text())
    return [node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]


def test_the_detector_flags_a_function_that_commits_in_a_session_block():
    """Without this, a detector that stopped matching would report no offenders in every module."""
    source = """
async def handler(request):
    with request.app.state.sessions() as session:
        session.commit()
"""

    assert _writes_itself(ast.parse(source).body[0])


@pytest.fixture(scope="module")
def shared_writers() -> set[str]:
    """Plain functions that write and are called by name from another module."""
    return {n.name for m in MODULES for n in _functions(m) if isinstance(n, ast.FunctionDef) and _writes_itself(n)}


@pytest.mark.parametrize("module", MODULES)
def test_no_async_function_writes_to_the_database_on_the_event_loop(module, shared_writers):
    functions = _functions(module)
    imported = {
        alias.asname or alias.name
        for node in ast.walk(ast.parse((SERVER / f"{module}.py").read_text()))
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    # A plain helper that writes is as blocking as the block itself when a coroutine calls it directly.
    writers = {node.name for node in functions if isinstance(node, ast.FunctionDef) and _writes_itself(node)}
    writers |= imported & shared_writers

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
