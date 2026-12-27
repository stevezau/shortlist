"""Every server function that opens a Plex connection must have decided about trailer libraries.

A client whose `trailer_library_keys` is not set reads a trailer library as an ordinary one, so its stand-ins count
as titles the server holds. Nothing fails when it is forgotten, so a new caller is listed here on purpose.
"""

from __future__ import annotations

import ast
from pathlib import Path

SERVER = Path(__file__).parents[3] / "shortlist" / "server"
OPENS_ONE = {"PlexClient", "saved_plex_client"}

#: These set `trailer_library_keys` on the client they open.
MARKS = {
    "services/runs/context_builder.py:ContextBuilder._connect",
    "services/settings/connection_choices.py:read_libraries.read",
}
#: These never ask what a library holds.
READS_NO_TITLES = {
    "api/picks.py:_plex_client": "artwork by rating key",
    "api/support.py:drift": "our own collections",
    "api/support.py:health": "whether Plex answers, and its libraries",
    "api/support.py:libraries": "the libraries themselves",
    "api/support.py:_listed_sections": "the libraries themselves",
    "api/support.py:surfaces": "our own collections",
    "api/system.py:owned_collections_audit.read": "our own collections",
    "assistant/adapters/row.py:RowAdapter.gather": "library keys and types",
    "services/people/privacy_status.py:existing_row_labels": "our own collections",
    "services/runs/context_builder.py:ContextBuilder.build._pms_for_user": "collections, for the privacy check",
    "services/settings/connection_checks.py:probe_read_only_connection": "the connection test",
    "services/settings/connection_choices.py:saved_plex_client": "opened for its callers, each listed here",
    "services/settings/connection_choices.py:read_library_anchor_choices.read": "one library's shelf",
    "services/setup/linked_server.py:read_machine_id": "the server's id",
    "services/setup/server_replace.py:_refuse_a_server_still_holding_rows": "our own collections",
    "services/setup/server_replace.py:_read_new_server": "the new server's libraries and trailer folders",
    "services/setup/probe.py:run_capability_probe": "the setup wizard, before any trailer row can exist",
    "services/setup/workflow.py:read_setup_libraries": "the setup wizard, before any trailer row can exist",
}


def _opens_plex(function: ast.AST) -> bool:
    """Whether the function itself calls one of `OPENS_ONE`, leaving out the functions defined inside it."""
    waiting = list(ast.iter_child_nodes(function))
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in OPENS_ONE:
            return True
        waiting += ast.iter_child_nodes(node)
    return False


def _functions(tree: ast.AST, within: tuple[str, ...] = ()):
    """Every function with its full name, such as ``RowAdapter.gather``."""
    for node in ast.iter_child_nodes(tree):
        named = isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)
        path = (*within, node.name) if named else within
        if named and not isinstance(node, ast.ClassDef):
            yield ".".join(path), node
        yield from _functions(node, path)


def test_every_plex_client_marks_trailer_libraries_or_reads_no_titles():
    openers = {}
    for path in SERVER.rglob("*.py"):
        source = path.read_text()
        for name, node in _functions(ast.parse(source)):
            if _opens_plex(node):
                openers[f"{path.relative_to(SERVER)}:{name}"] = ast.get_source_segment(source, node) or ""

    assert set(openers) == MARKS | set(READS_NO_TITLES)
    assert all(".trailer_library_keys = " in openers[name] for name in MARKS)
