"""Curator protocol and web-search prompt building.

For a run, the AI providers have one job: FIND titles to watch next via web search. The same providers
also write AI rows' themes (the server's ``theme_author``) and draw AI poster images (``poster_service``).
They never rank a candidate list or write a row's reasons: that is done in code (see ``ranking`` and
``picker``). Every title a provider proposes is resolved to the TMDB title of that name (``title_match.best_match``) and
library-verified downstream, so a hallucinated title simply resolves to nothing rather than reaching a row.

AI agent rows instead hold a conversation in which the model calls tools (``Curator.converse`` and its types).
"""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, NamedTuple, Protocol

from loguru import logger

from shortlist.engine.clients.search import SNIPPET_MAX_CHARS
from shortlist.engine.models import UserProfile, title_with_year
from shortlist.engine.picking.taste import NO_HISTORY_LINE, RECENT_TITLES_MAX, TastePrompt, recent_list_text
from shortlist.engine.picking.web_guidance import BUILTIN, Guidance, Lean, render_owner_text
from shortlist.engine.watching.history import distinct_recent


class ThreadLocalTokenCounts:
    """What this thread's latest call cost, for the provider curators to inherit.

    A curator is one shared instance per run, and the counts are written inside a call and read right after
    it. With people handled on parallel threads, a plain attribute would let one thread's call overwrite
    another's in between, so each thread reads only what its own last call set.
    """

    stopped = ""
    # One store for every instance: a count is reset before each request, so nothing stale is read from it.
    _counts = threading.local()

    @property
    def last_tokens(self) -> int:
        return getattr(self._counts, "total", 0)

    @last_tokens.setter
    def last_tokens(self, value: int) -> None:
        self._counts.total = value

    @property
    def last_output_tokens(self) -> int:
        return getattr(self._counts, "output", 0)

    @last_output_tokens.setter
    def last_output_tokens(self, value: int) -> None:
        self._counts.output = value

    def _record_tokens(self, total: int = 0, output: int = 0) -> None:
        """Called with no counts before a request and with the provider's own after a reply, so a call that
        fails, or a reply that reports no usage, reads as 0 and not as an earlier call's count."""
        self.last_tokens = total
        self.last_output_tokens = output


KEY_REFUSED = "The AI provider refused the API key. Check it in Settings."
NO_ANSWER = "The AI provider didn't respond. Check it in Settings."
NO_CREDIT = "Your AI account is out of credit. Add credit there, then try again."
LIMIT_REACHED = "Your AI provider's limit is used up for now. Wait and try again, or raise it in your account there."
NO_SUCH_MODEL = "The AI provider couldn't find that model. Check the model in Settings."
TOO_SLOW = "The AI took too long to answer. Try again, or pick a faster model in Settings."


class CuratorError(RuntimeError):
    """A call to the AI provider failed: it did not answer, or it refused the request.

    Carries the SDK exception's class name and a sentence of ours for the owner (``advice``), never its message,
    which can hold the API key.
    """

    def __init__(self, name: str, advice: str = NO_ANSWER):
        super().__init__(name)
        self.advice = advice


def call_failed(error: Exception) -> CuratorError:
    """A provider SDK's error as ours."""
    return CuratorError(type(error).__name__, advice_for(error))


def status_of(error: Exception) -> int | None:
    """The HTTP status a failed call came back with, wherever its library keeps it."""
    # httpx keeps it on the response. Google's SDK calls it `code`; OpenAI's `code` is a word.
    found = (getattr(getattr(error, "response", None), "status_code", None), getattr(error, "code", None))
    return next((s for s in (getattr(error, "status_code", None), *found) if isinstance(s, int)), None)


def advice_for(error: Exception) -> str:
    """What a failed call means for the owner. The provider's own words are looked through and never repeated."""
    if isinstance(error, CuratorError):
        return error.advice
    status = status_of(error)
    said = str(error).lower()
    # Google answers a wrong key with a 400 that names this reason.
    if status in (401, 403) or "api_key_invalid" in said:
        return KEY_REFUSED
    # Anthropic answers an empty account with a 400, OpenAI with a 429.
    if status == 402 or "credit balance" in said or "insufficient_quota" in said:
        return NO_CREDIT
    if status == 429:
        return LIMIT_REACHED
    # A wrong address answers 404 too, without naming a model.
    if status == 404 and "model" in said:
        return NO_SUCH_MODEL
    return TOO_SLOW if "Timeout" in type(error).__name__ else NO_ANSWER


