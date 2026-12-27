"""An `async def` route that never awaits does all its work on the event loop, so every other request waits for it.

FastAPI runs a plain `def` route in a worker thread. On a large database the Rows list, written as `async def`, held up
the whole app for as long as its queries took.
"""

from __future__ import annotations

import ast
from pathlib import Path

API = Path(__file__).parents[3] / "shortlist" / "server" / "api"

#: Returns an async generator, which has to be made on the loop. It reads nothing itself.
_ALLOWED = {"events.py::stream"}


def _is_route(node: ast.AST) -> bool:
    return isinstance(node, ast.AsyncFunctionDef) and any("router." in ast.unparse(d) for d in node.decorator_list)


def _waits(node: ast.AST) -> bool:
    return any(isinstance(inner, ast.Await | ast.AsyncFor | ast.AsyncWith) for inner in ast.walk(node))


def test_every_async_route_awaits_something():
    routes = [(path, node) for path in API.glob("*.py") for node in ast.parse(path.read_text()).body if _is_route(node)]
    assert len(routes) > 50

    never_wait = {f"{path.name}::{node.name}" for path, node in routes if not _waits(node)}

    assert never_wait - _ALLOWED == set(), "make these plain `def`, so they run in a worker thread"
