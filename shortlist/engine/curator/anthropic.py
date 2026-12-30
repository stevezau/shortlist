"""Anthropic curator — web-search title discovery via Claude's web_search server tool."""

from __future__ import annotations

from collections.abc import Sequence

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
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
    provider_call,
)

# A cheap tier is plenty for a web-search title lookup.
#
# The UNDATED alias, deliberately, and it must stay that way. `gemini-2.5-flash` was pinned here's
# sibling until Google retired it and every fresh Google install 404'd on its first run with nothing
# in the UI saying why; a dated Anthropic id is the same bug on a different retirement schedule.
# Probed live (2026-09-03): `claude-haiku-4-5` answers 200, and Anthropic's own /v1/models listing
# now carries undated ids for everything newer than this generation — `claude-haiku-4-5-20251001`
# was the OLDEST id still listed, so it is the next one to go.
#
# Must match `defaultModel` for "anthropic" in web/src/lib/providers.ts — the wizard WRITES its copy
# into `curator.model`, so a disagreement means two different defaults depending on how you set up.
# Pinned by tests/unit/engine/curator/test_curator_defaults.py.
DEFAULT_MODEL = "claude-haiku-4-5"

# The provider's own API. A bounded run is pinned to it, and the server names it as the destination to approve.
BASE_URL = "https://api.anthropic.com"

# A turn that thinks and then writes several tool calls outlasts the 60s the single calls get.
_AGENT_TIMEOUT_S = 180.0

# `pause_turn` pauses a server tool; none is sent here, so there is nothing to resume.
_STOPS: dict[str, Stop] = {
    "tool_use": "tools",
    "end_turn": "done",
    "stop_sequence": "done",
    "pause_turn": "done",
    "refusal": "refused",
    "max_tokens": "cut_off",
    "model_context_window_exceeded": "cut_off",
}


class AnthropicCurator(ThreadLocalTokenCounts):
    name = "anthropic"
    supports_native_web_search = True  # Claude's web_search server tool (see recommend_web)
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
            import anthropic
        except ImportError as e:
            raise ImportError("Anthropic provider needs `pip install shortlist[anthropic]`") from e
        if call_guard is not None and base_url is None:
            base_url = BASE_URL
        self._client = anthropic.Anthropic(
            api_key=api_key,
            timeout=timeout,
            max_retries=0 if call_guard is not None else max_retries,
            base_url=base_url,
            **(
                {"http_client": anthropic.DefaultHttpxClient(follow_redirects=False)}
                if call_guard is not None or not follow_redirects
                else {}
            ),
        )
        self._call_guard = call_guard
        self._destination = (base_url or BASE_URL).rstrip("/")
        self._model = model

    @property
    def model(self) -> str:
        return self._model

    def ping(self) -> str:
        response = self._client.messages.create(
            model=self._model,
            max_tokens=32,
            messages=[{"role": "user", "content": "Reply with the single word: ready"}],
        )
        return next((b.text for b in response.content if b.type == "text"), "")

    def list_models(self) -> list[str]:
        """Model ids this key can use, newest first — populates the setup model picker."""
        return [m.id for m in self._client.models.list(limit=100).data]

    def recommend_web(
        self,
        profile: UserProfile,
        seeds: list,
        k: int,
        *,
        guidance: Guidance | None = None,
        taste: TastePrompt | None = None,
    ) -> list[dict]:
        """Propose up to k titles to watch next via Claude's web-search tool (the ``llm_web`` source).

        Returns ``[{title, year, media}]`` for the caller to resolve against TMDB.

        ``guidance`` is the row's AI instructions (#138); None sends the built-in prompt. ``taste`` is the
        history text (#152); only a wide one changes the prompt.

        Raises:
            CuratorError: the provider call failed.
        """
        import anthropic

        self._record_tokens()
        system, user = build_web_prompt(profile, seeds, k, guidance=guidance, taste=taste)
        guard = self._call_guard
        output_tokens = 2048
        tool_uses = 5
        try:
            with provider_call(
                guard,
                ProviderCall(
                    kind="native_search",
                    provider=self.name,
                    destination=self._destination,
                    model=self._model,
                    output_tokens=output_tokens,
                    native_tool_uses=tool_uses,
                ),
            ):
                response = self._client.messages.create(
                    model=self._model,
                    max_tokens=output_tokens,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                    # Five, not three, and the difference is the YEAR. Measured against the live API on
                    # five seeds: at max_uses=3 only 4 of 12 proposals carried a release year, at 5 it is
                    # 10-12 of 12, and the resolver needs the year to disambiguate. It costs ~$0.05 more
                    # per user per run ($0.055 → $0.106, five searches at $10/1k plus the tokens they
                    # bring). Ten searches buys one more year and doubles the bill again.
                    #
                    # The tool version stays at the original: `web_search_20260209` and `_20260318` add
                    # dynamic filtering, which needs Claude 4.6+ and 400s on our default haiku-4-5 unless
                    # you pass `allowed_callers: ["direct"]` — and with `direct` they produce byte-identical
                    # output at identical cost. Nothing to gain until the default model moves.
                    #
                    # No `allowed_domains` either: a whitelist of review sites is rejected outright with
                    # "The following domains are not accessible to our user agent: ['reddit.com',
                    # 'vulture.com']". `blocked_domains` and `user_location` both work and both changed
                    # nothing except the token bill.
                    tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": tool_uses}],
                )
        except anthropic.APIError as e:
            logger.warning("llm_web (anthropic): {}", describe_error(e))
            raise call_failed(e) from None
        usage = response.usage
        self._record_tokens(usage.input_tokens + usage.output_tokens, usage.output_tokens)
        # The model may emit several text blocks around its searches, so join them; the parser finds the list.
        text = "".join(b.text for b in response.content if b.type == "text")
        return parse_web_titles(text, k)

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        """Plain completion (no tools) — the external-search ``llm_web`` path (see base.complete)."""
        import anthropic

        self._record_tokens()
        guard = self._call_guard
        output_tokens = max_tokens or 2048
        try:
            with provider_call(
                guard,
                ProviderCall(
                    kind="completion",
                    provider=self.name,
                    destination=self._destination,
                    model=self._model,
                    output_tokens=output_tokens,
                ),
            ):
                response = self._client.messages.create(
                    model=self._model,
                    max_tokens=output_tokens,
                    system=system,
                    messages=[{"role": "user", "content": user}],
                )
        except anthropic.APIError as e:
            logger.warning("complete (anthropic): {}", describe_error(e))
            raise call_failed(e) from None
        usage = response.usage
        self._record_tokens(usage.input_tokens + usage.output_tokens, usage.output_tokens)
        return "".join(b.text for b in response.content if b.type == "text")

    def converse(
        self, system: str, conversation: Conversation, tools: Sequence[ToolSpec], *, max_tokens: int = 8000
    ) -> AgentTurn:
        """One turn of a tool-using conversation (see base.converse).

        No ``thinking`` or ``effort`` is sent: each model keeps its own default, and Haiku 4.5 takes neither.
        """
        import anthropic

        self._record_tokens()
        request: dict = {
            "model": self._model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": _messages(conversation),
        }
        if tools:
            request["tools"] = [{"name": t.name, "description": t.description, "input_schema": t.schema} for t in tools]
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
                response = self._client.with_options(timeout=_AGENT_TIMEOUT_S).messages.create(**request)
        except anthropic.AnthropicError as e:
            logger.warning("converse (anthropic) failed ({})", type(e).__name__)
            raise call_failed(e) from None
        usage = response.usage
        # With caching, `input_tokens` is only the part after the last cache breakpoint.
        read = usage.cache_read_input_tokens or 0
        written = usage.cache_creation_input_tokens or 0
        self._record_tokens(usage.input_tokens + read + written + usage.output_tokens, usage.output_tokens)
        return _turn(response)


