"""Google curator — web-search title discovery via Gemini's Google Search grounding tool."""

from __future__ import annotations

from collections.abc import Sequence

from loguru import logger

from shortlist.engine.curator.base import (
    AgentTurn,
    Conversation,
    Stop,
    ThreadLocalTokenCounts,
    ToolCall,
    ToolSpec,
    UserText,
    build_web_prompt,
    call_failed,
    parse_web_titles,
)
from shortlist.engine.models import UserProfile
from shortlist.engine.picking.taste import TastePrompt
from shortlist.engine.picking.web_guidance import Guidance
from shortlist.engine.provider_calls import (
    PROVIDER_MAX_RETRIES,
    ProviderCall,
    ProviderCallGuard,
    ProviderCallRefused,
    provider_call,
)

# An ALIAS, not a pinned model, and that is the whole point. This was `gemini-2.5-flash` until it
# started answering `404 NOT_FOUND: This model is no longer available to new users` — so every new
# install choosing Google got a 404 on its first run, with nothing in the UI saying why. A pinned
# model id is a dated bug waiting for Google's retirement schedule; `gemini-flash-latest` is
# maintained by Google and cannot rot the same way. (`gemini-2.5-flash-lite` is equally dead.)
DEFAULT_MODEL = "gemini-flash-latest"

# The provider's own API. A bounded run is pinned to it, and the server names it as the destination to approve.
BASE_URL = "https://generativelanguage.googleapis.com"

# Gemini's schema dialect is NOT JSON Schema: a union type like {"type": ["integer", "null"]} is
# rejected by google-genai's own validator before the request is even sent. Single type, plus
# `nullable`. Structured output does combine with grounding on Gemini 3 (docs say so and a live run
# raised no error), so this is sent alongside the search tool rather than instead of it.
_TITLES_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "titles": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "year": {"type": "integer", "nullable": True},
                    "media": {"type": "string", "enum": ["movie", "show"]},
                },
                "required": ["title", "media"],
            },
        }
    },
    "required": ["titles"],
}

# Marks a call id made up here, for a call Gemini sent without one, so it is not sent back as the provider's.
_LOCAL_CALL_ID = "local-call-"

# A turn that thinks and then writes several tool calls outlasts the 60s the single calls get.
_AGENT_TIMEOUT_MS = 180_000

_REFUSED_FINISHES = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "LANGUAGE",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "IMAGE_PROHIBITED_CONTENT",
        "IMAGE_RECITATION",
    }
)


