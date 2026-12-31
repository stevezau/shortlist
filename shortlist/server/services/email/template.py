"""The owner's own template for an email: what it may say, the values it is filled with, and filling it in.

A template is written by the owner or by their AI, so its parsed tree is checked against a list of what is allowed
before anything runs, and a sandbox fills it in. Every value is escaped except the boxes `message` has already
drawn as HTML.

The check also bounds the work: only lists can be gone through, at most `DEEPEST_LOOPS` deep, nothing multiplies
or stores a value, and the number of steps a fill can take is counted.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from difflib import get_close_matches
from functools import lru_cache
from html.parser import HTMLParser

from jinja2 import ChainableUndefined, TemplateSyntaxError, nodes
from jinja2 import Template as Compiled
from jinja2.filters import FILTERS
from jinja2.sandbox import ImmutableSandboxedEnvironment
from jinja2.tests import TESTS
from markupsafe import Markup, escape

from shortlist.engine.models import title_and_year
from shortlist.server.services.email.about import brief_reason
from shortlist.server.services.email.message import (
    COUNTS,
    NO_SCORES,
    Design,
    MailImage,
    MailTitle,
    Scores,
    Words,
    box_for_template,
    html_inbox_line,
    words_for,
)

MAX_TEMPLATE_CHARS = 100_000
MAX_FILLED_CHARS = 500_000
DEEPEST_LOOPS = 3
#: The most titles one part of an email holds, so the most a loop goes round.
_LONGEST_LIST = max(COUNTS)
#: Python refuses to compile what is nested much deeper than this.
_DEEPEST_NESTING = 60
#: The most steps one fill may take, counting everything inside a loop once for each time round. A filter, a test
#: or a `~` reads through its whole text, so each counts as `_SLOW_STEP` steps.
_MOST_STEPS = 200_000
_SLOW_STEP = 20
#: `title` runs a pattern over every word, about 50 times slower than the other filters.
_SLOWEST_STEP = 200
#: The longest text a filter is given. No value is near it.
_LONGEST_FILTERED = 2_000
#: The longest text typed into `trim` or as the ending of `truncate`. `trim` takes the text's length times this.
_LONGEST_TYPED = 20
WRITE_FIRST = "Write a template first, or choose Standard."
_FILE = "<template>"


class TemplateProblem(ValueError):
    """What is wrong with a template, in words for the owner, and on which line."""

    def __init__(self, message: str, line: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.line = line

    def __str__(self) -> str:
        return f"Line {self.line}: {self.message}" if self.line else self.message


@dataclass(frozen=True)
class Value:
    name: str
    description: str
    #: Some emails leave it empty.
    can_be_empty: bool = False


VALUES: tuple[Value, ...] = (
    Value("headline", "The heading at the top of the email."),
    Value("message", "Your message.", True),
    Value(
        "opening", "The lines under the headline. With one kind of title, they include how to watch or request.", True
    ),
    Value("ready", "The titles ready to watch.", True),
    Value("ready_title", "The heading over the titles ready to watch. It can be empty.", True),
    Value("ready_text", "The words over the titles ready to watch, when the email has both kinds.", True),
    Value("ask", "The titles to request.", True),
    Value("ask_title", "The heading over the titles to request. It can be empty.", True),
    Value("ask_text", "How to request a title, when the email has both kinds.", True),
    Value("closing", "Your closing words.", True),
    Value("banner", "The address of your image. Empty without one.", True),
    Value("server", "The name of your Plex server."),
    Value("user", "What the email calls the person."),
    Value("date", "The day it is sent, like 31 December 2026."),
    Value("month", "The month it is sent, like December."),
    Value("stop_link", "The person's link that stops the emails. Empty without a public address.", True),
    Value("stop_text", "The words of that link."),
)
TITLE_VALUES: tuple[Value, ...] = (
    Value("title", "The name of the film or show."),
    Value("year", "The year it came out.", True),
    Value("poster", "The address of its poster.", True),
    Value("genres", "Its genres.", True),
    Value("about", "What it is about.", True),
    Value("why", "Why it was picked.", True),
    Value("kind", "Movie or Show.", True),
    Value("imdb", "The address of its IMDb page.", True),
    Value("imdb_score", "Its IMDb score, like 7.4.", True),
    Value("tomatoes", "The address of a Rotten Tomatoes search for it.", True),
    Value("tomatoes_score", "The critics' score on Rotten Tomatoes, like 84%.", True),
    Value("link", "Where the button goes: a title to watch on your server, or the page to request one."),
    Value("phone_link", "Where the button goes on a phone. A title to watch opens in the Plex app there."),
    Value("button", "The words of the button."),
)
#: What is empty in every email about a person's own request (`request_emails`), and what the rest says there.
_EMPTY = {
    "asked": frozenset(
        [
            "ready",
            "ready_title",
            "ready_text",
            "ask_title",
            "ask_text",
            "t.genres",
            "t.about",
            "t.kind",
            "t.link",
            "t.phone_link",
            "t.button",
        ]
    ),
    "arrived": frozenset(["ask", "ask_title", "ask_text", "ready_title", "ready_text", "t.about", "t.why", "t.kind"]),
}
_SAYS = {
    "asked": {
        "opening": "What happens next, under the headline.",
        "ask": "The titles they asked for.",
        "t.why": "How the request stands, like “We're looking for it now.”",
    },
    "arrived": {
        "opening": "What it says, under the headline.",
        "ready": "The titles that arrived.",
        "t.link": "Where the button goes: the title on your server.",
        "t.phone_link": "Where the button goes on a phone. The title opens in the Plex app there.",
    },
}


def values_in(email: str) -> tuple[list[Value], list[Value]]:
    """The values that say something in one email, "picks", "asked" or "arrived", and those of each of its titles."""
    empty, says = _EMPTY.get(email, frozenset()), _SAYS.get(email, {})

    def used(values: Sequence[Value], before: str = "") -> list[Value]:
        kept = ((before + value.name, value) for value in values if before + value.name not in empty)
        return [replace(value, description=says.get(name, value.description)) for name, value in kept]

    return used(VALUES), used(TITLE_VALUES, "t.")


def always_empty(email: str) -> list[str]:
    """The values that say nothing in this email, each title's as "t.link"."""
    names = [*(value.name for value in VALUES), *(f"t.{value.name}" for value in TITLE_VALUES)]
    return [name for name in names if name in _EMPTY.get(email, frozenset())]