class ToolsUnsupported(CuratorError):
    """The server or model does not take tools. Its message is ours, so a page can show it."""


class PlanError(CuratorError):
    """A call on the owner's AI plan failed. Its message is ours, so a page can show it."""

    def __init__(self, message: str):
        super().__init__(message, message)


class PlanStopped(PlanError):
    """A limit that is used up or a sign-in that ended. Asking again soon gets the same answer, so the client that
    met it keeps the reason in ``stopped`` and asks no more."""


@dataclass(frozen=True)
class ToolSpec:
    """A tool the model may call. ``schema`` is the JSON Schema of its arguments, an object."""

    name: str
    description: str
    schema: dict


@dataclass(frozen=True)
class ToolCall:
    """One call the model made. ``arguments`` is None, and ``error`` says why, when they could not be read."""

    id: str
    name: str
    arguments: dict | None
    error: str | None = None


@dataclass(frozen=True)
class ToolResult:
    """What a call returned. ``call_id`` and ``name`` are the `ToolCall`'s ``id`` and ``name``."""

    call_id: str
    name: str
    text: str
    is_error: bool = False


@dataclass(frozen=True)
class UserText:
    """A message of ours."""

    text: str


#: Why a reply ended. Only "tools" carries calls to run.
Stop = Literal["done", "tools", "refused", "cut_off", "empty"]


@dataclass(frozen=True)
class AgentTurn:
    """One reply. ``raw`` is the provider's own reply object, which only the adapter that made it reads: it goes
    back unchanged on the next turn, so a conversation belongs to one provider and model.
    """

    text: str
    calls: tuple[ToolCall, ...]
    stop: Stop
    raw: object


#: Append-only: an adapter sends every entry again on each turn. A "tools" turn is followed by one list holding a
#: result for each of its calls. A "refused", "cut_off" or "empty" turn ends the conversation.
Conversation = list[UserText | AgentTurn | list[ToolResult]]


class Curator(Protocol):
    name: str
    # True when this provider can search the web itself (a native web-search tool) and so implements
    # ``recommend_web``. False for the OpenAI-compatible provider (which covers Ollama) and NullCurator:
    # they can still power the ``llm_web`` source via an external search provider (Exa, SearXNG or
    # Keenable) feeding ``complete``.
    supports_native_web_search: bool
    # False only on NullCurator: there is no model to ask, so a caller must not pay for a search first.
    can_complete: bool
    # False only on NullCurator: no model to call tools.
    supports_tools: bool
    # True when ``ping`` returns a sentence about the server, to be shown as it is, and not a model's reply.
    ping_is_status: bool

    # The model it asks. "" when none was chosen and the provider has not picked one yet.
    @property
    def model(self) -> str: ...

    # Why this client asks no more (`PlanStopped`), "" while it does. Only an AI plan stops.
    @property
    def stopped(self) -> str: ...

    # Total (input + output) tokens from THIS thread's most recent LLM call, for per-run accounting.
    # ThreadLocalTokenCounts on the network providers; always 0 on NullCurator (no LLM call).
    @property
    def last_tokens(self) -> int: ...

    @last_tokens.setter
    def last_tokens(self, value: int) -> None: ...

    # The output share of `last_tokens` — billed at a higher rate than input, so reported apart.
    @property
    def last_output_tokens(self) -> int: ...

    @last_output_tokens.setter
    def last_output_tokens(self, value: int) -> None: ...

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        """Plain text completion — no tools, no schema. Powers the external-search ``llm_web`` path,
        where the app has already done the web search and just needs the model to pick titles from the
        results. An empty string is a model that answered with nothing.

        Raises:
            CuratorError: the provider call failed.

        ``max_tokens`` caps the reply; None keeps the provider's own default. A caller that wants a long
        answer (a themed row names ~60 titles) must ask, or a reply is cut off mid-object.
        """
        ...

    def converse(
        self, system: str, conversation: Conversation, tools: Sequence[ToolSpec], *, max_tokens: int = 8000
    ) -> AgentTurn:
        """The model's next turn in a conversation in which it may call ``tools``.

        ``conversation`` is read, never changed: the caller appends the returned turn and the results.

        Raises:
            CuratorError: the provider call failed, or there is no model.
            ProviderCallRefused: the caller's guard did not admit the call.
        """
        ...

    def recommend_web(
        self,
        profile: UserProfile,
        seeds: list,
        k: int,
        *,
        guidance: Guidance | None = None,
        taste: TastePrompt | None = None,
    ) -> list[dict]:
        """Up to ``k`` ``{title, year, media}`` found with the provider's own web search. Only called when
        ``supports_native_web_search``. An empty list is a reply that named no titles.

        Raises:
            CuratorError: the provider call failed.
        """
        ...

    def ping(self) -> str:
        """The model's reply to a one-word prompt, to prove the provider answers. Raises the SDK's own error."""
        ...

    def list_models(self) -> list[str]:
        """The model ids the settings picker offers. Raises when the provider cannot be read, so the
        picker reports it as unavailable."""
        ...


