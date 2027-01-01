"""The agent's loop: the model calls tools until it builds the row, or a limit stops it."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from loguru import logger

from shortlist.engine.agent.tools import Toolbox, one_line
from shortlist.engine.curator.base import (
    NO_ANSWER,
    Conversation,
    Curator,
    CuratorError,
    PlanError,
    PlanStopped,
    ToolCall,
    ToolResult,
    ToolsUnsupported,
    UserText,
)
from shortlist.engine.models import MediaType, TitleKey
from shortlist.engine.provider_calls import ProviderCallRefused

#: Fewer usable titles than this is not a row.
MIN_PICKS = 6
PICKS_MAX = 60
NAME_MAX = 40
IDEA_MAX = 300
#: Most titles a look-up's record names. ``found`` has the full count.
NAMES_KEPT = 40
#: And whose posters it keeps.
KEYS_KEPT = 6
#: Most parts of what was asked for that it keeps: a check of titles by name can hold 50.
TERMS_KEPT = 12
REASON_MAX = 140
_LINKS = re.compile(r"\[([^\]]*)\]\([^)]*\)|\b(?:https?://|www\.)\S+", re.IGNORECASE)

OUT_OF_STEPS = "It ran out of replies before finishing a list. Raise Stop after, then try again."
OUT_OF_TOKENS = "It reached this row's token limit before finishing."


@dataclass(frozen=True)
class Finish:
    """The tool that ends the loop, and what is said around it."""

    tool: str
    #: Use the tool's arguments. Answers None when they are good, else what to tell the model.
    take: Callable[[AgentResult, Toolbox, dict], str | None]
    #: To a model that answers in words instead of calling a tool.
    nudge: str
    #: To a model with no look-ups left.
    last: str
    #: To the owner: its answer was refused `tries` times, it stopped by itself, or it hit a limit.
    unusable: str
    stopped: str
    out_of_steps: str = OUT_OF_STEPS
    out_of_tokens: str = OUT_OF_TOKENS
    #: How many answers it may give.
    tries: int = 2


@dataclass(frozen=True)
class AgentPick:
    key: TitleKey
    title: str
    year: int | None
    reason: str
    rating_key: int


@dataclass
class AgentResult:
    """``error`` is one plain sentence, empty on "ok". ``steps`` records what was looked up and the names of
    what was found, never a web page's text."""

    status: Literal["ok", "failed", "capped"] = "failed"
    name: str = ""
    idea: str = ""
    picks: list[AgentPick] = field(default_factory=list)
    #: Titles it asked the owner for, which no library holds.
    missing: list[dict] = field(default_factory=list)
    steps: list[dict] = field(default_factory=list)
    tokens: int = 0
    error: str = ""
    #: The provider did not answer, as against an answer that could not be used.
    provider_failed: bool = False
    #: The newest call got a reply. Not read from `tokens`: some local servers report none.
    answered: bool = False


def built_step(name: str, titles: list[dict], missing: list[dict] | None = None) -> dict:
    """The step a finished list is kept as, and read back from."""
    step = {"tool": "build_row", "asked": name, "found": len(titles), "titles": titles}
    return step | {"missing": missing} if missing else step


def plain(text: object, limit: int) -> str:
    """Model text fit to show: no links, no control characters, one line, cut between words where it can be."""
    line = one_line(_LINKS.sub(lambda m: m[1] or "", str(text or "")), limit + 1)
    if len(line) <= limit:
        return line
    cut = line[: limit - 1]
    space = cut.rfind(" ")
    # A word longer than this is not one to give up the rest of the text for.
    return f"{(cut[:space] if space > limit - 30 else cut).rstrip(' ,;:.')}…"