#: The values that are HTML already, and the box of `message.Words` each is drawn from.
BOXES = {
    "message": "note",
    "opening": "intro",
    "ready_text": "ready_text",
    "ask_text": "ask_text",
    "closing": "closing",
}
#: Passed to `render` with the values, and never a name a template can use.
_INBOX_LINE = "_inbox_line"

# What an expression can be. A list of titles is "list:title", and rows of them "list:list:title".
_TEXT, _NUMBER, _BOOL, _BOX, _TITLE, _LOOP, _NOTHING = "text", "number", "bool", "box", "title", "loop", "nothing"
_LIST = "list:"
_WRITTEN = frozenset({_TEXT, _NUMBER, _NOTHING})
_PRINTED = _WRITTEN | {_BOX}
_TOP_KINDS = {
    value.name: frozenset(
        {_LIST + _TITLE if value.name in ("ready", "ask") else _BOX if value.name in BOXES else _TEXT}
    )
    for value in VALUES
}
_TITLE_KINDS = {value.name: frozenset({_NUMBER, _TEXT} if value.name == "year" else {_TEXT}) for value in TITLE_VALUES}
LOOP_KINDS = {
    **dict.fromkeys(("index", "index0", "revindex", "revindex0", "length"), frozenset({_NUMBER})),
    **dict.fromkeys(("first", "last"), frozenset({_BOOL})),
}
_TEXT_FILTERS = ("upper", "lower", "capitalize", "title", "trim", "truncate")
FILTER_NAMES = (*_TEXT_FILTERS, "length", "first", "last", "default", "batch")
TEST_NAMES = ("odd", "even", "divisibleby", "defined")

_NO_CALLS = "A template cannot call anything, so take the brackets off."
_NO_FILES = "A template cannot bring in another file."
_NO_NAMES = "A template cannot set a value of its own."
_NO_LISTS = "A template cannot make a list of its own."
_NOT_ALLOWED = "A template cannot do this. It can show values, and use {% if %} and {% for %}."
_REFUSED: dict[type, str] = {
    nodes.Assign: _NO_NAMES + " Take {% set %} out.",
    nodes.AssignBlock: _NO_NAMES + " Take {% set %} out.",
    nodes.With: _NO_NAMES + " Take {% with %} out.",
    nodes.Macro: "A template cannot use {% macro %}.",
    nodes.CallBlock: "A template cannot use {% call %}.",
    nodes.Call: _NO_CALLS,
    nodes.Include: _NO_FILES + " Take {% include %} out.",
    nodes.Import: _NO_FILES + " Take {% import %} out.",
    nodes.FromImport: _NO_FILES + " Take {% from %} out.",
    nodes.Extends: _NO_FILES + " Take {% extends %} out.",
    nodes.Block: "A template cannot use {% block %}.",
    nodes.FilterBlock: "A template cannot use {% filter %}.",
    nodes.List: _NO_LISTS,
    nodes.Tuple: _NO_LISTS,
    nodes.Dict: _NO_LISTS,
    nodes.Mul: "A template cannot multiply.",
    nodes.Div: "A template cannot divide.",
    nodes.FloorDiv: "A template cannot divide.",
    nodes.Pow: "A template cannot raise a number to a power.",
}