class GoogleCurator(ThreadLocalTokenCounts):
    name = "google"
    supports_native_web_search = True  # Gemini's Google Search grounding tool (see recommend_web)
    can_complete = True
    supports_tools = True
    ping_is_status = False

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        timeout: float = 60.0,
        max_retries: int = PROVIDER_MAX_RETRIES,
        base_url: str | None = None,
        follow_redirects: bool = True,
        call_guard: ProviderCallGuard | None = None,
    ):
        try:
            from google import genai
        except ImportError as e:
            raise ImportError("Google provider needs `pip install shortlist[google]`") from e
        if call_guard is not None and base_url is None:
            base_url = BASE_URL
        # google-genai's HttpOptions.timeout is in MILLISECONDS; without this the constructor's
        # timeout was silently dropped, so a stalled Gemini call was bounded only by the SDK default.
        #
        # `retry_options` does what the Anthropic and OpenAI SDKs do for us
        # (`PROVIDER_MAX_RETRIES`): a 429 or a 5xx is a blip, not an answer, so
        # it is retried with exponential backoff rather than losing the call. Without it this was the
        # one provider with no retry at all — the SDK default does not cover rate limits.
        self._client = genai.Client(
            api_key=api_key,
            **({"vertexai": False} if base_url is not None else {}),
            http_options={
                **({"base_url": base_url} if base_url is not None else {}),
                **(
                    {"client_args": {"follow_redirects": False}, "async_client_args": {"follow_redirects": False}}
                    if call_guard is not None or not follow_redirects
                    else {}
                ),
                "timeout": int(timeout * 1000),
                "retry_options": {
                    # TWO attempts by default. google-genai retries httpx timeouts UNCONDITIONALLY, regardless
                    # of `http_status_codes`, so every extra attempt multiplies the wall clock the
                    # `timeout` above exists to bound — and `recommend_web` can call this twice when
                    # a model rejects the schema. Three made a stalled call ~368s per person.
                    "attempts": 1 if call_guard is not None else max_retries + 1,
                    "initial_delay": 1.0,
                    "max_delay": 30.0,
                    "exp_base": 2.0,
                    "jitter": 1.0,
                    "http_status_codes": [429, 500, 502, 503, 504],
                },
            },
        )
        self._call_guard = call_guard
        self._destination = (base_url or BASE_URL).rstrip("/")
        self._model = model
        # Whether this model takes a response schema alongside grounding. Gemini 3 does; 2.5 does not.
        # The owner picks the model, so this is learned from the first call and then remembered — a
        # 2.5 user would otherwise pay a rejected request before every single run, seen only at DEBUG.
        self._schema_supported = True

    @property
    def model(self) -> str:
        return self._model

    def ping(self) -> str:
        r = self._client.models.generate_content(model=self._model, contents="Reply with the single word: ready")
        return r.text or ""

    def list_models(self) -> list[str]:
        """Gemini model ids that support content generation, for the setup picker. Names come back
        prefixed ('models/gemini-2.5-flash'); strip it so the id matches what the SDK is called with."""
        out: list[str] = []
        for m in self._client.models.list():
            actions = getattr(m, "supported_actions", None) or []
            if actions and "generateContent" not in actions:
                continue
            name = (getattr(m, "name", "") or "").removeprefix("models/")
            if name:
                out.append(name)
        return sorted(out)

    def recommend_web(
        self,
        profile: UserProfile,
        seeds: list,
        k: int,
        *,
        guidance: Guidance | None = None,
        taste: TastePrompt | None = None,
    ) -> list[dict]:
        """Propose up to k titles via Gemini's Google Search grounding tool (the ``llm_web`` source).

        **Gemini does not actually search for this task — but its answers are still good.**
        Measured against the live API: the tool is attached and
        `grounding_metadata.web_search_queries` comes back empty. Not a reporting artefact — a
        control question that cannot be answered from memory ("shows that premiered in 2026") made
        the same client issue three real queries and cite its sources. Nor can it be forced: an
        explicit "you MUST search", a retrieval-shaped prompt, and `tool_config` with `mode="ANY"`
        all left it at zero searches (and `mode="ANY"` returned an empty response after 47s, so it
        must never be sent).

        The conclusion originally drawn from that was wrong, and is corrected here. Under the old
        prompt Gemini returned 0 of 12 titles from 2025 or later, which read as staleness. Under the
        year-anchored prompt (see ``base._WEB``) it returns **12 of 12 from 2024 or later**,
        overlapping the titles the searching control found. Its training data is simply recent
        enough. So this logs at INFO, not WARNING: the one real cost is that it cannot refresh
        itself as its cutoff recedes, where Claude and GPT can.

        ``guidance`` is the row's AI instructions (#138); None sends the built-in prompt. ``taste`` is the
        history text (#152); only a wide one changes the prompt.

        Raises:
            CuratorError: the provider call failed.
        """
        self._record_tokens()
        system, user = build_web_prompt(profile, seeds, k, guidance=guidance, taste=taste)
        try:
            r = self._grounded_call(system, user, with_schema=self._schema_supported)
        except ProviderCallRefused:
            raise
        except Exception as e:  # google-genai raises provider-specific exceptions
            if self._call_guard is not None:
                logger.warning("llm_web (google) failed ({})", type(e).__name__)
                raise call_failed(e) from None
            # Type only, never the message — the google-genai error text carries the API key.
            # Already schema-less, or the failure says nothing about the schema: dropping it cannot help.
            if not self._schema_supported or _says_nothing_about_schema(e):
                logger.warning("llm_web (google) failed ({})", type(e).__name__)
                raise call_failed(e) from None
            logger.debug("llm_web (google) structured attempt failed ({}); retrying plain", type(e).__name__)
            try:
                r = self._grounded_call(system, user, with_schema=False)
            except Exception as retry_error:
                logger.warning("llm_web (google) failed ({})", type(retry_error).__name__)
                raise call_failed(retry_error) from None
            # Gemini 3 takes a schema alongside grounding; 2.5 does not. Only a reply without it shows the
            # schema was the fault, and the owner picks the model, so that is then remembered.
            self._schema_supported = False
        usage = getattr(r, "usage_metadata", None)
        self._record_tokens(getattr(usage, "total_token_count", 0) or 0, _output_tokens(usage))
        if not _searched(r):
            # INFO, not WARNING, and not "these titles are stale". Re-measured 2026-09-03 under
            # the year-anchored prompt: Gemini still issues no search queries for this task, but the
            # titles it returns from memory were 12 of 12 from 2024 or later, and matched what the
            # searching control found. The behaviour is real, but it does not make the titles stale.
            # What remains true is that it cannot self-correct as its cutoff recedes.
            logger.info(
                "llm_web (google): Gemini answered from its own knowledge rather than searching. Its "
                "picks are current today, but unlike Claude and GPT it will not refresh them by "
                "searching — so they age with the model. Exa, SearXNG or Keenable always reads live articles."
            )
        return parse_web_titles(r.text or "", k)

    def _grounded_call(self, system: str, user: str, *, with_schema: bool):
        """One generate_content call with Google Search grounding, optionally under a response schema.

        Dropping the schema — never the grounding — is the fallback: the tolerant parser copes
        without a schema, whereas losing the tool would leave the source with nothing to search.
        """
        from google.genai import types

        config: dict = {
            "system_instruction": system,
            "tools": [types.Tool(google_search=types.GoogleSearch())],
        }
        guard = self._call_guard
        if with_schema:
            config["response_mime_type"] = "application/json"
            config["response_schema"] = _TITLES_SCHEMA
        with provider_call(
            guard,
            ProviderCall(
                kind="native_search",
                provider=self.name,
                destination=self._destination,
                model=self._model,
            ),
        ):
            return self._client.models.generate_content(
                model=self._model, contents=user, config=types.GenerateContentConfig(**config)
            )

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        """Plain completion (no tools) — the external-search ``llm_web`` path (see base.complete)."""
        self._record_tokens()
        config: dict = {"system_instruction": system}
        guard = self._call_guard
        if max_tokens is not None:
            config["max_output_tokens"] = max_tokens
        try:
            with provider_call(
                guard,
                ProviderCall(
                    kind="completion",
                    provider=self.name,
                    destination=self._destination,
                    model=self._model,
                    output_tokens=max_tokens,
                ),
            ):
                r = self._client.models.generate_content(model=self._model, contents=user, config=config)
        except ProviderCallRefused:
            raise
        except Exception as e:
            # Type only — the google-genai error text carries the API key (`?key=AIza…`).
            logger.warning("complete (google) failed ({})", type(e).__name__)
            raise call_failed(e) from None
        usage = getattr(r, "usage_metadata", None)
        self._record_tokens(getattr(usage, "total_token_count", 0) or 0, _output_tokens(usage))
        return r.text or ""

    def converse(
        self, system: str, conversation: Conversation, tools: Sequence[ToolSpec], *, max_tokens: int = 8000
    ) -> AgentTurn:
        """One turn of a tool-using conversation (see base.converse)."""
        from google.genai import types

        self._record_tokens()
        config: dict = {
            "system_instruction": system,
            "max_output_tokens": max_tokens,
            # The timeout alone: the client's retry settings still apply.
            "http_options": types.HttpOptions(timeout=_AGENT_TIMEOUT_MS),
            # Off: the caller runs the tools, under its own limits.
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        }
        if tools:
            declarations = [
                types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.schema)
                for t in tools
            ]
            config["tools"] = [types.Tool(function_declarations=declarations)]
        contents = _contents(conversation)
        try:
            with provider_call(
                self._call_guard,
                ProviderCall(
                    kind="agent_turn",
                    provider=self.name,
                    destination=self._destination,
                    model=self._model,
                    output_tokens=max_tokens,
                ),
            ):
                r = self._client.models.generate_content(
                    model=self._model, contents=contents, config=types.GenerateContentConfig(**config)
                )
        except ProviderCallRefused:
            raise
        except Exception as e:
            # Type only — the google-genai error text carries the API key.
            logger.warning("converse (google) failed ({})", type(e).__name__)
            raise call_failed(e) from None
        usage = getattr(r, "usage_metadata", None)
        self._record_tokens(getattr(usage, "total_token_count", 0) or 0, _output_tokens(usage))
        return _turn(r)


