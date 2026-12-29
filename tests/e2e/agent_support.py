"""The faked AI provider behind an AI agent row and ideas for rows, in the browser tests and the screenshots."""

from __future__ import annotations

import re

from shortlist.engine.curator.base import AgentTurn, ToolCall

PROMPT = "The best rated films we own, for a quiet weekend"
NAME = "Quiet weekend"
REASON = "One of the best rated here"


IDEA_NAME = "Unhurried Films"


def _ideas(ids: list[str]) -> list[dict]:
    shared = {"why": "Some of your best films are waiting.", "facts": ["f1"], "titles": ids, "kind": "film"}
    return [
        shared | {"name": IDEA_NAME, "for": "everyone", "how": PROMPT},
        shared | {"name": "This Century", "for": "each person", "how": "Newer films.", "year_from": 1950},
        shared | {"name": "More Like It", "for": "everyone", "how": "Films like the first ones."},
    ]


class FakeAgent:
    """The AI provider: one look-up, then a row of eight films from what came back, or three ideas for rows."""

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
            if any(tool.name == "suggest_rows" for tool in tools):
                call = ToolCall("call-2", "suggest_rows", {"ideas": _ideas(ids[:8])})
                return AgentTurn(text="", calls=(call,), stop="tools", raw=None)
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