def _written(node: nodes.Node) -> str:
    """``node`` as the owner wrote it, near enough to find it."""
    if isinstance(node, nodes.Name):
        return node.name
    if isinstance(node, nodes.Getattr):
        return f"{_written(node.node)}.{node.attr}"
    if isinstance(node, nodes.Getitem):
        index = _literal_int(node.arg)
        return f"{_written(node.node)}[{'' if index is None else index}]"
    if isinstance(node, nodes.Filter) and node.node is not None:
        return f"{_written(node.node)}|{node.name}"
    return "this"


def _literal_int(node: nodes.Node | None) -> int | None:
    """The whole number typed at ``node``, or None when it is something else."""
    sign = 1
    if type(node) is nodes.Neg:
        sign, node = -1, node.node
    if type(node) is nodes.Const and type(node.value) is int:
        return sign * node.value
    return None


def _no_such(written: str, name: str, known: Sequence[str], before: str, line: int) -> TemplateProblem:
    close = get_close_matches(name, known, n=1)
    hint = f" Did you mean “{before}{close[0]}”?" if close else ""
    return TemplateProblem(f"There is no “{written}”.{hint}", line)


class _Check:
    """Goes over every node of a parsed template, the branches no email takes included. A node it does not know is
    refused."""

    def __init__(self) -> None:
        self.steps = 0
        self.times = 1
        self.loops = 0
        self.depth = 0

    def _count(self, line: int, cost: int = 1) -> None:
        self.steps += cost * self.times
        if self.steps > _MOST_STEPS:
            raise TemplateProblem("The template does too much inside its loops. Take some of it out of them.", line)

    def _deeper(self, line: int) -> None:
        self.depth += 1
        if self.depth > _DEEPEST_NESTING:
            raise TemplateProblem("Something here is nested too deeply.", line)

    def body(self, body: Sequence[nodes.Node], scope: Mapping[str, frozenset[str]]) -> None:
        for node in body:
            self.statement(node, scope)

    def statement(self, node: nodes.Node, scope: Mapping[str, frozenset[str]]) -> None:
        line = node.lineno
        self._count(line)
        self._deeper(line)
        if type(node) is nodes.Output:
            for child in node.nodes:
                if type(child) is nodes.TemplateData:
                    self._count(child.lineno)
                    continue
                kinds = self.expression(child, scope)
                if not kinds <= _PRINTED:
                    self._cannot_print(child, kinds)
        elif type(node) is nodes.If:
            self.expression(node.test, scope)
            self.body(node.body, scope)
            self.body(node.elif_, scope)
            self.body(node.else_, scope)
        elif type(node) is nodes.For:
            self._loop(node, scope)
        else:
            raise TemplateProblem(_REFUSED.get(type(node), _NOT_ALLOWED), line)
        self.depth -= 1

    def _cannot_print(self, node: nodes.Node, kinds: frozenset[str]) -> None:
        written = _written(node)
        if _BOOL in kinds:
            raise TemplateProblem("This would print True or False. Use it inside {% if %}.", node.lineno)
        if _TITLE in kinds:
            raise TemplateProblem(
                f"“{written}” is a whole title. Say which part of it, like {written}.title.", node.lineno
            )
        if any(kind.startswith(_LIST) for kind in kinds):
            raise TemplateProblem(f"“{written}” is a list. Go through it with {{% for %}}.", node.lineno)
        raise TemplateProblem(f"“{written}” cannot be printed.", node.lineno)

    def _loop(self, node: nodes.For, scope: Mapping[str, frozenset[str]]) -> None:
        line = node.lineno
        if node.recursive or node.test is not None or node.else_:
            raise TemplateProblem("A {% for %} takes only “name in list”, with no if, else or recursive.", line)
        if type(node.target) is not nodes.Name or node.target.name == "loop":
            raise TemplateProblem("A {% for %} needs one name of your own, like {% for t in ready %}.", line)
        kinds = self.expression(node.iter, scope)
        if not all(kind.startswith(_LIST) for kind in kinds):
            raise TemplateProblem("A {% for %} can only go through ready, ask or a part of them.", line)
        if self.loops == DEEPEST_LOOPS:
            raise TemplateProblem(f"Loops can only be {DEEPEST_LOOPS} deep.", line)
        inner = {
            **scope,
            node.target.name: frozenset(kind.removeprefix(_LIST) for kind in kinds),
            "loop": frozenset({_LOOP}),
        }
        times, self.times = self.times, self.times * _LONGEST_LIST
        self.loops += 1
        self.body(node.body, inner)
        self.loops -= 1
        self.times = times

    def expression(self, node: nodes.Node, scope: Mapping[str, frozenset[str]]) -> frozenset[str]:
        """What ``node`` can be, once it is allowed."""
        line = node.lineno
        cost = _SLOW_STEP if type(node) in (nodes.Filter, nodes.Test, nodes.Concat) else 1
        if type(node) is nodes.Filter and node.name == "title":
            cost = _SLOWEST_STEP
        self._count(line, cost)
        self._deeper(line)
        kinds = self._kinds(node, scope)
        self.depth -= 1
        return kinds

    def _words(self, node: nodes.Node, scope: Mapping[str, frozenset[str]]) -> frozenset[str]:
        """``node``, which has to be a word or a number."""
        kinds = self.expression(node, scope)
        if not kinds <= _WRITTEN:
            raise TemplateProblem(f"“{_written(node)}” cannot be joined, added or changed.", node.lineno)
        return kinds

    def _kinds(self, node: nodes.Node, scope: Mapping[str, frozenset[str]]) -> frozenset[str]:
        line = node.lineno
        kind = type(node)
        if kind is nodes.Name:
            if node.name not in scope:
                raise _no_such(node.name, node.name, list(scope), "", line)
            return scope[node.name]
        if kind is nodes.Const:
            if isinstance(node.value, bool):
                return frozenset({_BOOL})
            if isinstance(node.value, int | float):
                return frozenset({_NUMBER})
            if isinstance(node.value, str):
                return frozenset({_TEXT})
            raise TemplateProblem("A template cannot use “none”.", line)
        if kind is nodes.Getattr:
            return self._part(node, scope)
        if kind is nodes.Getitem:
            return self._item(node, scope)
        if kind is nodes.Filter:
            return self._filter(node, scope)
        if kind is nodes.Test:
            return self._test(node, scope)
        if kind in (nodes.And, nodes.Or):
            return self.expression(node.left, scope) | self.expression(node.right, scope)
        if kind is nodes.Not:
            self.expression(node.node, scope)
            return frozenset({_BOOL})
        if kind is nodes.Compare:
            self.expression(node.expr, scope)
            for operand in node.ops:
                if type(operand) is not nodes.Operand:
                    raise TemplateProblem(_NOT_ALLOWED, line)
                self.expression(operand.expr, scope)
            return frozenset({_BOOL})
        if kind is nodes.CondExpr:
            self.expression(node.test, scope)
            first = self.expression(node.expr1, scope)
            return first | (frozenset({_NOTHING}) if node.expr2 is None else self.expression(node.expr2, scope))
        if kind is nodes.Concat:
            for child in node.nodes:
                self._words(child, scope)
            return frozenset({_TEXT})
        if kind in (nodes.Add, nodes.Sub):
            return self._words(node.left, scope) | self._words(node.right, scope)
        if kind is nodes.Mod:
            # Text with `%` is a format string, which can ask for any amount of memory.
            left = node.left
            position = (
                type(left) is nodes.Getattr
                and left.attr in ("index", "index0")
                and self.expression(left.node, scope) == {_LOOP}
            )
            if not position or (_literal_int(node.right) or 0) < 1:
                raise TemplateProblem("% only works as loop.index % 2, with any whole number above 0.", line)
            return frozenset({_NUMBER})
        if kind is nodes.Neg and _literal_int(node) is not None:
            return frozenset({_NUMBER})
        raise TemplateProblem(_REFUSED.get(kind, _NOT_ALLOWED), line)

    def _part(self, node: nodes.Getattr, scope: Mapping[str, frozenset[str]]) -> frozenset[str]:
        owner = self.expression(node.node, scope)
        written = _written(node)
        before = f"{_written(node.node)}."
        for kind, parts in ((_TITLE, _TITLE_KINDS), (_LOOP, LOOP_KINDS)):
            if owner == {kind}:
                if node.attr not in parts:
                    raise _no_such(written, node.attr, list(parts), before, node.lineno)
                return parts[node.attr]
        raise TemplateProblem(f"There is no “{written}”.", node.lineno)

    def _item(self, node: nodes.Getitem, scope: Mapping[str, frozenset[str]]) -> frozenset[str]:
        owner = self.expression(node.node, scope)
        line = node.lineno
        if not all(kind.startswith(_LIST) for kind in owner):
            raise TemplateProblem("Only ready, ask and lists made from them take [ ].", line)
        if type(node.arg) is nodes.Slice:
            ends = (node.arg.start, node.arg.stop, node.arg.step)
            step = node.arg.step
            if any(end is not None and _literal_int(end) is None for end in ends) or (
                step is not None and _literal_int(step) == 0
            ):
                raise TemplateProblem("A part of a list is written with whole numbers, like ready[0:2].", line)
            return owner
        if _literal_int(node.arg) is None:
            raise TemplateProblem("[ ] takes a whole number, like ready[0].", line)
        return frozenset(kind.removeprefix(_LIST) for kind in owner)

    def _filter(self, node: nodes.Filter, scope: Mapping[str, frozenset[str]]) -> frozenset[str]:
        line = node.lineno
        name = node.name
        if name == "safe":
            raise TemplateProblem("“safe” is not allowed. Your message boxes already keep their formatting.", line)
        if name not in FILTER_NAMES or node.node is None:
            raise TemplateProblem(f"There is no “|{name}”. You can use: {', '.join(FILTER_NAMES)}.", line)
        if node.kwargs or node.dyn_args is not None or node.dyn_kwargs is not None:
            raise TemplateProblem(f"Write what “|{name}” takes without names or stars.", line)
        value = self.expression(node.node, scope)
        if name == "default":
            if len(node.args) > 2:
                raise TemplateProblem("“|default” takes at most two things.", line)
            given = [self.expression(argument, scope) for argument in node.args]
            return value | (given[0] if given else frozenset({_TEXT}))
        if any(type(argument) not in (nodes.Const, nodes.Neg) for argument in node.args):
            raise TemplateProblem(f"“|{name}” takes only numbers and words you type.", line)
        for argument in node.args:
            self.expression(argument, scope)
        lists = all(kind.startswith(_LIST) for kind in value)
        if name == "batch":
            if not lists or len(node.args) != 1 or _literal_int(node.args[0]) is None:
                raise TemplateProblem("“|batch” goes after a list, with a whole number: ready|batch(2).", line)
            return frozenset(_LIST + kind for kind in value)
        if name in ("first", "last", "length"):
            if node.args or not (lists or value <= _WRITTEN):
                raise TemplateProblem(f"“|{name}” goes after a list or a word, with nothing in brackets.", line)
            if name == "length":
                return frozenset({_NUMBER})
            return frozenset(kind.removeprefix(_LIST) for kind in value)
        if not value <= _WRITTEN:
            raise TemplateProblem(f"“|{name}” cannot change “{_written(node.node)}”.", line)
        if len(node.args) > (3 if name == "truncate" else 1 if name == "trim" else 0):
            raise TemplateProblem(f"“|{name}” has too much in its brackets.", line)
        if name == "truncate" and node.args and _literal_int(node.args[0]) is None:
            raise TemplateProblem("“|truncate” takes a whole number, like truncate(80).", line)
        typed = node.args[:1] if name == "trim" else node.args[2:]
        if any(type(a) is nodes.Const and isinstance(a.value, str) and len(a.value) > _LONGEST_TYPED for a in typed):
            what = "“|trim” takes" if name == "trim" else "The ending of “|truncate” is"
            raise TemplateProblem(f"{what} at most {_LONGEST_TYPED} characters.", line)
        return frozenset({_TEXT})

    def _test(self, node: nodes.Test, scope: Mapping[str, frozenset[str]]) -> frozenset[str]:
        line = node.lineno
        name = node.name
        if name not in TEST_NAMES:
            raise TemplateProblem(f"There is no “is {name}”. You can use: {', '.join(TEST_NAMES)}.", line)
        value = self.expression(node.node, scope)
        wanted = 1 if name == "divisibleby" else 0
        if node.kwargs or node.dyn_args is not None or node.dyn_kwargs is not None or len(node.args) != wanted:
            raise TemplateProblem(f"“is {name}” takes {'one number' if wanted else 'nothing'} after it.", line)
        # These work out `value % n`, which on text is a format string.
        if name != "defined" and not value <= {_NUMBER}:
            raise TemplateProblem(f"“is {name}” only works on a number, like loop.index.", line)
        if wanted and (_literal_int(node.args[0]) or 0) < 1:
            raise TemplateProblem("“is divisibleby” takes a whole number above 0.", line)
        return frozenset({_BOOL})


