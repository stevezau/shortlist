"""Which AI providers search the web themselves is a flag on each curator class, repeated by hand in three lists."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from shortlist.engine.curator.anthropic import AnthropicCurator
from shortlist.engine.curator.google import GoogleCurator
from shortlist.engine.curator.openai import OpenAICurator
from shortlist.engine.curator.openai_compatible import OpenAICompatibleCurator
from shortlist.server.api.ai import _NATIVE_SEARCH_PROVIDERS

WEB_SRC = Path(__file__).resolve().parents[2] / "web" / "src"

NATIVE = {
    provider
    for provider, curator in {
        "anthropic": AnthropicCurator,
        "openai": OpenAICurator,
        "openai_compatible": OpenAICompatibleCurator,
        "google": GoogleCurator,
    }.items()
    if curator.supports_native_web_search
}


def _web_list(file: str, name: str) -> set[str]:
    source = (WEB_SRC / file).read_text(encoding="utf-8")
    values = re.search(rf"^(?:export )?const {name} = \[(.*?)\];", source, re.MULTILINE | re.DOTALL)
    assert values, f"{name} is not in {file} any more"
    return set(re.findall(r'"([^"]+)"', values.group(1)))


@pytest.mark.parametrize(
    ("file", "name"),
    [
        ("lib/sources.ts", "NATIVE_WEB_SEARCH_PROVIDERS"),
        ("components/settings/connections-section.tsx", "CAN_SEARCH_ALONE"),
    ],
)
def test_the_web_app_lists_the_providers_the_engine_can_search_with(file: str, name: str) -> None:
    assert _web_list(file, name) == NATIVE


def test_the_prompt_preview_lists_the_providers_the_engine_can_search_with() -> None:
    assert set(_NATIVE_SEARCH_PROVIDERS) == NATIVE
