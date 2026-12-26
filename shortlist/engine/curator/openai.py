"""OpenAI curator — web-search title discovery via the Responses API web_search tool."""

from __future__ import annotations

import re
from collections.abc import Callable

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.curator.base import (
    CuratorError,
    ThreadLocalTokenCounts,
    build_web_prompt,
    parse_web_titles,
)
from shortlist.engine.models import UserProfile
from shortlist.engine.provider_calls import (
    PROVIDER_MAX_RETRIES,
    ProviderCall,
    ProviderCallControls,
    provider_call,
)
from shortlist.engine.taste import TastePrompt
from shortlist.engine.web_guidance import Guidance

# Must match `defaultModel` for "openai" in web/src/lib/providers.ts, which the wizard writes into
# `curator.model` — this constant only applies when that setting is blank. Pinned by
# tests/unit/test_curator_defaults.py, which fails if this and the SPA disagree (they once did, so
# clearing the Model field silently changed which model ran).
#
# `gpt-6-luna`, because OpenAI shuts gpt-4o-mini and gpt-4.1-mini down on 14 Jan 2027 and names it
# their replacement (a little cheaper: $0.10/$0.50 per 1M tokens against $0.15/$0.60). It is sent with
# a low reasoning effort (see `_SEARCH_EFFORT` and `_plain_effort`). The native path runs
# one call per person per row, roughly 92 a night on a 46-user server, so a model that reasons at its
# default effort would multiply cost and wall clock every night. The previous default was chosen on
# exactly that: gpt-4o-mini answered in 5.9s on 8k tokens where gpt-5-mini took 100s on 67k, for a
# slightly better answer.
#
# Measured 2026-12-06 (#198), 40 titles asked for: gpt-6-luna gave 40 in 10-21s on 14-27k tokens, where
# gpt-4o-mini gave 30-40 in 8-12s on 9k. 9-28 of luna's 40 were dated this year or last, against
# nearly all of gpt-4o-mini's, which dates a running series by its newest season. If AI rows come back
# thin or dated on OpenAI, measure against these numbers before changing the effort or the cap.
#
# Undated on purpose (see the note on the Anthropic default).
DEFAULT_MODEL = "gpt-6-luna"

# The provider's own API. A bounded run is pinned to it, and the server names it as the destination to approve.
BASE_URL = "https://api.openai.com/v1"

# The models that reason, on OpenAI itself: every gpt from version 5 on. Left at their default effort, `medium`,
# they are slow and pricey for a list of titles. The o-series, which also reasoned, was shut down in 2026.
_REASONING_GENERATION = re.compile(r"gpt-(?:[5-9]|\d{2,})(?:\.\d+)?(?:-|$)")

# The ones in it that are sent no effort: they don't take every level, and a bounded run never retries.
_SETS_ITS_OWN_EFFORT = re.compile(r"-(?:pro|chat|search)\b")

# The ones that accept effort "none", which suits a plain completion. The larger families answer it with a 400
# (OpenAI's reasoning guide names gpt-6 astra, gpt-6.1 sol, gpt-6.2 astra and gpt-6.2 sol), so any model not listed
# here gets "low", which they all take.
_TAKES_EFFORT_NONE = re.compile(r"gpt-(?:5\.\d+(?:-mini|-nano)?|\d+(?:\.\d+)?-(?:luna|terra))(?:-\d{4}-\d{2}-\d{2})?")

# Web search on a reasoning model runs at effort "low", never "none". At "none" the model searches in a
# loop (search, open a page, find in the page) and never stops to answer: gpt-6-luna made 24 search
# calls in 150s without writing a word, on 3 runs of 3, so every request ran into the 60s timeout
# (#198, measured 2026-12-06). At "low" it stopped by itself after 1-3 calls on 16 runs of 16, in 10-21s,
# for 150-470 reasoning tokens. Its default, "medium", also stops, but takes 31s on 41k tokens. OpenAI's
# reasoning guide describes "none" as for tasks without "multi-chained tool calls" and "low" as the
# level for search.
_SEARCH_EFFORT = "low"