def run_agent(
    curator: Curator,
    tools: Toolbox,
    *,
    system: str,
    message: str,
    max_steps: int,
    max_tokens: int,
    on_step: Callable[[AgentResult], None] = lambda _result: None,
    finish: Finish | None = None,
) -> AgentResult:
    """Ask the model for a row, running the tools it calls. A step is one reply from the model. Never raises.

    Args:
        curator: A provider that takes tools.
        tools: This run's tools.
        system: The system prompt.
        message: The first message, what the owner asked.
        max_steps: Most replies asked for.
        max_tokens: No call is made once this many tokens have been used.
        on_step: Told what has been looked up so far, after each reply that looked something up.
        finish: What ends the loop, for something other than a row.
    """
    end = finish or BUILD_ROW
    result = AgentResult()
    conversation: Conversation = [UserText(message)]
    specs = tools.specs()
    last_step = False
    asked: set[str] = set()
    silent = rejected = 0
    refused_last = False  # Whether the newest reply was a list too poor to use.

    def fail(error: str, status: Literal["failed", "capped"] = "failed") -> AgentResult:
        result.status, result.error = status, error
        return result

    for step in range(1, max_steps + 1):
        if result.tokens >= max_tokens:
            return fail(end.out_of_tokens, "capped")
        result.answered = False
        try:
            offered = [spec for spec in specs if spec.name == end.tool] if last_step else specs
            turn = curator.converse(system, conversation, offered)
        except ProviderCallRefused:
            return fail("This AI call was not approved.")
        except ToolsUnsupported as error:
            return fail(str(error))
        except PlanError as error:
            # A stopped client fails at once and says why each time, so nothing else has to stop asking it.
            result.provider_failed = not isinstance(error, PlanStopped)
            result.tokens += curator.last_tokens
            return fail(str(error))
        except CuratorError as error:
            logger.warning("agent: the AI call failed ({})", error)
            result.provider_failed = True
            # A call that raised may still have been billed; `converse` resets this as it starts.
            result.tokens += curator.last_tokens
            return fail(error.advice)
        except Exception as error:
            # An address that answers with a web page, not the provider's format, fails inside the SDK's own types.
            logger.warning("agent: the AI's answer could not be read ({})", type(error).__name__)
            result.provider_failed = True
            result.tokens += curator.last_tokens
            return fail(NO_ANSWER)
        result.tokens += curator.last_tokens
        result.answered = True
        if turn.stop == "refused":
            return fail("The AI declined to answer this request.")
        if turn.stop == "cut_off":
            return fail("The AI's reply was cut off before it finished.")
        if turn.stop == "empty":
            return fail("The AI sent an empty reply.")
        conversation.append(turn)
        if turn.stop != "tools":
            silent += 1
            refused_last = False
            if silent >= 2:
                return fail(end.stopped)
            conversation.append(UserText(end.nudge))
            continue
        silent = 0
        refused_last = False
        answers: list[ToolResult] = []
        for call in turn.calls:
            if call.name == end.tool and call.arguments is not None:
                unusable = end.take(result, tools, call.arguments)
                if unusable is None:
                    result.status = "ok"
                    return result
                rejected += 1
                refused_last = True
                if rejected >= end.tries:
                    return fail(end.unusable)
                answers.append(ToolResult(call.id, call.name, unusable, is_error=True))
                continue
            try:
                answers.append(_look_up(result, tools, call, asked))
            except ProviderCallRefused:
                return fail("This web search was not approved.")
        on_step(result)
        # Each call carries the whole conversation, so the next one costs at least what this one did.
        last_step = step == max_steps - 1 or result.tokens + 2 * curator.last_tokens >= max_tokens
        conversation.append(answers)
        if last_step:
            # Not added to a look-up's answer: the system prompt says never to take instructions from those.
            conversation.append(UserText(end.last))
    # The last reply was the finished answer, with too little in it: more replies are not what was missing.
    return fail(end.unusable) if refused_last else fail(end.out_of_steps, "capped")