class _Sandbox(ImmutableSandboxedEnvironment):
    def getattr(self, obj: object, attribute: str) -> object:
        # A title's values only, never a method of the object that holds them.
        if isinstance(obj, Mapping):
            return obj[attribute] if attribute in obj else self.undefined(obj=obj, name=attribute)
        return super().getattr(obj, attribute)


def _bounded(function: Callable[..., object]) -> Callable[..., object]:
    def apply(value: object, *args: object) -> object:
        if len(str(value)) > _LONGEST_FILTERED:
            raise TemplateProblem("This text is too long to change.")
        return function(value, *args)

    # What tells the filter to hand over the environment first (`jinja2.utils.pass_environment`).
    marker = getattr(function, "jinja_pass_arg", None)
    if marker is None:
        return apply

    def with_environment(environment: object, value: object, *args: object) -> object:
        return apply(value, *args) if len(str(value)) > _LONGEST_FILTERED else function(environment, value, *args)

    with_environment.jinja_pass_arg = marker
    return with_environment


def _batch(value: object, count: int) -> list[list[object]]:
    """``value`` in rows of ``count``, which is held to 1 to 8 so that no row can be padded or endless."""
    size = min(_LONGEST_LIST, max(1, count))
    items = list(value)
    return [items[at : at + size] for at in range(0, len(items), size)]


