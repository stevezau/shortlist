"""LLM curators behind one protocol. Providers are lazy-imported so extras stay optional."""

from __future__ import annotations

from shortlist.engine.curator.base import Curator
from shortlist.engine.curator.null import NullCurator

__all__ = ["Curator", "NullCurator", "make_curator", "provider_configured", "supports_native_web_search"]


def provider_configured(value: object) -> bool:
    """Whether a ``curator.provider`` value names an AI provider. None, "", "none" and "null" mean none is set."""
    return str(value or "").strip().lower() not in ("", "none", "null")


def _curator_class(provider: str) -> type:
    """The curator class behind a provider name, imported lazily so no other provider's module loads.

    Raises:
        ValueError: Unknown provider name.
    """
    if not provider_configured(provider):
        return NullCurator
    name = provider.lower()
    if name == "anthropic":
        from shortlist.engine.curator.anthropic import AnthropicCurator

        return AnthropicCurator
    if name == "openai":
        from shortlist.engine.curator.openai import OpenAICurator

        return OpenAICurator
    # "ollama" is the pre-merge name for the same thing — kept so an instance configured before the
    # merge keeps working without the owner having to touch their settings.
    if name in ("openai_compatible", "openai-compatible", "local", "ollama"):
        from shortlist.engine.curator.openai_compatible import OpenAICompatibleCurator

        return OpenAICompatibleCurator
    if name == "google":
        from shortlist.engine.curator.google import GoogleCurator

        return GoogleCurator
    raise ValueError(f"unknown curator provider {provider!r}")


def supports_native_web_search(provider: str | None) -> bool:
    """Whether this provider has its own web-search tool. False for no provider and for a name we don't know."""
    try:
        return _curator_class(provider or "").supports_native_web_search
    except ValueError:
        return False


def make_curator(provider: str, **kwargs) -> Curator:
    """Build a curator by provider name: anthropic | openai | openai_compatible | google | none.

    Raises:
        ValueError: Unknown provider name.
        ImportError: Provider SDK extra not installed (message names the extra).
    """
    cls = _curator_class(provider)
    return cls() if cls is NullCurator else cls(**kwargs)