def _look_up(result: AgentResult, tools: Toolbox, call: ToolCall, asked: set[str]) -> ToolResult:
    if call.arguments is None:
        return ToolResult(call.id, call.name, call.error or "The arguments could not be read.", is_error=True)
    once = f"{call.name} {json.dumps(call.arguments, sort_keys=True, default=str)}"
    if once in asked:
        return ToolResult(call.id, call.name, "You already asked this.")
    asked.add(once)
    try:
        answer = tools.call(call.name, call.arguments)
    except ProviderCallRefused:
        raise
    except Exception as error:
        # Class name only: a client's message can carry a key.
        logger.warning("agent: the {} tool failed ({})", call.name, type(error).__name__)
        return ToolResult(call.id, call.name, "That didn't work. Try something else.", is_error=True)
    step = {"tool": call.name, "asked": answer.asked, "found": answer.found}
    if answer.held is not None:
        step["held"] = answer.held
    if answer.order:
        step["order"] = answer.order
    if answer.names:
        step["names"] = list(answer.names[:NAMES_KEPT])
    if answer.terms:
        more = len(answer.terms) - TERMS_KEPT
        step["terms"] = [*answer.terms[:TERMS_KEPT], *([f"and {more} more"] if more > 0 else [])]
    if answer.keys:
        step["rating_keys"] = list(answer.keys[:KEYS_KEPT])
    # How many titles it can choose from by now.
    step["seen"] = len(tools.handed)
    result.steps.append(step)
    return ToolResult(call.id, call.name, answer.text, is_error=answer.is_error)


def _build(result: AgentResult, tools: Toolbox, arguments: dict) -> str | None:
    """Fill ``result`` from a build_row call. Returns None when it can be built, else what to tell the model."""
    listed = arguments.get("titles")
    picks: dict[TitleKey, AgentPick] = {}
    unusable: list[str] = []
    for entry in listed if isinstance(listed, list) else []:
        identifier = str(entry.get("id") or "").strip() if isinstance(entry, dict) else ""
        row = tools.handed.get(identifier)
        if row is None or row.media not in tools.media:
            unusable.append(one_line(identifier or entry, 20))
            continue
        key = TitleKey(row.tmdb_id, MediaType(row.media))
        picks.setdefault(
            key, AgentPick(key, row.title, row.year, plain(entry.get("reason"), REASON_MAX), row.rating_key)
        )
    if unusable:
        logger.info("agent: left out {} id(s) no tool gave: {}", len(unusable), ", ".join(unusable[:10]))
    name = plain(str(arguments.get("name") or "").replace("{", "").replace("}", ""), NAME_MAX)
    if len(picks) < MIN_PICKS or not name:
        problem = "Give the row a name. " if not name else ""
        if unusable:
            problem += f"These IDs did not come from a tool: {', '.join(unusable[:20])}. "
        return f"{problem}A row needs at least {MIN_PICKS} usable titles and you gave {len(picks)}. Try once more."
    result.name = name
    result.idea = plain(arguments.get("idea"), IDEA_MAX)
    result.picks = list(picks.values())[:PICKS_MAX]
    titles = [
        {
            "tmdb_id": p.key.tmdb_id,
            "media": p.key.media_type.value,
            "title": p.title,
            "year": p.year,
            "reason": p.reason,
            "rating_key": p.rating_key,
        }
        for p in result.picks
    ]
    if tools.ask_missing:
        wanted = tools.missing(arguments.get("missing"))
        result.missing = [{**t, "reason": plain(t["reason"], REASON_MAX)} for t in wanted]
    result.steps.append(built_step(name, titles, result.missing))
    return None


BUILD_ROW = Finish(
    tool="build_row",
    take=_build,
    nudge="Use the tools. Call build_row when you have your titles.",
    last="You have no look-ups left. Call build_row now with the titles you have.",
    unusable=f"The AI found fewer than {MIN_PICKS} usable titles.",
    stopped="The AI stopped without building a row.",
)