def _messages(conversation: Conversation) -> list[dict]:
    """The conversation as Messages API messages, with a cache breakpoint on the last user block.

    Built fresh each turn, so moving the breakpoint never touches a stored entry.
    """
    messages: list[dict] = []
    for entry in conversation:
        if isinstance(entry, AgentTurn):
            # The reply's own blocks: a thinking block is rejected if anything about it changed.
            messages.append({"role": "assistant", "content": entry.raw})
        elif isinstance(entry, UserText):
            messages.append({"role": "user", "content": [{"type": "text", "text": entry.text}]})
        else:
            results = [
                {"type": "tool_result", "tool_use_id": r.call_id, "content": r.text, "is_error": r.is_error}
                for r in entry
            ]
            messages.append({"role": "user", "content": results})
    for message in reversed(messages):
        if message["role"] == "user":
            message["content"][-1]["cache_control"] = {"type": "ephemeral"}
            break
    return messages


def _turn(response) -> AgentTurn:
    text = "".join(b.text for b in response.content if b.type == "text")
    calls = tuple(
        ToolCall(b.id, b.name, b.input)
        if isinstance(b.input, dict)
        else ToolCall(b.id, b.name, None, "The arguments were not a JSON object.")
        for b in response.content
        if b.type == "tool_use"
    )
    stop = _STOPS.get(response.stop_reason or "", "empty")
    if response.stop_reason == "pause_turn":
        logger.warning("converse (anthropic): the model paused its turn; taking the reply as finished")
    if (stop == "tools" and not calls) or (stop == "done" and not text):
        stop = "empty"
    if calls and stop != "tools":
        logger.warning(
            "converse (anthropic): dropped {} tool call(s) from a reply that stopped with {}",
            len(calls),
            response.stop_reason,
        )
        calls = ()
    return AgentTurn(text=text, calls=calls, stop=stop, raw=response.content)
