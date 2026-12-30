"""AI settings to test before they are saved."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from fastapi import HTTPException

from shortlist.server.services.settings.validation import check_settings_change, reject_blocked_urls
from shortlist.server.settings_store import REDACTED_PLACEHOLDER, SettingsStore

_KEYS = frozenset(
    {
        "curator.provider",
        "curator.model",
        "curator.agent_model",
        "curator.api_key",
        "curator.openai_base_url",
    }
)
_PROVIDERS = ("anthropic", "openai", "google", "openai_compatible")


class TrialSettings:
    """``get`` answers only what was typed. Nothing saved is filled in, so a saved key can reach no other provider
    or address."""

    state = None

    def __init__(self, values: Mapping[str, object]):
        self._values = dict(values)

    def get(self, key: str, default: Any = None) -> Any:
        return self._values.get(key) or default or ""


def trial_settings(state, values: Mapping[str, object]) -> TrialSettings:
    """The unsaved values, checked as saving them would be.

    Raises:
        HTTPException: 422 for another key, a provider with nothing to try, or a key that is redacted or missing.
    """
    if other := sorted(set(values) - _KEYS):
        raise HTTPException(status_code=422, detail=f"Only the AI settings can be tested this way, not {other}.")
    if values.get("curator.api_key") == REDACTED_PLACEHOLDER:
        raise HTTPException(status_code=422, detail="Paste the key again to test it.")
    with state.sessions() as session:
        checked = check_settings_change(SettingsStore(session, state.secrets), values)
    reject_blocked_urls(checked)
    provider = checked.get("curator.provider")
    if provider not in _PROVIDERS:
        raise HTTPException(status_code=422, detail="Choose Claude, OpenAI, Gemini or your own server to test.")
    if provider == "openai_compatible":
        if not str(checked.get("curator.openai_base_url") or "").strip():
            raise HTTPException(status_code=422, detail="Enter the server URL to test it.")
    elif not str(checked.get("curator.api_key") or "").strip():
        raise HTTPException(status_code=422, detail="Paste the key to test it.")
    return TrialSettings(checked)
