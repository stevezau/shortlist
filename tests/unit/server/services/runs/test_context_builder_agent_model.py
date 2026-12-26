"""Which model `curator_kwargs` hands out: AI agent rows may have their own, everything else keeps the main one."""

from __future__ import annotations

from contextlib import nullcontext

import pytest

from shortlist.server.services.runs.context_builder import curator_kwargs


@pytest.mark.parametrize(
    ("agent_model", "agent", "expected"),
    [("", False, "main"), ("", True, "main"), ("agent", False, "main"), ("agent", True, "agent")],
)
@pytest.mark.parametrize("guard", [None, lambda _call: nullcontext()])
def test_only_an_agent_caller_gets_the_agent_model(agent_model, agent, expected, guard):
    saved = {
        "curator.provider": "openai_compatible",
        "curator.model": "main",
        "curator.agent_model": agent_model,
        "curator.openai_base_url": "http://llama:8080/v1",
    }

    assert curator_kwargs(saved.get, call_guard=guard, agent=agent)["model"] == expected


@pytest.mark.parametrize(
    ("provider", "agent", "expected"),
    [("anthropic", True, "claude-haiku-5-5"), ("anthropic", False, None), ("openai", True, None)],
)
def test_with_no_model_chosen_only_claude_agent_rows_get_one_of_their_own(provider, agent, expected):
    assert curator_kwargs({"curator.provider": provider}.get, agent=agent).get("model") == expected
