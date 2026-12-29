"""Any server that speaks the OpenAI API: Ollama, llama.cpp, LM Studio, vLLM, LocalAI, OpenRouter…

Issue #7 asked for llama.cpp specifically, but a llama.cpp-shaped provider would have been the wrong
shape — and so, it turned out, was a separate Ollama one. Every local runtime people ask about
implements the same OpenAI-compatible `/v1/chat/completions` and `/v1/models`, Ollama included. One
provider with a configurable base URL covers all of them, including the next one, instead of
accreting a class per runtime.

Ollama used to have its own provider here (native `/api/tags`, `/api/chat`). It was merged into this
one.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence
from urllib.parse import urlparse, urlunparse

import httpx
from loguru import logger

from shortlist.engine.curator.base import (
    AgentTurn,
    Conversation,
    Stop,
    ToolCall,
    ToolSpec,
    ToolsUnsupported,
    UserText,
    call_failed,
)
from shortlist.engine.curator.openai import OpenAICurator, parse_tool_call, result_text
from shortlist.engine.provider_calls import (
    PROVIDER_MAX_RETRIES,
    ProviderCall,
    ProviderCallGuard,
    ProviderCallRefused,
    provider_call,
)


def normalize_base_url(url: str) -> str:
    """Point a bare host at its OpenAI API root, so `http://localhost:11434` just works.

    Every runtime we target serves the API under a path (`/v1`, or OpenRouter's `/api/v1`), but
    people paste the address they know their server by — the one in the Ollama docs has no path at
    all. Appending `/v1` to a bare host removes the single most likely reason "it can't reach my
    server": a URL that is right in every respect except the bit nobody told them to add.

    A URL that already carries a path is left exactly as typed, so an unusual layout stays possible.
    """
    parsed = urlparse(url.strip().rstrip("/"))
    if parsed.scheme and parsed.netloc and parsed.path in ("", "/"):
        return urlunparse(parsed._replace(path="/v1"))
    return url.strip().rstrip("/")


# Substrings of model names that cannot serve /chat/completions. A stock `ollama pull` leaves
# several of these on a box, and they sort ahead of every chat model people actually run
# (`all-minilm`, `bge-m3` < `llama3.3`), so picking the alphabetically-first model would reliably
# pick one that fails at curate time — after the settings "Test" button has already passed.
_EMBEDDING_HINTS = ("embed", "bge-", "-minilm", "all-minilm", "nomic-", "e5-", "gte-", "rerank")


def _is_embedding_model(name: str) -> bool:
    lowered = name.lower()
    return any(hint in lowered for hint in _EMBEDDING_HINTS)


#: The largest AI web search prompt (40 results of 800 characters) plus its reply is about 10,000 tokens, so this is
#: both the window the owner is told to set and the one a smaller window is warned against.
_MIN_OLLAMA_CONTEXT = 16384
OLLAMA_CONTEXT_FIX = f"set OLLAMA_CONTEXT_LENGTH={_MIN_OLLAMA_CONTEXT} on the Ollama server"


def ollama_context_warning(base_url: str, model: str) -> str | None:
    """A warning when ``base_url`` is an Ollama whose loaded ``model`` has a too-small context window.

    Ollama's default window is 2-4k tokens and its OpenAI-compatible API cannot raise it per request,
    so an oversized prompt loses its START (the instructions) and the model answers in prose. Shapes
    recorded from Ollama 0.40.2 (`tests/fixtures/ollama_api_*.json`): `/api/version` answers
    ``{"version": ...}``; `/api/ps` lists LOADED models with their runtime ``context_length``
    (`/api/show` only carries the model's architectural maximum, which says nothing about the window).

    Returns None when the server is not Ollama, the model is not loaded, or anything fails: this only
    ever adds a line to the Test result, never turns a working connection into a failure.
    """
    root = base_url.rstrip("/").removesuffix("/v1")
    try:
        version = httpx.get(f"{root}/api/version", timeout=3.0)
        if version.status_code != 200 or "version" not in version.json():
            return None
        loaded = httpx.get(f"{root}/api/ps", timeout=3.0).json().get("models") or []
        for entry in loaded:
            if model in (entry.get("name"), entry.get("model")):
                context = entry.get("context_length")
                if isinstance(context, int) and 0 < context < _MIN_OLLAMA_CONTEXT:
                    return (
                        f"Ollama's context window is {context:,} tokens; Shortlist's AI web search can need "
                        f"about 10,000. {OLLAMA_CONTEXT_FIX[0].upper()}{OLLAMA_CONTEXT_FIX[1:]}."
                    )
    except (httpx.HTTPError, ValueError, AttributeError) as e:
        logger.debug("could not read the Ollama context window ({})", type(e).__name__)
    return None


def is_openrouter(base_url: str) -> bool:
    """Whether the address is OpenRouter's."""
    try:
        host = urlparse(base_url).hostname or ""
    except ValueError:
        return False
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def _on_own_network(base_url: str) -> bool:
    """Whether the address is a private one, or a name only the owner's network knows, such as ``ollama``."""
    host = httpx.URL(base_url).host
    try:
        return ipaddress.ip_address(host).is_private
    except ValueError:
        return "." not in host or host.endswith((".local", ".lan", ".internal", ".home.arpa"))


class OpenAICompatibleCurator(OpenAICurator):
    name = "openai_compatible"
    # Web search is an OpenAI-hosted tool, not part of the API these servers implement. They can
    # still power the llm_web source through an external search provider (Exa, SearXNG or Keenable).
    supports_native_web_search = False
    ping_is_status = True

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        model: str = "",
        timeout: float = 300.0,
        max_retries: int | None = None,
        follow_redirects: bool = True,
        call_guard: ProviderCallGuard | None = None,
    ):
        """
        Args:
            base_url: The server's OpenAI-compatible root, e.g. ``http://llama:8080/v1``.
            api_key: Usually unused by local servers, but the SDK insists on a non-empty string —
                and a real one is needed for hosted gateways like OpenRouter.
            model: Whatever the server calls the loaded model. Local runtimes often ignore it.
            timeout: Generous by default: a CPU-bound local model is far slower than a hosted one.
            max_retries: None is one, and none for a server on the owner's own network: the SDK sends a timed-out
                request again, and a slow model then works on the same prompt for twice as long.
        """
        if not base_url:
            raise ValueError("a local/OpenAI-compatible provider needs the server's base URL")
        resolved = normalize_base_url(base_url)
        if resolved != base_url.strip().rstrip("/"):
            logger.debug("curator: using {} for the OpenAI-compatible endpoint", resolved)
        super().__init__(
            api_key=api_key or "not-needed",
            model=model,
            timeout=timeout,
            base_url=resolved,
            max_retries=(0 if _on_own_network(resolved) else PROVIDER_MAX_RETRIES)
            if max_retries is None
            else max_retries,
            follow_redirects=follow_redirects,
            call_guard=call_guard,
        )

    def _send_model(self) -> str:
        """The model name to send. Asks the server what it has if we weren't told.

        OpenAI's hosted default would be actively wrong here: llama.cpp ignores the
        field, but vLLM and LM Studio VALIDATE it and answer "model not found" — so leaving Model
        blank, which is the natural thing to do for a server hosting exactly one model, would fail on
        two of the runtimes this provider exists to support. Resolved once and remembered.
        """
        if self._call_guard is not None:
            if not self._model:
                raise ProviderCallRefused("Choose an explicit model before starting a bounded provider run.")
            return self._model
        if self._model:
            return self._model
        try:
            available = self.list_models()
        except Exception as e:
            logger.debug("could not list models on the local server ({}), so no model is named", type(e).__name__)
            return self._model
        if not available:
            return self._model
        chat_capable = [m for m in available if not _is_embedding_model(m)]
        self._model = (chat_capable or available)[0]
        if chat_capable:
            logger.warning(
                "curator: no model configured — using {!r}, the first chat-capable model the server "
                "offers. Set one in Settings if that is the wrong choice.",
                self._model,
            )
        else:
            logger.warning(
                "curator: no model configured, and every model the server lists looks like an "
                "embedding model — sending {!r}, which probably cannot chat. Load a chat model, or "
                "name one in Settings.",
                self._model,
            )
        return self._model

    def list_models(self) -> list[str]:
        """Every model the server offers, UNFILTERED.

        The inherited version keeps only OpenAI's own families (`gpt-`, `o1`…). Against a local
        server that is actively harmful: names are arbitrary, so the filter usually matches nothing
        and silently falls back — but Ollama ships a model literally called `gpt-oss`, and on that
        server the filter would match it alone and hide every other model you have.
        """
        return sorted(m.id for m in self._client.models.list().data)

    def ping(self) -> str:
        """Ask what the server is serving, rather than making it generate.

        The inherited ping sends a real chat completion. Against OpenAI that's a few cents and a
        second; against a CPU-bound local model it's a 30-second wait on the settings "Test" button
        for information a model list gives instantly — and it fails outright when the server is up
        but has no model loaded, which is exactly the state you'd want Test to help you diagnose.
        """
        if is_openrouter(str(self._client.base_url)):
            return self._ping_openrouter()
        models = self.list_models()
        if not models:
            return "Connected. The server reports no models loaded."
        result = f"Connected. {len(models)} model{'' if len(models) == 1 else 's'} available."
        warning = ollama_context_warning(str(self._client.base_url), self._send_model())
        return f"{result} {warning}" if warning else result

    def _ping_openrouter(self) -> str:
        """Check the key itself: OpenRouter lists its models to anybody.

        https://openrouter.ai/docs/api/api-reference/api-keys/get-current-key
        """
        answer = self._client.get("/key", cast_to=object)
        account = answer.get("data") if isinstance(answer, dict) else None
        if isinstance(account, dict) and account.get("is_free_tier"):
            return "OpenRouter is connected, but the account has no credit yet. Add some on openrouter.ai to use it."
        return "OpenRouter is connected."

    def converse(
        self, system: str, conversation: Conversation, tools: Sequence[ToolSpec], *, max_tokens: int = 8000
    ) -> AgentTurn:
        """One turn of a tool-using conversation (see base.converse).

        Over Chat Completions, unlike OpenAI's own provider: few local servers have the Responses API.

        Raises:
            ToolsUnsupported: the server or its model does not take tools.
        """
        import openai

        self._record_tokens()
        request: dict = {"max_completion_tokens": max_tokens, "messages": _messages(system, conversation)}
        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.schema},
                }
                for t in tools
            ]
        try:
            model = self._send_model()
            with provider_call(
                self._call_guard,
                ProviderCall(
                    kind="agent_turn",
                    provider=self.name,
                    destination=self._destination,
                    model=model,
                    output_tokens=max_tokens,
                ),
            ):
                r = self._client.chat.completions.create(model=model, **request)
        except openai.OpenAIError as e:
            logger.warning("converse (openai_compatible) failed ({})", type(e).__name__)
            # The server's text is only searched, never logged or raised: it can quote the request.
            if tools and isinstance(e, openai.BadRequestError) and "tool" in str(e).lower():
                raise ToolsUnsupported(
                    "This model or server does not accept tools. Choose a model that supports tool calling."
                ) from None
            raise call_failed(e) from None
        usage = getattr(r, "usage", None)
        self._record_tokens(getattr(usage, "total_tokens", 0) or 0, getattr(usage, "completion_tokens", 0) or 0)
        return _turn(r)


