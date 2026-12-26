"""The faked AI provider behind an AI agent row in the browser tests and the screenshots."""

from __future__ import annotations

import re

from shortlist.engine.curator.base import AgentTurn, ToolCall

PROMPT = "The best rated films we own, for a quiet weekend"
NAME = "Quiet weekend"
REASON = "One of the best rated here"


class FakeAgent:
    """The AI provider: one look-up, then a row of eight films from what came back."""

    name = "anthropic"
    can_complete = True
    supports_tools = True
    last_tokens = 1200

    def __init__(self) -> None:
        self.first_messages: list[str] = []

    def converse(self, system, conversation, tools, *, max_tokens: int = 8000) -> AgentTurn:
        if len(conversation) == 1:
            self.first_messages.append(conversation[0].text)
            call = ToolCall("call-1", "search_library", {"words": "", "kind": "movie"})
        else:
            ids = re.findall(r"^(m\d+) \|", conversation[-1][0].text, re.MULTILINE)
            call = ToolCall(
                "call-2",
                "build_row",
                {
                    "name": NAME,
                    "idea": "Films that reward an unhurried evening.",
                    "titles": [{"id": identifier, "reason": REASON} for identifier in ids[:8]],
                },
            )
        return AgentTurn(text="", calls=(call,), stop="tools", raw=None)
