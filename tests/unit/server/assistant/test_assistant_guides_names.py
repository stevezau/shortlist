"""Assistants follow the guides literally, so every option and tool they name has to exist."""

import asyncio
import re
from types import SimpleNamespace

from mcp.server.mcpserver import MCPServer

from shortlist.server.assistant.guides import GUIDES, SERVER_INSTRUCTIONS
from shortlist.server.assistant.tools import register_tools
from shortlist.server.catalogs.templates import ROW_INPUT_DEFAULTS

#: Named by the guides and found in a tool's result, not in its input.
RESULT_FIELDS = {
    "affected_row_ids",
    "blocked_by",
    "future_scope",
    "missing_permission",
    "no_picks",
    "pick_count",
    "privacy_warnings",
    "reason_code",
    "selected_row_ids",
    "up_next",
}


def _input_names(schema: object) -> set[str]:
    """Every property and listed choice in a tool's input schema."""
    if isinstance(schema, list):
        return {name for item in schema for name in _input_names(item)}
    if not isinstance(schema, dict):
        return set()
    names = set(schema.get("properties", {})) | {choice for choice in schema.get("enum", []) if isinstance(choice, str)}
    return names | {name for value in schema.values() for name in _input_names(value)}


def test_every_name_in_the_guides_is_a_tool_an_input_or_a_known_result_field():
    server = MCPServer("guides")
    register_tools(server, SimpleNamespace(sessions=None, secrets=None))
    tools = asyncio.run(server.list_tools())
    # A row plan takes its settings as a free-form `values` object, so its names are not in the schema.
    known = (
        RESULT_FIELDS
        | set(ROW_INPUT_DEFAULTS)
        | {"ai_paused"}
        | {tool.name for tool in tools}
        | {tool.name.removeprefix("shortlist_") for tool in tools}
    )
    known |= {name for tool in tools for name in _input_names(tool.input_schema)}
    text = " ".join([SERVER_INSTRUCTIONS, *(step for guide in GUIDES.values() for step in guide["steps"])])

    assert set(re.findall(r"\b[a-z]+(?:_[a-z0-9]+)+\b", text)) - known == set()