def _contents(conversation: Conversation) -> list:
    """The conversation as Gemini contents. An earlier reply goes back whole, thought signatures included."""
    from google.genai import types

    contents: list = []
    for entry in conversation:
        if isinstance(entry, AgentTurn):
            contents.append(entry.raw)
        elif isinstance(entry, UserText):
            contents.append(types.Content(role="user", parts=[types.Part(text=entry.text)]))
        else:
            parts = [
                types.Part(
                    function_response=types.FunctionResponse(
                        id=None if r.call_id.startswith(_LOCAL_CALL_ID) else r.call_id,
                        name=r.name,
                        response={"error" if r.is_error else "output": r.text},
                    )
                )
                for r in entry
            ]
            contents.append(types.Content(role="user", parts=parts))
    return contents


def _turn(response) -> AgentTurn:
    from google.genai import types

    candidates = response.candidates or []
    if not candidates:
        blocked = getattr(response.prompt_feedback, "block_reason", None)
        logger.warning("converse (google): no reply (blocked: {})", getattr(blocked, "name", "no"))
        stop: Stop = "refused" if blocked else "empty"
        return AgentTurn(text="", calls=(), stop=stop, raw=types.Content(role="model", parts=[]))
    content = candidates[0].content or types.Content(role="model", parts=[])
    parts = content.parts or []
    text = "".join(p.text for p in parts if p.text and not p.thought)
    calls: list[ToolCall] = []
    for index, call in enumerate(p.function_call for p in parts if p.function_call):
        call_id = call.id or f"{_LOCAL_CALL_ID}{index}"
        arguments = {} if call.args is None else call.args
        if isinstance(arguments, dict):
            calls.append(ToolCall(call_id, call.name or "", arguments))
        else:
            calls.append(ToolCall(call_id, call.name or "", None, "The arguments were not a JSON object."))
    finish = getattr(candidates[0].finish_reason, "name", "")
    if finish in _REFUSED_FINISHES:
        stop = "refused"
    elif finish == "MAX_TOKENS":
        stop = "cut_off"
    elif finish == "STOP" and calls:
        stop = "tools"
    elif finish == "STOP" and text:
        stop = "done"
    else:
        logger.warning("converse (google): nothing usable in a reply that finished with {}", finish or "no reason")
        stop = "empty"
    if calls and stop != "tools":
        logger.warning("converse (google): dropped {} tool call(s) from a {} reply", len(calls), stop)
        calls = []
    return AgentTurn(text=text, calls=tuple(calls), stop=stop, raw=content)