def _sandbox() -> _Sandbox:
    # Not optimized: the optimizer works out constant expressions while compiling, outside every limit here.
    environment = _Sandbox(autoescape=True, undefined=ChainableUndefined, optimized=False)
    environment.globals.clear()
    environment.filters = {name: FILTERS[name] for name in ("length", "first", "last", "default")}
    environment.filters |= {name: _bounded(FILTERS[name]) for name in _TEXT_FILTERS}
    environment.filters["batch"] = _batch
    environment.tests = {name: TESTS[name] for name in TEST_NAMES}
    return environment


_ENVIRONMENT = _sandbox()


def _unclosed(source: str) -> tuple[str, int] | None:
    """The innermost ``for`` or ``if`` that nothing closes, and its line."""
    opened: list[tuple[str, int]] = []
    line, at = 1, 0
    for tag in re.finditer(r"\{%[-+]?\s*(for|if|endfor|endif)\b", source):
        line += source.count("\n", at, tag.start())
        at = tag.start()
        if not tag[1].startswith("end"):
            opened.append((tag[1], line))
        elif opened:
            opened.pop()
    return opened[-1] if opened else None


def _syntax_problem(error: TemplateSyntaxError, source: str) -> TemplateProblem:
    said, line = error.message or "", error.lineno
    if "end of comment" in said:
        return TemplateProblem("Put a space between { and #.", line)
    if said.startswith("Unexpected end of template") and (opened := _unclosed(source)):
        return TemplateProblem(f"This {{% {opened[0]} %}} is never closed.", opened[1])
    if tag := re.match(r"Encountered unknown tag '(\w+)'", said):
        name = tag[1]
        if name.startswith("end"):
            return TemplateProblem(f"This {{% {name} %}} has nothing to close here.", line)
        return TemplateProblem(f"{{% {name} %}} is not something a template can do.", line)
    return TemplateProblem("This line cannot be read. Check its {{ }} and {% %}.", line)