def taste_summary(profile: UserProfile, max_titles: int = RECENT_TITLES_MAX) -> str:
    """Compact history summary for the prompt. Titles+years only — no PII.

    Distinct titles: a show's episodes collapse to the one show, so a binge of 20 episodes counts
    once and the model sees ``max_titles`` real, varied titles rather than the same show repeated.
    """
    return recent_list_text(distinct_recent(profile.history, max_titles))


class _WebPrompt(NamedTuple):
    """A web system prompt as mechanics around one guidance passage (#138).

    ``head + guide + tail`` is the built-in prompt, byte for byte. ``count`` restates how many titles to
    give when an owner's text replaces ``guide``, which is where the built-in states it.
    """

    head: str
    guide: str
    tail: str
    count: str

    @property
    def guide_wide(self) -> str:
        """``guide`` for a prompt whose user message carries the whole viewing history (#152), not just
        what they watched lately."""
        for recent in ("what this person recently watched", "what this person recently enjoyed"):
            if recent in self.guide:
                return self.guide.replace(recent, "this person's viewing history")
        return self.guide


# Note what this prompt does NOT ask for: tmdb_id or imdb_id. Measured 2026-09-02 against the live
# curator, only 4 of 10 proposed tmdb_ids and 6 of 10 imdb_ids were correct — and a wrong id resolves
# to a REAL but unrelated title ("Black Mirror" → "Wild China"), which reaches someone's row. A wrong
# *title* simply fails to resolve and vanishes, so title+year is the safer contract.
#
# The year is demanded rather than requested, and the prompt says why: the resolver disambiguates on
# it. At Anthropic's old `max_uses=3` only 4 of 12 proposals carried one.
# The native-search prompt. Two things in it are load-bearing and were both missing:
#
# 1. THE YEAR. A model has no reliable idea what today is, so "current" and "recent" anchor to its
#    training cutoff — which is exactly the wrong end. Measured on a 2026 run: gpt-4o-mini and
#    gpt-5-mini each returned 12 titles and NOT ONE was from 2024 or later.
# 2. AN EXPLICIT INSTRUCTION TO SEARCH. The tool being attached is not an instruction to use it.
#
# Neither is a guess. Asked "best-reviewed TV shows that premiered in 2026" — a question that names
# the year and cannot be answered from memory — both models fired real searches and returned 2026
# titles with citations. The tool works; a prompt has to ask it to look forward.
#
# Gemini is the exception and no prompt fixes it: it declines to search for this task under every
# phrasing tried, including `tool_config mode="ANY"`. See GoogleCurator.recommend_web.
# What the built-in native guidance asks about release years, and the line the user message repeats it with, per
# the row's lean (`Guidance.lean`). A prompt asking for new releases brings back titles an "older" row marks down.
_RELEASE_GUIDE = {
    "newer": (
        "Strongly prefer titles released in {last_year} or {year}; include something older only "
        "when it is an unusually good match for their taste. "
    ),
    "neutral": "Judge each on how well it matches their taste, whatever year it was released. ",
    "older": (
        "Strongly prefer titles released before {last_year}; include something newer only "
        "when it is an unusually good match for their taste. "
    ),
}
_RELEASE_REMINDER = {
    "newer": " Favour things released in {last_year} or {year}.",
    "neutral": "",
    "older": " Favour things released before {last_year}.",
}

