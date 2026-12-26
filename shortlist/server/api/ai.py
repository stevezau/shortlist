"""AI helpers for the editor: show exactly what AI web search would send (#138)."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from shortlist.engine.curator import provider_configured, supports_native_web_search
from shortlist.engine.curator.base import builtin_guidance, builtin_template, web_system_prompt
from shortlist.engine.models import RowSpec
from shortlist.engine.picking.candidates import EXTERNAL_SEARCH_MODES, LLM_WEB_K
from shortlist.engine.picking.web_guidance import MAX_INSTRUCTIONS_CHARS, AiInstructions, resolve_guidance
from shortlist.engine.rows.settings import wide_taste_applies
from shortlist.server.auth import require_owner
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.rows.models import AiInstructionsIn
from shortlist.server.settings_store import DEFAULTS, SettingsStore

router = APIRouter(prefix="/ai", tags=["ai"], dependencies=[Depends(require_owner)])


class WebPromptPreviewIn(StrictRequestModel):
    """What to preview: a row's instructions, Recent releases, history counts and watch budget, and/or unsaved
    server-wide text; any may be omitted."""

    ai_instructions: AiInstructionsIn | None = None
    # Unsaved server-wide text from the Settings editor; None = the saved setting.
    server_text: str | None = Field(default=None, max_length=MAX_INSTRUCTIONS_CHARS)
    # The row's Recent releases; None = the server's setting.
    recency: float | None = Field(default=None, ge=-1.0, le=1.0)
    # The row's history mix and "Recent watches to match"; None = the server's setting.
    favourite_count: int | None = Field(default=None, ge=0, le=10)
    older_count: int | None = Field(default=None, ge=0, le=10)
    max_seeds: int | None = Field(default=None, ge=1, le=100)


class WebPromptPreviewOut(PassthroughModel):
    """The prompt AI web search would send, the built-in wording, and whether instructions do anything."""

    backend: str
    system: str
    builtin_guidance: str
    # The same passage with `{count}`, `{year}` and `{last_year}` unfilled: what "Write your own" starts from.
    builtin_template: str
    inert: bool
    # The person's favourites and older watches are sent too, and the built-in wording speaks of their history.
    wide: bool


@router.post("/web-prompt-preview", response_model=WebPromptPreviewOut)
def web_prompt_preview(body: WebPromptPreviewIn, request: Request) -> dict:
    """The system prompt AI web search sends with these instructions. Reads settings; writes nothing."""
    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        backend = store.get("llm_web.search_provider") or DEFAULTS["llm_web.search_provider"]
        saved_text = store.get("llm_web.instructions") or ""
        provider = store.get("curator.provider")
        saved_recency = float(store.get("recommendations.recency") or 0.0)
        favourites = int(store.get("recommendations.favourite_count"))
        older = int(store.get("recommendations.older_count"))
        max_seeds = int(store.get("recommendations.max_seeds") or DEFAULTS["recommendations.max_seeds"])
    server_text = body.server_text if body.server_text is not None else saved_text
    row = AiInstructions.from_stored(body.ai_instructions.model_dump()) if body.ai_instructions else None
    year = datetime.now(UTC).year
    # As a run resolves it (`RowPolicy.effective_guidance`): only the provider's own search names release years.
    recency = body.recency if body.recency is not None else saved_recency
    recency = None if backend in EXTERNAL_SEARCH_MODES else recency
    guidance = resolve_guidance(row, server_text, recency=recency)
    lean = resolve_guidance(None, "", recency=recency).lean
    # Decided as a run decides it, for a per-person row that uses AI web search.
    wide = wide_taste_applies(
        RowSpec(slug="", name_template="", size=0, candidate_sources=["llm_web"], max_seeds=body.max_seeds),
        favourite_count=favourites if body.favourite_count is None else body.favourite_count,
        older_count=older if body.older_count is None else body.older_count,
        default_sources=[],
        default_max_seeds=max_seeds,
    )
    return {
        "backend": backend,
        "system": web_system_prompt(backend, k=LLM_WEB_K, year=year, guidance=guidance, wide=wide),
        "builtin_guidance": builtin_guidance(backend, k=LLM_WEB_K, year=year, lean=lean, wide=wide),
        "builtin_template": builtin_template(backend, lean=lean),
        # With no AI provider, Exa uses its own titles as found (candidates.py `_titles_as_proposals`) and
        # native/SearXNG AI web search does not run, so instructions do nothing on any backend. Native search
        # also needs a provider with its own search tool; any other backend is native (`_web_search_capable`).
        "inert": not provider_configured(provider)
        or (backend not in EXTERNAL_SEARCH_MODES and not supports_native_web_search(provider)),
        "wide": wide,
    }
