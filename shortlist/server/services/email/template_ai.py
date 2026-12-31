"""Change the owner's own email template with the AI they connected.

Only the template, the request and the value list are sent: nothing about people, titles or history. The answer is
checked exactly as the owner's own typing is (`template.check`), with one more try when it does not pass.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from loguru import logger

from shortlist.engine.curator.base import Curator, advice_for
from shortlist.server.services.email import template as email_template
from shortlist.server.services.email.template import always_empty
from shortlist.server.services.setup.plex_reachability import log_failure

_SPARE_TOKENS = 8_000
#: Two is on the generous side for HTML, so the whole template fits again.
_CHARS_PER_TOKEN = 2
_SAID_MAX = 200
#: How much of a line is read for the sentence, so a huge one costs nothing.
_SAID_READ = 2_000
_SAID_DEFAULT = "Changed your template."

_NO_AI = "Connect an AI provider in Settings to change your template."
_UNCHANGED = "The AI changed nothing. Say it another way."
_NO_BLOCK = "The answer has no ```html block."
_CUT_OFF = "The answer stopped before the template ended."
_EMPTY = "The answer's template is empty."
#: What the owner is told for any of the three above, which are worded for the AI.
_NOT_WHOLE = "The AI didn't send back a whole template. Your template is unchanged. Try again."


def _listed(values: tuple[email_template.Value, ...]) -> str:
    return "\n".join(f"- {value.name}: {value.description}" for value in values)


def _in_words(names: list[str]) -> str:
    return f"{', '.join(names[:-1])} and {names[-1]}"


#: What each email is, for the first line of the prompt, and the part it holds.
_EMAILS = {
    "picks": "an email that lists films and shows for one person",
    "asked": "an email that tells one person their request for a film or show came in",
    "arrived": "an email that tells one person a film or show they asked for is ready to watch",
}
_PART = {"asked": "ask", "arrived": "ready"}


def _parts_rule(email: str) -> str:
    if email not in _PART:
        return "- Keep both parts, ready and ask, unless the request says otherwise."
    return (
        f"- This email's titles are in {_PART[email]}. Keep the loop over it.\n"
        f"- These are always empty in this email, so add none of them: {', '.join(always_empty(email))}.\n"
        "  Leave the ones already in the template alone, unless the request is about them."
    )


def _system_prompt(email: str) -> str:
    # The check's own lists, so the AI is never told of something the check refuses.
    filters = ", ".join(email_template.FILTER_NAMES)
    tests = ", ".join(email_template.TEST_NAMES)
    loop_parts = ", ".join(f"loop.{name}" for name in email_template.LOOP_KINDS)
    boxes = _in_words(list(email_template.BOXES))
    can_be_empty = ", ".join(value.name for value in email_template.VALUES if value.can_be_empty)
    title_can_be_empty = ", ".join(f"t.{value.name}" for value in email_template.TITLE_VALUES if value.can_be_empty)
    return f"""You change the HTML template of {_EMAILS[email]}.

What an email can use:
- Tables or inline-block for layout, 560px wide.
- Inline styles. A small <style> block for phones is fine.
- Text colour and font on the outer <div>, not only on <body>: some mail apps drop what <body> says.
- No scripts and no web fonts.
- Quotes around every attribute.

The template uses a small part of Jinja. Allowed:
- {{{{ value }}}}, {{% if %}}, {{% elif %}}, {{% else %}}, {{% endif %}}.
- {{% for t in ready %}} and {{% endfor %}}, over ready, ask, a part like ready[0:2], ready|batch(2), or a row from
  batch. At most {email_template.DEEPEST_LOOPS} loops deep.
- and, or, not, comparisons, x if y else z, ~, +, -.
- {loop_parts}. % only as loop.index % 2 or loop.index0 % 2, with any whole number above 0.
- Tests: {tests}. odd, even and divisibleby work only on numbers such as loop.index.
- Filters: {filters}. Their brackets take only typed numbers and words, except default.

Refused, so never write them:
- {{% set %}}, {{% with %}}, {{% macro %}}, {{% call %}}, {{% include %}}, {{% import %}}, {{% from %}},
  {{% extends %}}, {{% block %}}, {{% filter %}}.