_WEB = _WebPrompt(
    head=(
        "You are a film and TV recommender with live web search. Today is in {year}, which is LATER than "
        "your training cutoff — so your own knowledge of what is new is out of date. Search the web "
        "before answering rather than recommending from memory. Search for what 'what to watch next' "
        "articles, critics' best-of lists and review sites are recommending in {year} and {last_year}. "
    ),
    guide=(
        "Based on what this person recently watched, give {k} titles they'd most likely want to watch "
        "next. " + _RELEASE_GUIDE["newer"]
    ),
    tail=(
        "Rules: (1) never recommend a title they "
        "already watched, or another season or sequel of one; (2) ALWAYS give the exact release year — "
        "it is used to look the title up, and a missing year means the recommendation is discarded; "
        "(3) use the exact title as released, not a description of it; (4) only titles ALREADY RELEASED "
        "and watchable now — never announced, upcoming or unaired ones; (5) name a series by its series "
        "title alone, never 'Season 2' or 'Part 3'. Prefer real, findable titles over "
        'obscure guesses. Respond with ONLY a JSON array of up to {k} objects, each {{"title": str, '
        '"year": int, "media": "movie" or "show"}}. No prose.'
    ),
    count="Give up to {k} titles. ",
)


_OWNER_ADDS = "The server owner adds, for this row: "


# Asks which watched title a proposal follows from, so the pipeline can credit that watch (#152). Only the prompts
# where the model chooses from the whole web carry it; the pick prompt already knows which search found each title.
_BECAUSE = (
    ' For each title, add "because": the watched title listed above that it most follows from, exactly as '
    "listed. Leave it out only when no listed title relates to it."
)


def _web_system(
    prompt: _WebPrompt, *, k: int, year: int, guidance: Guidance | None, wide: bool = False, because: bool = False
) -> str:
    """One web system prompt. Built-in guidance gives exactly the text this source has always sent.

    ``wide`` says the user message carries a full taste profile (#152), so the built-in guidance speaks of
    the person's viewing history rather than their recent watches. ``because`` asks for the optional field
    naming the watched title behind each proposal.

    Owner text is spliced in AFTER ``str.format`` runs on Shortlist's own parts, so its braces are inert.
    """
    g = guidance or BUILTIN
    fmt = {"k": k, "year": year, "last_year": year - 1}
    if g.replace:
        middle = render_owner_text(g.replace, k=k, year=year) + " " + prompt.count.format(**fmt)
    else:
        guide = prompt.guide_wide if wide else prompt.guide
        # Only the native prompt names release years; on the others this finds nothing to swap.
        middle = guide.replace(_RELEASE_GUIDE["newer"], _RELEASE_GUIDE[g.lean]).format(**fmt)
    if g.extra:
        middle += _OWNER_ADDS + render_owner_text(g.extra, k=k, year=year) + " "
    return prompt.head.format(**fmt) + middle + prompt.tail.format(**fmt) + (_BECAUSE if because else "")


def web_system_prompt(backend: str, *, k: int, year: int, guidance: Guidance | None, wide: bool = False) -> str:
    """The system prompt AI web search sends for ``backend`` ("native", "exa", "searxng", "keenable").

    Exa is shown with its pick prompt, the one used whenever Exa extracts titles. An unknown backend is
    treated as native, as ``web_recommendations`` does. ``wide`` is as for `_web_system`.
    """
    return _web_system(_PROMPT_FOR_BACKEND.get(backend, _WEB), k=k, year=year, guidance=guidance, wide=wide)