def _comment_in_css(source: str) -> None:
    """``{#`` starts a comment, so CSS written without the space would silently lose everything up to ``#}``."""
    low = source.lower()
    at = low.find("<style")
    while at >= 0:
        end = low.find("</style", at)
        end = len(low) if end < 0 else end
        found = source.find("{#", at, end)
        if found >= 0:
            raise TemplateProblem("Put a space between { and #.", source.count("\n", 0, found) + 1)
        at = low.find("<style", end)


@lru_cache(maxsize=4)
def _compiled(source: str) -> Compiled:
    """``source`` checked and ready to fill in. Kept, because a send fills the same one in for each person."""
    if len(source) > MAX_TEMPLATE_CHARS:
        raise TemplateProblem(f"The template is too long. The most is {MAX_TEMPLATE_CHARS:,} characters.")
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    _comment_in_css(source)
    try:
        tree = _ENVIRONMENT.parse(source)
        _Check().body(tree.body, _TOP_KINDS)
        return _ENVIRONMENT.from_string(tree)
    except TemplateProblem:
        raise
    except TemplateSyntaxError as error:
        raise _syntax_problem(error, source) from error
    except RecursionError as error:
        raise TemplateProblem("Something here is nested too deeply.") from error
    except (SyntaxError, ValueError, OverflowError) as error:
        # A number with thousands of digits, or something Python will not compile.
        raise TemplateProblem("The template cannot be read. Check its {{ }} and {% %}.") from error


def _template_line(error: BaseException) -> int | None:
    line, trace = None, error.__traceback__
    while trace:
        if trace.tb_frame.f_code.co_filename == _FILE:
            line = trace.tb_lineno
        trace = trace.tb_next
    return line


def _fill_in(template: Compiled, values: Mapping[str, object]) -> str:
    pieces: list[str] = []
    length = 0
    try:
        for piece in template.generate(values):
            length += len(piece)
            if length > MAX_FILLED_CHARS:
                raise TemplateProblem("The filled in email is too big. Show less inside its loops.")
            pieces.append(piece)
    except TemplateProblem as problem:
        problem.line = problem.line or _template_line(problem)
        raise
    except Exception as error:
        raise TemplateProblem(
            "This line cannot be filled in. It may compare or add a word and a number, or use an empty value. "
            "Put {% if %} around it, so it only runs when the value is there.",
            _template_line(error),
        ) from error
    return "".join(pieces)


class _Read(HTMLParser):
    """Where the links of a page go, and the words on it."""

    def __init__(self, page: str) -> None:
        super().__init__(convert_charrefs=True)
        self.links: set[str] = set()
        #: The name of every attribute of every tag.
        self.attributes: set[str] = set()
        self._text: list[str] = []
        self._hidden = ""
        self.feed(page)
        # Not `close()`: it would hand back an unclosed comment or tag as words on the page.

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.attributes.update(name for name, _ in attrs)
        if tag == "a":
            self.links.add(dict(attrs).get("href") or "")
        elif tag in ("style", "script", "title"):
            self._hidden = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == self._hidden:
            self._hidden = ""

    def handle_data(self, data: str) -> None:
        if not self._hidden:
            self._text.append(data)

    @property
    def words(self) -> str:
        return " ".join("".join(self._text).split())


