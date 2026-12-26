"""Every server module that opens a Plex connection must have decided about trailer libraries.

A client whose `trailer_library_keys` is not set reads a trailer library as an ordinary one, so its stand-ins count
as titles the server holds. Nothing fails when it is forgotten, so a new caller is listed here on purpose.
"""

from __future__ import annotations

import ast
from pathlib import Path

SERVER = Path(__file__).parents[3] / "shortlist" / "server"

#: These set `trailer_library_keys` on the client they build.
MARKS = {"services/runs/context_builder.py", "services/settings/connection_choices.py"}
#: These never ask what a library holds.
READS_NO_TITLES = {
    "api/picks.py": "artwork by rating key",
    "assistant/adapters/row.py": "library keys and types",
    "services/settings/connection_checks.py": "the connection test",
    "services/setup/linked_server.py": "the server's id",
    "services/setup/probe.py": "the setup wizard, before any trailer row can exist",
    "services/setup/workflow.py": "the setup wizard, before any trailer row can exist",
}


def _calls_plex_client(tree: ast.AST) -> bool:
    return any(
        isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "PlexClient"
        for node in ast.walk(tree)
    )


def test_every_plex_client_marks_trailer_libraries_or_reads_no_titles():
    sources = {str(path.relative_to(SERVER)): path.read_text() for path in SERVER.rglob("*.py")}
    builders = {name for name, source in sources.items() if _calls_plex_client(ast.parse(source))}

    assert builders == MARKS | set(READS_NO_TITLES)
    assert all(".trailer_library_keys = " in sources[name] for name in MARKS)