def _builtin_guide(backend: str, lean: Lean, *, wide: bool = False) -> str:
    prompt = _PROMPT_FOR_BACKEND.get(backend, _WEB)
    guide = prompt.guide_wide if wide else prompt.guide
    # Only the native prompt names release years; on the others this finds nothing to swap.
    return guide.replace(_RELEASE_GUIDE["newer"], _RELEASE_GUIDE[lean])


def builtin_guidance(backend: str, *, k: int, year: int, lean: Lean = "newer", wide: bool = False) -> str:
    """The built-in guidance passage an owner's text would replace, for showing in Settings."""
    return _builtin_guide(backend, lean, wide=wide).format(k=k, year=year, last_year=year - 1).strip()


def builtin_template(backend: str, *, lean: Lean = "newer") -> str:
    """The built-in guidance as owner text, for Settings' "Write your own" to start from.

    The placeholders stay unfilled (``{k}`` written as ``{count}``), so an owner who edits a word of it keeps
    a prompt whose years still move with the calendar, and ``render_owner_text`` of it is ``builtin_guidance``.
    """
    return _builtin_guide(backend, lean).format(k="{count}", year="{year}", last_year="{last_year}").strip()


def build_web_prompt(
    profile: UserProfile,
    seeds: list,
    k: int,
    *,
    year: int | None = None,
    guidance: Guidance | None = None,
    taste: TastePrompt | None = None,
) -> tuple[str, str]:
    """(system, user) prompts for a web-search recommendation call (the ``llm_web`` source).

    Asks the model to propose NEW titles via web search; the caller resolves each to a real TMDB id
    and library-verifies it, so a hallucinated title simply resolves to nothing rather than reaching
    a row.

    Args:
        profile: The person being recommended for — used only when no seeds carry a title and no taste is given.
        seeds: Their weighted recent watches; the first 20 titles anchor the request.
        k: How many titles to ask for.
        year: The current year, injected into the prompt because a model cannot be trusted to know
            it. Defaults to today's. Tests pin it so the prompt is deterministic.
        guidance: The owner's guidance (#138). None or ``BUILTIN`` sends the built-in prompt.
        taste: The history text to send (#152). A wide one replaces the recent-watches list and makes the
            built-in guidance speak of the viewing history; a recent-list one is used only when no seed
            carries a title.

    Returns:
        ``(system, user)`` — the system prompt carrying the rules, and the user prompt carrying the
        watch list.
    """
    liked = [getattr(s, "title", "") for s in seeds if getattr(s, "title", "")][:RECENT_TITLES_MAX]
    now = year if year is not None else datetime.now(UTC).year
    wide = taste if taste is not None and taste.wide else None
    system = _web_system(_WEB, k=k, year=now, guidance=guidance, wide=wide is not None)
    if wide:
        watched = wide.text
    elif liked:
        # A recent-list taste is ignored here: the seeds are already scoped to the row.
        watched = "They recently enjoyed:\n" + "\n".join(f"- {t}" for t in liked)
    elif taste:
        # With no seeds, the taste is the history with the blocked and disliked titles taken out.
        watched = taste.text
    elif profile.history:
        watched = taste_summary(profile)
    else:
        watched = f"They recently enjoyed:\n{NO_HISTORY_LINE}"
    user = f"{watched}\n\nSearch the web for what to watch next, then recommend up to {k} titles."
    # The release window repeats the built-in guidance, so it goes when an owner's text replaces that guidance.
    g = guidance or BUILTIN
    if not g.replace:
        user += _RELEASE_REMINDER[g.lean].format(last_year=now - 1, year=now)
    return system, user


_WEB_RAG = _WebPrompt(
    head="You are a film and TV recommender. Below are excerpts from recent web articles about what to watch. ",
    guide=(
        "Based on what this person recently enjoyed, pick the {k} titles mentioned in these "
        "articles they'd most likely want to watch next. Prefer real, well-reviewed, findable titles. "
    ),
    tail=(
        "Give the exact release year wherever the article states it — it is used to look the title up. "
        'Respond with ONLY a JSON array of up to {k} objects, each {{"title": str, "year": int or null, '
        '"media": "movie" or "show"}}. No prose.'
    ),
    count="Pick up to {k} of the titles mentioned in these articles. ",
)