# The backstop for the loop above: nothing else bounds what a search costs, and the web_search tool has
# no option that does. Past this many calls the API ignores the model's further attempts and it answers:
# seen on the eight models that reached a cap, of the ten that were sent one (gpt-4o-mini to
# gpt-6.2-astra, none refused it). Three is the most gpt-6-luna made by itself at "low", so it changes
# nothing on a normal night; it cut gpt-6-astra off once, which then answered in 31s.
_MAX_SEARCH_CALLS = 3

# Structured Outputs for the title list. `strict` requires every property to be listed in `required`
# and `additionalProperties: false` at each level, so `year` is nullable rather than optional.
# `parse_web_titles` still parses the result — it accepts the bare array or an object wrapping one,
# and stays the fallback for any model that rejects the format.
#
# Not measured here: gpt-4o. It returned 4 titles from 32k input tokens where gpt-4o-mini returned
# 12 from 8k, so if anyone reports a thin row on OpenAI, the model is the first thing to check.
_TITLES_FORMAT: dict = {
    "format": {
        "type": "json_schema",
        "name": "titles",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "titles": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "title": {"type": "string"},
                            "year": {"type": ["integer", "null"]},
                            "media": {"type": "string", "enum": ["movie", "show"]},
                        },
                        "required": ["title", "year", "media"],
                    },
                }
            },
            "required": ["titles"],
        },
    }
}


