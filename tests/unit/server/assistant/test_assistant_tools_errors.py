"""What the tool error guard reports as a refusal, what it lets crash, and what it logs."""

import json

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ValidationError, field_validator
from pydantic_core import PydanticCustomError

from shortlist.server.assistant.contracts import ToolResult
from shortlist.server.assistant.tools import _guard
from shortlist.server.services.rows.editing import EXPLORE_DEFAULTS, validate_explore, validate_pairing
from shortlist.server.services.rows.rule_error import RuleError
from tests.log_support import captured_messages


@pytest.fixture
def log():
    with captured_messages("INFO") as lines:
        yield lines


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


def _refusal_message(error: Exception) -> str:
    def shortlist_refusing_tool():
        raise error

    with pytest.raises(ToolError) as raised:
        _guard(shortlist_refusing_tool)()
    payload = json.loads(str(raised.value)[str(raised.value).index("{") :])
    assert payload["code"] == "invalid_selection"
    return payload["message"]


def test_a_row_rule_marked_safe_reaches_the_assistant_in_its_own_words():
    with pytest.raises(RuleError) as refused:
        validate_pairing(rewatch=False, unstarted_only=True, media="movie")

    assert _refusal_message(refused.value) == "unstarted_only applies to shows only."


def test_a_row_rule_about_another_row_is_answered_with_the_general_refusal(sessions):
    with sessions() as session, pytest.raises(RuleError) as refused:
        validate_explore(session, {**EXPLORE_DEFAULTS, "avoid_rows": ["private-sibling"]}, theme_id=1, own_slug="mine")

    assert "private-sibling" in refused.value.detail
    assert "private-sibling" not in _refusal_message(refused.value)


def test_a_refused_field_is_named_without_what_was_sent_or_a_validators_own_words():
    class Row(BaseModel):
        size: int
        name: str
        slug: str

        @field_validator("name")
        @classmethod
        def taken(cls, name):
            raise ValueError("Private sibling row has that name")

        @field_validator("slug")
        @classmethod
        def used(cls, slug):
            raise PydanticCustomError("slug_used", "Private sibling row has that slug")

    with pytest.raises(ValidationError) as refused:
        Row.model_validate({"size": "sent-secret", "name": "Mine", "slug": "mine"})
    message = _refusal_message(refused.value)

    assert message.startswith("Not accepted: size (Input should be a valid integer")
    assert ", name, slug. " in message
    assert "sent-secret" not in message and "sibling" not in message


@pytest.mark.parametrize(
    "fault",
    [lambda: json.loads("<html>"), lambda: ToolResult(summary=None)],
    ids=["a-service-answering-in-html", "a-malformed-tool-result"],
)
def test_a_server_fault_is_not_reported_as_a_bad_selection(fault):
    with pytest.raises(ValueError) as raised:
        _guard(fault)()

    assert not isinstance(raised.value, ToolError)