_WEB_PICK = _WebPrompt(
    head=(
        "You are a film and TV recommender. Below is a list of titles that recent web articles "
        "recommend as things to watch next. "
    ),
    guide="Based on what this person recently enjoyed, pick the {k} they'd most likely want to watch next. ",
    tail=(
        "Choose only from the list — do not add "
        "titles of your own. Keep each title and year exactly as written; they are used to look the "
        'title up. Respond with ONLY a JSON array of up to {k} objects, each {{"title": str, "year": '
        'int or null, "media": "movie" or "show"}}. No prose.'
    ),
    count="Pick up to {k} of them. ",
)

_PROMPT_FOR_BACKEND = {"native": _WEB, "exa": _WEB_PICK, "searxng": _WEB_RAG, "keenable": _WEB_RAG}


def build_web_query_for_title(title: str) -> str:
    """A web-search query for a SINGLE watched title — the per-title external-search path.

    One query per title (vs one blended query for a whole watchlist) is both more precise — an
    eclectic watcher's kids films and prestige dramas don't muddy each other — and CACHEABLE across
    users: two people who both watched this title need the same search, so it runs once server-wide
    (Exa bills per search). Falls back to a generic query for an empty title.
    """
    clean = (title or "").strip()
    if not clean:
        return "best new well-reviewed movies and TV shows to watch right now"
    return f"what to watch next if you liked {clean} — similar recent, well-reviewed movies and TV shows"


def build_web_rag_prompt(
    profile: UserProfile,
    results: list,
    k: int,
    *,
    year: int | None = None,
    guidance: Guidance | None = None,
    taste: TastePrompt | None = None,
    because: bool = False,
) -> tuple[str, str]:
    """(system, user) prompts for recommending titles from web-search RESULTS the app already fetched.

    Unlike ``build_web_prompt`` (which asks a native-search model to search for itself), this embeds
    the article snippets we retrieved so an offline/local model can recommend from them. The caller
    resolves each returned title to TMDB and library-verifies it, so a bad title reaches no row. ``because``
    also asks for each title's optional ``because`` (#152).
    """
    now = year if year is not None else datetime.now(UTC).year
    system = _web_system(
        _WEB_RAG, k=k, year=now, guidance=guidance, wide=taste is not None and taste.wide, because=because
    )
    blocks = [f"## {getattr(r, 'title', '')}\n{(getattr(r, 'text', '') or '')[:SNIPPET_MAX_CHARS]}" for r in results]
    context = "\n\n".join(blocks) or "(no web results found)"
    watched = taste.text if taste else taste_summary(profile)
    user = f"{watched}\n\nWeb articles:\n{context}\n\nRecommend up to {k} titles to watch next."
    return system, user


def build_web_pick_prompt(
    profile: UserProfile,
    candidates: list,
    k: int,
    *,
    year: int | None = None,
    guidance: Guidance | None = None,
    taste: TastePrompt | None = None,
    groups: list[tuple[str, list, int]] | None = None,
) -> tuple[str, str]:
    """(system, user) prompts for picking from titles the SEARCH PROVIDER already extracted.

    The third and cheapest shape of the ``llm_web`` prompt. ``build_web_prompt`` asks a model to go
    and search; ``build_web_rag_prompt`` hands it article prose to read; this hands it a plain list
    of titles, because Exa's ``outputSchema`` did the reading server-side inside the price of the
    search. A candidate costs ~20 tokens here against ~200 for a prose block, which is why the
    caller's cap can be an order of magnitude larger and every seed's findings actually reach the
    model.

    The caller resolves each returned title to TMDB and library-verifies it, so a title the model
    invents rather than picks from the list reaches no row.

    ``groups`` is the history mix (#152): ``(kind, titles, share)`` per kind of search that found them.
    Each list gets its own heading, and the closing line says how many to take from each. It replaces
    ``candidates``; without it the prompt is the single list it has always been.
    """
    now = year if year is not None else datetime.now(UTC).year
    system = _web_system(_WEB_PICK, k=k, year=now, guidance=guidance, wide=taste is not None and taste.wide)
    watched = taste.text if taste else taste_summary(profile)
    if groups:
        blocks = [f"{_GROUP_HEADINGS[kind]}\n{_title_lines(found)}" for kind, found, _ in groups]
        shares = ", ".join(f"{share} from the {_GROUP_LISTS[kind]} list" for kind, _, share in groups)
        user = (
            f"{watched}\n\n" + "\n\n".join(blocks) + f"\n\nPick up to {k}. Take roughly {shares}, "
            "unless a list has fewer that suit them."
        )
        return system, user
    context = _title_lines(candidates) or "(no titles found)"
    user = f"{watched}\n\nTitles recommended by recent articles:\n{context}\n\nPick up to {k}."
    return system, user