- {{% else %}}, "if" or "recursive" on a {{% for %}}. For an empty list, use {{% if ready %}} around the loop.
- Any call with brackets, such as range(), loop.cycle() or a method.
- |safe and every filter not listed above, such as join, replace, format, map or escape.
- t['title']. Write t.title. [ ] takes only a whole number or a slice of a list.
- *, /, //, **, none, and lists or dictionaries you type yourself.
- {{# in CSS. It starts a comment. Put a space: {{ #

Values:
{_listed(email_template.VALUES)}

Inside a loop, each title (t here) has:
{_listed(email_template.TITLE_VALUES)}

{boxes} are finished HTML. Print each one as it is, between tags: no
filter, no ~, never inside an attribute.

These can be empty, so put {{% if %}} around anything that would look broken without them:
{can_be_empty}, {title_can_be_empty}.
Never compare or add with t.year.

Rules:
- Keep the link that stops the emails: {{% if stop_link %}}<a href="{{{{ stop_link }}}}">{{{{ stop_text }}}}</a>\
{{% else %}}{{{{ stop_text }}}}{{% endif %}}
- Where a title has two buttons, t.link with class "computer" and t.phone_link with class "phone", keep both and
  the <style> that swaps them. They look alike, but the phone one keeps display:none;mso-hide:all in its style.
{_parts_rule(email)}
- Never write a film, show or person's name into the template, real or made up. Use the values.
- Change only what the request asks for. Keep the rest exactly as it is.

Answer with one plain sentence of at most 25 words saying what you changed, then the whole template in one ```html
block."""


_SYSTEM = {email: _system_prompt(email) for email in _EMAILS}


class TemplateAIError(RuntimeError):
    """The AI did not change the template. ``str(error)`` is a sentence for the owner."""


@dataclass(frozen=True)
class Changed:
    template: str
    #: One plain sentence: what changed.
    said: str


@dataclass(frozen=True)
class _Answer:
    """What an answer held. ``template`` is "" when there is no whole one, and ``problem`` says why."""

    template: str
    said: str
    problem: str


def _plain_sentence(lines: list[str]) -> str:
    for line in lines:
        text = line.strip()[:_SAID_READ]
        text = re.sub(r"^(?:[#>\-+*]+\s+|\d+[.)]\s+)", "", text)
        text = re.sub(r"\[([^\[\]]*)\]\([^()]*\)", r"\1", text)
        # An underscore inside a word stays: value names such as ready_title hold them.
        text = re.sub(r"[*`~]|(?<!\w)_+|_+(?!\w)", "", text).strip()
        if not re.search(r"\w", text):
            continue
        sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
        return sentence if len(sentence) <= _SAID_MAX else f"{sentence[: _SAID_MAX - 1].rstrip()}…"
    return _SAID_DEFAULT


def _read(raw: str) -> _Answer:
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    fences = [at for at, line in enumerate(lines) if line.lstrip().startswith("```")]
    if not fences:
        return _Answer("", _plain_sentence(lines), _NO_BLOCK)
    if len(fences) < 2:
        return _Answer("", _plain_sentence(lines[: fences[0]]), _CUT_OFF)
    opened, closed = fences[0], fences[1]
    said = _plain_sentence(lines[:opened] + lines[closed + 1 :])
    block = "\n".join(lines[opened + 1 : closed])
    if not block.strip():
        return _Answer("", said, _EMPTY)
    return _Answer(f"{block}\n", said, "")


def _ask(curator: Curator, email: str, user: str, template: str) -> _Answer:
    """One call, sized so that ``template`` fits in the answer again."""
    try:
        raw = curator.complete(_SYSTEM[email], user, max_tokens=len(template) // _CHARS_PER_TOKEN + _SPARE_TOKENS)
    except Exception as exc:
        log_failure("email template: AI call failed", exc, "WARNING", with_message=False)
        raise TemplateAIError(advice_for(exc)) from None
    return _read(raw or "")


def _problem_with(answer: _Answer, current: str, email: str) -> str:
    """What is wrong with the answer's template, or "".

    Raises:
        TemplateAIError: The answer is the template the owner already has.
    """
    if answer.problem:
        return answer.problem
    if answer.template.replace("\r\n", "\n").strip() == current.replace("\r\n", "\n").strip():
        raise TemplateAIError(_UNCHANGED)
    try:
        email_template.check(answer.template, email)
    except email_template.TemplateProblem as problem:
        return str(problem)
    return ""


def change(curator: Curator, template: str, wanted: str, *, email: str = "picks") -> Changed:
    """The owner's template with the change they asked for.

    Args:
        curator: The owner's AI.
        template: The template as it is now.
        wanted: What the owner asked for, in their words.
        email: Which email it is for: "picks", "asked" or "arrived".

    Returns:
        A template that passes `template.check`, and one sentence saying what changed.

    Raises:
        TemplateAIError: The AI could not be asked, changed nothing, or twice wrote a template that does not work.
    """
    if not curator.can_complete:
        raise TemplateAIError(_NO_AI)
    request = f"<request>\n{wanted.strip()}\n</request>\n\n<current_template>\n{template}\n</current_template>"
    answer = _ask(curator, email, request, template)
    problem = _problem_with(answer, template, email)
    if problem:
        logger.info("email template: asking the AI again, its answer did not work: {}", problem)
        again = f"{request}\n\nYour last answer did not work. {problem}\nAnswer again with the whole template."
        if answer.template:
            again += f"\n\n<your_last_template>\n{answer.template}</your_last_template>"
        answer = _ask(curator, email, again, max(template, answer.template, key=len))
        problem = _problem_with(answer, template, email)
    if problem:
        logger.warning("email template: the AI's template did not work twice: {}", problem)
        if answer.problem:
            raise TemplateAIError(_NOT_WHOLE)
        stop = "" if problem.endswith((".", "?", "!")) else "."
        raise TemplateAIError(f"The AI's template did not work: {problem}{stop} Your template is unchanged. Try again.")
    return Changed(answer.template, answer.said)