def _says_nothing_about_schema(error: Exception) -> bool:
    """True for a timeout, a dropped connection, a 429, a 5xx, a refused key or an unknown model.

    google-genai raises httpx's own errors for the first two and has retried a 429 or 5xx already.
    Reading one as a rejected schema repeated the whole grounded call without it (#198, the same fault as
    the OpenAI curator's).
    """
    import httpx
    from google.genai import errors

    if isinstance(error, (httpx.TransportError, errors.ServerError)):
        return True
    return isinstance(error, errors.ClientError) and error.code in (401, 403, 404, 429)


def _output_tokens(usage: object) -> int:
    """The billed-as-output share of a Gemini call: the reply plus any thinking tokens, which Google
    bills at the output rate but reports in a count of their own."""
    return (getattr(usage, "candidates_token_count", 0) or 0) + (getattr(usage, "thoughts_token_count", 0) or 0)


def _searched(response: object) -> bool:
    """Whether Gemini actually ran a Google Search for this response.

    ``grounding_metadata.web_search_queries`` carries the queries it issued, and is populated only
    when a search really ran — verified by a control that DID search (a live news question) against
    the recommendation calls that did not. Everything is read defensively: an SDK that stops
    populating the field would otherwise turn every run into a false warning.
    """
    candidates = getattr(response, "candidates", None) or []
    if not candidates:
        return False
    metadata = getattr(candidates[0], "grounding_metadata", None)
    return bool(getattr(metadata, "web_search_queries", None))