_GROUP_HEADINGS = {
    "recent": "Titles recommended for their recent watches:",
    "favourite": "Titles recommended for their long-time favourites:",
    "older": "Titles recommended for things they watched further back:",
}
_GROUP_LISTS = {"recent": "recent", "favourite": "favourites", "older": "further-back"}


def _title_lines(candidates: list) -> str:
    lines = []
    for c in candidates:
        year = getattr(c, "year", None)
        lines.append(f"- {title_with_year(getattr(c, 'title', ''), year)} [{getattr(c, 'media', 'movie')}]")
    return "\n".join(lines)


_FENCE = re.compile(r"```[a-zA-Z]*\s*(.*?)```", re.DOTALL)


def _first_title_array(text: str) -> tuple[list | None, json.JSONDecodeError | None]:
    """The first complete JSON array in a chatty reply that holds objects, else the first array at all.

    Slicing first-``[`` to last-``]`` breaks on prose after the array that has its own brackets, so
    decode from each ``[`` instead. A fenced block is tried first, since that is where a model puts
    the answer; prose like ``[see above]`` is not valid JSON and is skipped.

    An array of non-objects (a citation ``[1]``) wins only when no object-shaped array (``[{``) failed
    to decode anywhere in the reply: a malformed title array must surface its decode error so the
    caller's salvage and warning run, not be masked by a stray ``[1]``. The error is the first one
    in the whole reply (``pos`` is relative to ``text``).
    """
    decoder = json.JSONDecoder()
    fenced = [m.group(1) for m in _FENCE.finditer(text)]
    first_any: list | None = None
    first_error: json.JSONDecodeError | None = None
    object_error: json.JSONDecodeError | None = None
    for chunk in [*fenced, text]:
        pos = chunk.find("[")
        while pos != -1:
            try:
                value, end = decoder.raw_decode(chunk, pos)
            except json.JSONDecodeError as exc:
                if chunk is text:
                    first_error = first_error or exc
                    if object_error is None and chunk[pos + 1 :].lstrip().startswith("{"):
                        object_error = exc
                pos = chunk.find("[", pos + 1)
                continue
            if isinstance(value, list):
                if any(isinstance(item, dict) for item in value):
                    return value, None
                if first_any is None:
                    first_any = value
            pos = chunk.find("[", end)
    if object_error is not None:
        return None, object_error
    return first_any, (None if first_any is not None else first_error)


def parse_web_titles(text: str, limit: int) -> list[dict]:
    """Pull the JSON array of ``{title, year, media}`` out of a model's (possibly chatty) reply.

    Tolerant by design: the model is asked for pure JSON but web-search answers sometimes wrap it in
    prose, so we fall back to the first complete JSON array in the reply. Every item is normalised; anything
    unparseable yields an empty list (the source then simply contributes nothing).
    """
    return try_parse_web_titles(text, limit) or []


_FLAT_OBJECT = re.compile(r"\{[^{}]*\}")
_BARE_NULL_AFTER_COMMA = re.compile(r",\s*null\s*(?=[,}])")
_BARE_NULL_AFTER_BRACE = re.compile(r"\{\s*null\s*,")