class OpenAICurator(ThreadLocalTokenCounts):
    name = "openai"
    supports_native_web_search = True  # Responses API web_search tool (see recommend_web)
    can_complete = True
    # A reasoning effort on a model that reasons: sent until a 400 names the parameter, then dropped for
    # the life of this curator (same idea as `_schema_supported`).
    _reasoning_supported = True

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        timeout: float = 60.0,
        base_url: str | None = None,
        max_retries: int = PROVIDER_MAX_RETRIES,
        follow_redirects: bool = True,
        provider_controls: ProviderCallControls | None = None,
    ):
        try:
            import openai
        except ImportError as e:
            raise ImportError("OpenAI provider needs `pip install shortlist[openai]`") from e
        if provider_controls is not None and base_url is None:
            base_url = BASE_URL
        # `base_url` points the same client at any server speaking the OpenAI API — llama.cpp,
        # LM Studio, vLLM, LocalAI, OpenRouter (issue #7). None keeps OpenAI's own endpoint.
        self._client = openai.OpenAI(
            api_key=api_key,
            timeout=timeout,
            max_retries=0 if provider_controls is not None else max_retries,
            base_url=base_url,
            **(
                {"http_client": openai.DefaultHttpxClient(follow_redirects=False)}
                if provider_controls is not None or not follow_redirects
                else {}
            ),
        )
        self._provider_controls = provider_controls
        self._destination = (base_url or BASE_URL).rstrip("/")
        self._model = model
        # Whether this model takes a response schema alongside web search. Measured true on
        # gpt-4o-mini and gpt-4.1-mini; assumed true until a call proves otherwise, then remembered
        # for the life of this curator so the failed attempt is paid once, not once per user per night.
        self._schema_supported = True

    def _reasoning_generation(self) -> bool:
        """A gpt of version 5 or later on OpenAI itself, not a compatible server serving a model of that name."""
        return self.name == "openai" and _REASONING_GENERATION.match(self._model) is not None

    def _reasons(self) -> bool:
        """Whether this model is sent a reasoning effort."""
        return self._reasoning_generation() and _SETS_ITS_OWN_EFFORT.search(self._model) is None

    def _plain_effort(self) -> dict:
        """The effort a plain completion sends, as a request field: the lowest the model takes.

        Empty for a model that does not reason, an OpenAI-compatible server, and a model that refused it before.
        """
        if not (self._reasons() and self._reasoning_supported):
            return {}
        return {"reasoning_effort": "none" if _TAKES_EFFORT_NONE.fullmatch(self._model) else _SEARCH_EFFORT}

    def _reasoning_rejected(self, error: Exception) -> bool:
        """True (and remembered) when a 400 rejects the reasoning parameter, so the caller retries without it.

        A 400 that merely mentions "reasoning" (a content-policy message, say) does not count: the
        text must name the parameter AND call it unsupported or invalid.
        """
        import openai

        if not isinstance(error, openai.BadRequestError):
            return False
        text = str(error).lower()
        names_parameter = any(name in text for name in ("reasoning.effort", "reasoning_effort", "'reasoning'"))
        says_rejected = any(word in text for word in ("unsupported", "not supported", "invalid value"))
        if not (names_parameter and says_rejected):
            return False
        logger.warning(
            "OpenAI rejected the reasoning effort for model {}; using the model's default effort, which costs more.",
            self._model,
        )
        self._reasoning_supported = False
        return True

    def _send_with_reasoning(self, create: Callable, kwargs: dict, key: str):
        """``create(**kwargs)``, sent once more without ``key`` when the model rejects the reasoning effort.

        Never on a bounded run: its budget counted one request.
        """
        import openai

        try:
            return create(**kwargs)
        except openai.OpenAIError as e:
            if key not in kwargs or self._provider_controls is not None or not self._reasoning_rejected(e):
                raise
            return create(**{name: value for name, value in kwargs.items() if name != key})

    def ping(self) -> str:
        """A cheap "does this key work" probe. The Settings card fires it automatically.

        `max_completion_tokens`, NOT `max_tokens`: Chat Completions rejects the latter outright on
        the gpt-5 and o-series families ("Unsupported parameter: 'max_tokens' is not supported with
        this model"), which turned a perfectly good key into "Connection failed" on those
        models. The budget is generous because a reasoning model spends
        it on reasoning first and would otherwise return an empty string, which reads as a failure
        too. Both spellings are accepted by the 4-series, so this is safe for every model.
        """
        kwargs: dict = {
            "model": self._model,
            "max_completion_tokens": 256,
            "messages": [{"role": "user", "content": "Reply with the single word: ready"}],
            **self._plain_effort(),
        }
        r = self._send_with_reasoning(self._client.chat.completions.create, kwargs, "reasoning_effort")
        return r.choices[0].message.content or ""

    def list_models(self) -> list[str]:
        """Chat-capable model ids for the setup picker. The account's model list also carries
        embeddings/tts/whisper/image models, so keep only the chat/reasoning families — falling back
        to the full list if that filter finds nothing (the free-text field still accepts anything)."""
        ids = sorted(m.id for m in self._client.models.list().data)
        chat = [m for m in ids if m.startswith(("gpt-", "chatgpt", "o1", "o3", "o4"))]
        return chat or ids

    def recommend_web(
        self,
        profile: UserProfile,
        seeds: list,
        k: int,
        *,
        guidance: Guidance | None = None,
        taste: TastePrompt | None = None,
    ) -> list[dict]:
        """Propose up to k titles to watch next via the Responses API web-search tool (``llm_web``).

        Returns ``[{title, year, media}]`` for the caller to resolve against TMDB.

        ``guidance`` is the row's AI instructions (#138); None sends the built-in prompt. ``taste`` is the
        history text (#152); only a wide one changes the prompt.

        Raises:
            CuratorError: the provider call failed.
        """
        import openai

        self._record_tokens()
        system, user = build_web_prompt(profile, seeds, k, guidance=guidance, taste=taste)
        try:
            r = self._web_search_call(system, user, with_schema=self._schema_supported)
        except openai.OpenAIError as e:
            if self._provider_controls is not None:
                logger.warning("llm_web (openai) failed ({})", type(e).__name__)
                raise CuratorError(type(e).__name__) from None
            # Already schema-less, or the failure says nothing about the schema: dropping it cannot help.
            if not self._schema_supported or self._says_nothing_about_schema(e):
                logger.warning("llm_web (openai): {}", describe_error(e))
                raise CuratorError(type(e).__name__) from None
            logger.debug("llm_web (openai) structured attempt failed ({}); retrying without a schema", type(e).__name__)
            try:
                r = self._web_search_call(system, user, with_schema=False)
            except openai.OpenAIError as retry_error:
                logger.warning("llm_web (openai): {}", describe_error(retry_error))
                raise CuratorError(type(retry_error).__name__) from None
            # Only a reply without the schema shows the schema was the fault: a request rejected for its own
            # content fails both ways. A model that rejects it does so every time, so it is remembered.
            self._schema_supported = False
        usage = getattr(r, "usage", None)
        # Responses API: `output_tokens` already includes any reasoning tokens.
        self._record_tokens(getattr(usage, "total_tokens", 0) or 0, getattr(usage, "output_tokens", 0) or 0)
        return parse_web_titles(getattr(r, "output_text", "") or "", k)

    @staticmethod
    def _says_nothing_about_schema(error: Exception) -> bool:
        """True for a timeout, a dropped connection, a 429, a 5xx, a refused key or an unknown model.

        The SDK has already retried the transient ones. Reading a timeout as a rejected schema repeated
        the whole request without it, searches and all: six requests and 360s (#198).
        """
        import openai

        return isinstance(
            error,
            (
                openai.APIConnectionError,
                openai.RateLimitError,
                openai.InternalServerError,
                openai.AuthenticationError,
                openai.PermissionDeniedError,
                openai.NotFoundError,
            ),
        )

    def _web_search_call(self, system: str, user: str, *, with_schema: bool):
        """One Responses API call with the web-search tool, optionally under a response schema.

        `search_context_size: high` scored best of the three sizes on a live run (12 of 12 resolvable
        titles against 10 at `low`), with identical input tokens and no price difference — web search
        is $10/1k calls on every model whatever the size. The gap is within run variance, so this is
        "free, so take it" rather than a proven win.

        `filters` is deliberately never sent: it 400s on gpt-4o-mini and gpt-4.1-mini ("Parameter
        'filters' not supported with model 'X'") and works only on the gpt-5 family. The owner
        picks the model, so sending it would break every setup that chose a 4-series one.

        Dropping the schema — never the search — is the fallback, because losing the schema costs
        tidy parsing (which `parse_web_titles` already handles) while losing the search costs the
        whole source.
        """
        kwargs: dict = {
            "model": self._model,
            "instructions": system,
            "input": user,
            "tools": [{"type": "web_search", "search_context_size": "high"}],
        }
        if with_schema:
            # Structured output DOES combine with web search here — measured on gpt-4o-mini and
            # gpt-4.1-mini, 12 of 12 resolvable both times, and it cut output tokens from ~300 to 212
            # because the model stops narrating around the JSON.
            kwargs["text"] = _TITLES_FORMAT
        if self._reasons() and self._reasoning_supported:
            kwargs["reasoning"] = {"effort": _SEARCH_EFFORT}
        controls = self._provider_controls
        if controls is not None:
            if controls.max_output_tokens is not None:
                kwargs["max_output_tokens"] = controls.max_output_tokens
            if controls.max_native_tool_uses is not None:
                kwargs["max_tool_calls"] = controls.max_native_tool_uses
        if self._reasoning_generation():
            # A run that brought its own search budget keeps it.
            kwargs.setdefault("max_tool_calls", _MAX_SEARCH_CALLS)
        with provider_call(
            controls,
            ProviderCall(
                kind="native_search",
                provider=self.name,
                destination=self._destination,
                model=self._model,
                output_tokens=kwargs.get("max_output_tokens"),
                native_tool_uses=kwargs.get("max_tool_calls"),
            ),
        ):
            return self._send_with_reasoning(self._client.responses.create, kwargs, "reasoning")

    def _send_model(self) -> str:
        """The model name to send on a request. Overridden by the compatible provider, which resolves
        a blank model against the local server's ``/models`` list."""
        return self._model

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        """Plain completion (no tools) — the external-search ``llm_web`` path (see base.complete)."""
        import openai

        self._record_tokens()
        kwargs: dict = self._plain_effort()
        controls = self._provider_controls
        if controls is not None:
            max_tokens = controls.output_limit(max_tokens)
        if max_tokens is not None:
            # `max_completion_tokens`, not `max_tokens`: the gpt-5 and o-series reject the latter (see ping).
            kwargs["max_completion_tokens"] = max_tokens
        try:
            model = self._send_model()
            with provider_call(
                controls,
                ProviderCall(
                    kind="completion",
                    provider=self.name,
                    destination=self._destination,
                    model=model,
                    output_tokens=max_tokens,
                ),
            ):
                messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
                r = self._send_with_reasoning(
                    self._client.chat.completions.create,
                    {"model": model, "messages": messages, **kwargs},
                    "reasoning_effort",
                )
        except openai.OpenAIError as e:
            logger.warning("complete (openai): {}", describe_error(e))
            raise CuratorError(type(e).__name__) from None
        usage = getattr(r, "usage", None)
        self._record_tokens(getattr(usage, "total_tokens", 0) or 0, getattr(usage, "completion_tokens", 0) or 0)
        return r.choices[0].message.content or ""
