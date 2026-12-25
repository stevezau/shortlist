"""What the tool error guard reports as a refusal, what it lets crash, and what it logs."""

import json

import pytest
from loguru import logger
from mcp.server.mcpserver.exceptions import ToolError

from shortlist.server.assistant.contracts import ToolResult
from shortlist.server.assistant.tools import _guard


@pytest.fixture
def log():
    lines: list[str] = []
    sink = logger.add(lines.append, level="INFO")
    yield lines
    logger.remove(sink)


def test_a_refusal_is_logged_with_its_type_and_raise_site_but_not_its_words(log):
    def shortlist_refusing_tool():
        raise ValueError("Private sibling row")

    with pytest.raises(ToolError, match="invalid_selection"):
        _guard(shortlist_refusing_tool)()

    [line] = log
    assert "shortlist_refusing_tool" in line
    assert "ValueError" in line
    assert "test_assistant_tools_errors.py:" in line
    assert "Private sibling row" not in line


@pytest.mark.parametrize(
    "fault",
    [lambda: json.loads("<html>"), lambda: ToolResult(summary=None)],
    ids=["a-service-answering-in-html", "a-malformed-tool-result"],
)
def test_a_server_fault_is_not_reported_as_a_bad_selection(fault):
    with pytest.raises(ValueError) as raised:
        _guard(fault)()

    assert not isinstance(raised.value, ToolError)