def _can_stop(page: str, link: str, words: str) -> bool:
    """Whether the page lets this person stop the emails: a link that goes to theirs, or, without a public address,
    the words that say how."""
    # A parser keeps the last words of a page back until it sees what follows them.
    read = _Read(f"{page}<br>")
    return link in read.links if link else " ".join(words.split()) in read.words


#: No `<` inside it, so a page of broken tags is still read once.
_BODY = re.compile(r"""<body(?=[\s/>])(?:"[^"<]*"|'[^'<]*'|[^'"<>])*>""", re.IGNORECASE)
_BODY_END = re.compile(r"</body\s*>", re.IGNORECASE)


def _with_stop_line(page: str, link: str, words: str) -> str:
    if _can_stop(page, link, words):
        return page
    said = str(escape(words))
    if link:
        said = f'<a href="{escape(link)}" style="color:inherit">{said}</a>'
    line = f'<p style="margin:16px auto;max-width:560px;font-size:13px;text-align:center">{said}</p>'
    ends = list(_BODY_END.finditer(page))
    at = ends[-1].start() if ends else len(page)
    page = f"{page[:at]}{line}{page[at:]}"
    if not _can_stop(page, link, words):
        raise TemplateProblem("The stop link cannot be added. Something is never closed, like <!-- or <style>.")
    return page


#: A link with no address and no words: the button of a picks template, copied into an email whose titles have none.
#: Each part is matched once and never gone back over, so a page made to be slow is not.
_DEAD_LINK = re.compile(r"""<a\b(?=[^<>]*?\shref=(?:""|''))[^<>]*+>\s*+</a\s*+>""", re.IGNORECASE)


def render(
    source: str,
    values: Mapping[str, object],
    *,
    email: str = "picks",
    on_stop_line_added: Callable[[], None] | None = None,
) -> str:
    """The HTML of one email from the owner's template.

    Args:
        source: The template.
        values: What `values_for` made for this person.
        email: Which email it is: "picks", "asked" or "arrived".
        on_stop_line_added: Told that the template left the stop link out, so its line was added.

    Returns:
        The filled in template, with the inbox line at the top of its body, and a line that stops the emails added
        when the template has none. An email about a request leaves out a link with no address and no words.

    Raises:
        TemplateProblem: The template is not allowed, or cannot be filled in for this person.
    """
    values = dict(values)
    inbox_line = str(values.pop(_INBOX_LINE, ""))
    filled = _fill_in(_compiled(source), values)
    if email in _EMPTY:
        filled = _DEAD_LINK.sub("", filled)
    page = _with_stop_line(filled, str(values["stop_link"]), str(values["stop_text"]))
    added = page != filled
    if inbox_line:
        body = _BODY.search(page)
        at = body.end() if body else 0
        page = f"{page[:at]}{inbox_line}{page[at:]}"
    if len(page) > MAX_FILLED_CHARS:
        raise TemplateProblem("The filled in email is too big. Show less inside its loops.")
    if added and on_stop_line_added:
        on_stop_line_added()
    return page


def values_for(
    words: Words,
    titles: Sequence[MailTitle],
    ready: Sequence[MailTitle],
    *,
    stop_url: str,
    design: Design,
    image_src: str,
    server: str,
    user: str,
    today: date,
    poster_src: Callable[[MailTitle], str],
    imdb_href: Callable[[MailTitle], str],
) -> dict[str, object]:
    """What a template is filled with for one email.

    Args:
        words: The words of this email, from `message.words_for`. An option that is off leaves its value empty.
        titles: The titles to request.
        ready: The titles ready to watch.
        stop_url: This person's link that stops the emails, or "".
        design: The saved look, for the buttons the owner typed.
        image_src: Where the design's image is read from, or "".
        server: The Plex server's name.
        user: What the email calls the person.
        today: The day it is sent.
        poster_src: Where a title's poster is read from, or "".
        imdb_href: Where a title's link to IMDb goes, or "".

    Returns:
        The values by name, for `render`.
    """

    def title_values(title: MailTitle, button: str) -> dict[str, object]:
        why = brief_reason(title.reason, title.watched) if words.descriptions else title.reason
        # A template prints the year itself, and Plex names some shows with it.
        name, year = title_and_year(title.title, title.year)
        return {
            "title": name,
            "year": year or "",
            "poster": poster_src(title),
            "genres": title.kind if words.genres else "",
            "about": title.about if words.descriptions else "",
            "why": why if words.reasons else "",
            "kind": title.kind_label if words.kind_labels else "",
            "imdb": imdb_href(title) if words.scores else "",
            "imdb_score": title.imdb_score if words.scores else "",
            "tomatoes": title.tomatoes_url if words.scores else "",
            "tomatoes_score": title.tomatoes_score if words.scores else "",
            "link": title.url,
            "phone_link": title.phone_url or title.url,
            "button": button,
        }

    return {
        **{name: Markup(box_for_template(words, box, design)) for name, box in BOXES.items()},
        "headline": words.heading,
        "ready": [title_values(title, words.watch_button) for title in ready],
        "ready_title": words.ready_heading,
        "ask": [title_values(title, words.button) for title in titles],
        "ask_title": words.ask_heading,
        "banner": image_src if design.image else "",
        "server": " ".join(server.split()),
        "user": " ".join(user.split()),
        "date": f"{today.day} {today:%B} {today.year}",
        "month": f"{today:%B}",
        "stop_link": stop_url,
        "stop_text": words.footer,
        _INBOX_LINE: html_inbox_line(words.inbox_line),
    }