def _messages(system: str, conversation: Conversation) -> list:
    """The conversation as Chat Completions messages. An earlier reply goes back as the SDK object it arrived as."""
    messages: list = [{"role": "system", "content": system}]
    for entry in conversation:
        if isinstance(entry, AgentTurn):
            messages.append(entry.raw)
        elif isinstance(entry, UserText):
            messages.append({"role": "user", "content": entry.text})
        else:
            # A tool message has no error flag, so the text has to say it.
            messages.extend({"role": "tool", "tool_call_id": r.call_id, "content": result_text(r)} for r in entry)
    return messages


def _turn(response) -> AgentTurn:
    if not response.choices:
        logger.warning("converse (openai_compatible): the reply had no choices")
        return AgentTurn(text="", calls=(), stop="empty", raw={"role": "assistant", "content": ""})
    choice = response.choices[0]
    message = choice.message
    text = message.content or ""
    calls: list[ToolCall] = []
    for tool_call in message.tool_calls or []:
        function = getattr(tool_call, "function", None)
        if function is None:
            logger.warning("converse (openai_compatible): ignored a tool call that is not a function call")
            continue
        calls.append(parse_tool_call(tool_call.id, function.name, function.arguments))
    stop: Stop
    if choice.finish_reason == "content_filter" or message.refusal:
        stop = "refused"
    elif choice.finish_reason == "length":
        stop = "cut_off"
    elif calls:
        # Some compatible servers report "stop" on a reply that asks for tools.
        stop = "tools"
    else:
        stop = "done" if text else "empty"
    if calls and stop != "tools":
        logger.warning("converse (openai_compatible): dropped {} tool call(s) from a {} reply", len(calls), stop)
        calls = []
    return AgentTurn(text=text, calls=tuple(calls), stop=stop, raw=message)