def _salvage_entries(decoded: str) -> tuple[list[dict], int]:
    """Decode every flat ``{...}`` object in a reply the whole-array decode rejected.

    Entries have no nested braces, so one malformed entry (or a reply cut off mid-entry) costs only
    itself. The one malformation seen in production (runs 76 and 103) is a bare ``null`` written in
    place of a key, ``{"title": "You", null, "media": "show"}``; it is dropped, and no year is invented.

    Returns:
        The decoded dicts and how many ``{...}`` objects were found, so the caller can report drops.
    """
    found = _FLAT_OBJECT.findall(decoded)
    entries: list[dict] = []
    for chunk in found:
        repaired = _BARE_NULL_AFTER_BRACE.sub("{", _BARE_NULL_AFTER_COMMA.sub("", chunk))
        try:
            entry = json.loads(repaired)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries, len(found)


def _year(value: object) -> int | None:
    """A release year a model gave, as a number or as a string of four digits; anything else is no year."""
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}", value):
        return int(value)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def try_parse_web_titles(text: str, limit: int) -> list[dict] | None:
    """`parse_web_titles`, but ``None`` means the reply was unparseable (and was logged), so a caller can
    tell that from a reply that legitimately held an empty list."""
    raw = (text or "").strip()
    data: object = None
    # Report the error from the first array-looking `[` when there is one, else the whole reply's.
    decode_error: json.JSONDecodeError | None = None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        decode_error = exc
        data, array_error = _first_title_array(raw)
        if array_error is not None:
            decode_error = array_error
    # A provider answering under a JSON schema returns the array wrapped in an object, because a
    # bare top-level array is not expressible in OpenAI's strict Structured Outputs (the root must
    # be an object). Unwrap it, so the same parser serves the schema'd and the chatty replies.
    if isinstance(data, dict):
        data = data.get("titles")
    salvaged: tuple[list[dict], int] = ([], 0)
    if not isinstance(data, list) and decode_error is not None:
        salvaged = _salvage_entries(raw)
    if not isinstance(data, list):
        # SHOW THE REPLY. Without it this line says only that something went wrong, and the seed's
        # candidates are gone with no way to tell a refusal ("I can't help with that") from a
        # truncated response from a provider wrapping the array in a key we do not unwrap — three
        # different fixes. Observed twice on a large production server 2026-09-06 with nothing recorded but this
        # sentence. Truncated because a reply can be thousands of tokens, and repr'd so that a
        # response which is empty or pure whitespace is visibly so rather than looking like a
        # missing log line.
        # The first 400 characters are rarely where a ~2,000-character reply went wrong (4 of 1,038
        # production replies failed with the cause past the preview), so also say where the decoder
        # gave up and what the reply ends with.
        if decode_error is not None:
            around = raw[max(0, decode_error.pos - 60) : decode_error.pos + 60]
            diagnosis = (
                f"; decode error: {decode_error.msg} at char {decode_error.pos} of {len(raw)}"
                f" (context {around!r}); last 200 chars {raw[-200:]!r}"
            )
        else:
            diagnosis = f"; no decode error; last 200 chars {raw[-200:]!r}"
        if salvaged[0]:
            entries, found = salvaged
            logger.warning(
                "llm_web: salvaged {} of {} entries from a malformed model reply (dropped {}) ({} chars): {!r}{}{}",
                len(entries),
                found,
                found - len(entries),
                len(raw),
                raw[:400],
                "…" if len(raw) > 400 else "",
                diagnosis,
            )
            data = entries
        else:
            logger.warning(
                "llm_web: could not parse a title list from the model reply ({} chars, parsed as {}): {!r}{}{}",
                len(raw),
                type(data).__name__,
                raw[:400],
                "…" if len(raw) > 400 else "",
                diagnosis,
            )
            return None
    out: list[dict] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        media = "show" if str(item.get("media") or "").lower() in ("show", "tv", "series") else "movie"
        rec = {"title": title, "year": _year(item.get("year")), "media": media}
        if isinstance(item.get("because"), str):
            rec["because"] = item["because"]
        out.append(rec)
        if len(out) >= limit:
            break
    return out