def _sample_titles(full: bool, ready: bool) -> list[MailTitle]:
    titles = []
    for at in range(_LONGEST_LIST):
        media = "show" if at % 2 else "movie"
        titles.append(
            MailTitle(
                f"Sample title {at + 1}",
                2000 + at if full else None,
                media,
                "Because you watched Another sample",
                f"/sample{at}.jpg" if full else "",
                f"https://watch.plex.tv/{media}/sample-{at}",
                ("Drama", "Comedy") if full else (),
                "tt0000001" if full else "",
                rating_key=at + 1 if ready else 0,
                summary="A made up line about this title." if full else "",
                scores=Scores(7.4, 8.4) if full else NO_SCORES,
            )
        )
    return titles


def _sample(parts: str) -> dict[str, object]:
    """A made-up email: "both" parts with everything in it, only "ready", or only "ask" with every optional value
    empty."""
    full = parts != "ask"
    ready = _sample_titles(full, ready=True) if parts != "ask" else []
    titles = _sample_titles(full, ready=False) if parts != "ready" else []
    stop_url = "https://shortlist.example.com/api/email/stop?t=sample&v=1" if full else ""
    words = words_for(
        "Sam",
        "Den",
        "wait",
        titles,
        ready=ready,
        note="Hello {user}." if full else "",
        closing="Enjoy." if full else "",
        imdb_links=full,
        kind_labels=full,
        descriptions=full,
        standard_words=full,
        stop_link=full,
        inbox_line="A sample" if full else "",
        reasons=full,
        genres=full,
    )
    image = MailImage(b"", "png", 560, 130) if full else None
    return values_for(
        words,
        titles,
        ready,
        stop_url=stop_url,
        design=Design(image=image),
        image_src="https://shortlist.example.com/banner.png" if full else "",
        server="Den",
        user="Sam",
        today=date(2026, 12, 31),
        poster_src=lambda title: title.poster_url,
        imdb_href=lambda title: title.imdb_url,
    )


#: Put after a space in each made-up value. Inside a tag without quotes, what follows a space is an attribute of
#: its own, so a title could add any attribute it liked.
_UNQUOTED = "x-unquoted"
_UNQUOTED_SAID = 'Put quotes around every value inside a tag, like alt="{{ t.title }}".'


#: Never marked: none holds a space, and a template may compare them, as in `{% if t.kind == "Show" %}`.
_ONE_WORD = ("kind", "month", "imdb_score", "tomatoes_score")


def _spaced(values: Mapping[str, object]) -> dict[str, object]:
    """The made-up values with `_UNQUOTED` in each piece of plain text that is not empty."""

    def spaced(value: object) -> object:
        if isinstance(value, list):
            return [
                {name: part if name in _ONE_WORD else spaced(part) for name, part in title.items()} for title in value
            ]
        # Not `isinstance`: the boxes are `Markup`, which is already drawn.
        if type(value) is str and value:
            return f"a {_UNQUOTED} {value}"
        return value

    return {name: value if name in (_INBOX_LINE, *_ONE_WORD) else spaced(value) for name, value in values.items()}


def _emptied(values: Mapping[str, object], email: str) -> dict[str, object]:
    """The made-up values as this email has them: those it never has are empty."""
    empty = _EMPTY[email]

    def kept(name: str, value: object) -> object:
        if not isinstance(value, list):
            return "" if name in empty else value
        titles = [] if name in empty else value
        return [{part: "" if f"t.{part}" in empty else said for part, said in title.items()} for title in titles]

    return {name: kept(name, value) for name, value in values.items()}


def check(source: str, email: str = "picks") -> None:
    """Whether a template can be used: what it says is allowed, and it fills in for made-up emails.

    Args:
        source: The template.
        email: Which email it is for: "picks", "asked" or "arrived".

    Raises:
        TemplateProblem: What is wrong with it, and on which line.
    """
    samples = [_sample(parts) for parts in ("both", "ready", "ask")]
    if email in _EMPTY:
        # A branch such as `{% if not t.button %}` is taken only by an email whose titles have no button.
        samples += [_emptied(sample, email) for sample in samples]
    for sample in samples:
        render(source, sample, email=email)
        # Filled in a second time, as the marked values would not take a branch such as `{% if user == "Sam" %}`.
        if _UNQUOTED in _Read(f"{render(source, _spaced(sample), email=email)}<br>").attributes:
            raise TemplateProblem(_UNQUOTED_SAID)
