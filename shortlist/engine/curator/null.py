"""Heuristic mode — the app is fully functional with zero LLM keys."""

from __future__ import annotations

from collections.abc import Sequence

from shortlist.engine.curator.base import AgentTurn, Conversation, CuratorError, ToolSpec
from shortlist.engine.models import UserProfile
from shortlist.engine.picking.taste import TastePrompt
from shortlist.engine.picking.web_guidance import Guidance


class NullCurator:
    name = "none"
    model = ""
    supports_native_web_search = False  # not an LLM at all — it has no search tool to offer
    # There is no model to ask, so callers must not spend a search and then throw the answer away.
    can_complete = False
    supports_tools = False
    ping_is_status = False
    stopped = ""
    last_tokens = 0  # no LLM call, so callers can read this uniformly without a getattr fallback
    last_output_tokens = 0

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        """No model to call.

        Returns "" so the SearXNG and native paths degrade to nothing, which is correct for both:
        raw snippets need reading, and native search IS the model. The Exa path never asks — it
        checks `can_complete` and uses Exa's own extracted titles instead.
        """
        return ""

    def converse(
        self, system: str, conversation: Conversation, tools: Sequence[ToolSpec], *, max_tokens: int = 8000
    ) -> AgentTurn:
        """No model to hold a conversation with.

        Raises:
            CuratorError: always.
        """
        raise CuratorError("NoProvider")

    def recommend_web(
        self,
        profile: UserProfile,
        seeds: list,
        k: int,
        *,
        guidance: Guidance | None = None,
        taste: TastePrompt | None = None,
    ) -> list[dict]:
        """No model, so no web search."""
        return []

    def ping(self) -> str:
        """No model to reach."""
        return ""

    def list_models(self) -> list[str]:
        """No provider, so no models."""
        return []
