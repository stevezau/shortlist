"""The simple formatting an owner may type in their message boxes.

Inside a line: `**bold**`, `*italic*` and `[words](https://example.com)`. A whole line: `- ` starts a list item,
`1. `, then `2. ` and so on, a numbered one, `# ` a heading, and a line of nothing but links is a row of buttons.
Every other line is a paragraph, and an empty line is nothing.

This module says what was typed, as `Block`s, and writes the inside of a line. Everything typed is escaped, and the
only tags it writes are `<strong>`, `<em>` and `<a>`, so nothing typed can become markup of its own. A star with a
space beside it, as in `5 * 3 * 2`, stays a star.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable
from dataclasses import dataclass

#: An address may not hold what would end an attribute, a tag or the link itself.
_PLAIN_CHAR = r"[^\s()<>\"*\[\]]"
#: Brackets come in pairs, as in https://en.wikipedia.org/wiki/Dune_(film).
_ADDRESS = rf"(?:{_PLAIN_CHAR}|\({_PLAIN_CHAR}*\))+"
_LINK = rf"\[(?P<words>[^\[\]]+)\]\((?P<to>(?:https?://|mailto:){_ADDRESS})\)"
# A star opens only before a word and closes only after one, and never in the middle of a word.
_TOKEN = re.compile(
    rf"(?P<link>{_LINK})"
    r"|(?P<both>(?<![\w*])\*\*\*(?=[^\s*])(?P<strong_em>[^*]+)(?<=\S)\*\*\*(?![\w*]))"
    r"|(?P<bold>(?<![\w*])\*\*(?=[^\s*])(?P<strong>.+?)(?<=[^\s*])\*\*(?![\w*]))"
    r"|(?P<italic>(?<![\w*])\*(?=[^\s*])(?P<em>(?:[^*]|\*\*[^*]+\*\*)+?)(?<=\S)\*(?![\w*]))",
    re.IGNORECASE,
)
_ONE_LINK = re.compile(_LINK, re.IGNORECASE)
_HEADING = re.compile(r"#{1,6} +(?P<words>.*\S)")

PARAGRAPH, LIST, STEPS, HEADING, BUTTONS = "paragraph", "list", "steps", "heading", "buttons"
_ITEM = "- "


@dataclass(frozen=True)
class Block:
    """One paragraph or heading, the items of one list, numbered or not, or one row of buttons."""

    kind: str = PARAGRAPH
    #: What was typed, without the mark that made it this kind.
    lines: tuple[str, ...] = ()
    #: For buttons: each one's words and where it goes.
    links: tuple[tuple[str, str], ...] = ()


def only_links(line: str) -> tuple[tuple[str, str], ...]:
    """The links of a line that holds nothing else, or none."""
    links = tuple((match["words"], match["to"]) for match in _ONE_LINK.finditer(line))
    return links if links and not _ONE_LINK.sub("", line).strip() else ()


def _next_step(line: str, before: Block | None) -> tuple[int, str] | None:
    """The number and the words of a line that starts a numbered list, or is next in the one ``before`` it. Any other
    line that starts with a number, such as "24. December", is a paragraph."""
    due = len(before.lines) + 1 if before and before.kind == STEPS else 1
    for number in {due, 1}:
        if line.startswith(mark := f"{number}. ") and (words := line[len(mark) :].strip()):
            return number, words
    return None


def blocks(text: str) -> list[Block]:
    """``text`` as what the owner meant by each line. Items of a list in a row are one block, and empty lines are
    left out."""
    found: list[Block] = []
    for line in filter(str.strip, text.splitlines()):
        if line.startswith(_ITEM) and (item := line[len(_ITEM) :].strip()):
            if found and found[-1].kind == LIST:
                found[-1] = Block(LIST, (*found[-1].lines, item))
            else:
                found.append(Block(LIST, (item,)))
        elif step := _next_step(line, found[-1] if found else None):
            if step[0] == 1:
                found.append(Block(STEPS, (step[1],)))
            else:
                found[-1] = Block(STEPS, (*found[-1].lines, step[1]))
        elif heading := _HEADING.fullmatch(line):
            found.append(Block(HEADING, (heading["words"],)))
        elif links := only_links(line):
            found.append(Block(BUTTONS, links=links))
        else:
            found.append(Block(lines=(line,)))
    return found


@dataclass(frozen=True)
class _Writer:
    text: Callable[[str], str]
    bold: Callable[[str], str]
    italic: Callable[[str], str]
    #: The words of a link, already written, and the address as typed.
    link: Callable[[str, str], str]


def _write(line: str, writer: _Writer, inside: frozenset[str] = frozenset()) -> str:
    out: list[str] = []
    at = 0
    for match in _TOKEN.finditer(line):
        kind = match.lastgroup or ""
        # Bold in bold or a link in a link means nothing, so it stays as typed.
        marks = frozenset(("bold", "italic")) if kind == "both" else frozenset((kind,))
        if marks & inside:
            continue
        out.append(writer.text(line[at : match.start()]))
        at = match.end()
        within = inside | marks
        if kind == "both":
            out.append(writer.bold(writer.italic(_write(match["strong_em"], writer, within))))
        elif kind == "bold":
            out.append(writer.bold(_write(match["strong"], writer, within)))
        elif kind == "italic":
            out.append(writer.italic(_write(match["em"], writer, within)))
        else:
            out.append(writer.link(_write(match["words"], writer, within), match["to"]))
    out.append(writer.text(line[at:]))
    return "".join(out)


def inline_html(line: str, link_style: str) -> str:
    """One line as HTML.

    Args:
        line: What the owner typed, with no line break.
        link_style: The ``style`` of a link, which a mail app would otherwise make blue on any background.
    """
    style = html.escape(link_style)
    return _write(
        line,
        _Writer(
            text=html.escape,
            bold=lambda words: f"<strong>{words}</strong>",
            italic=lambda words: f"<em>{words}</em>",
            link=lambda words, to: f'<a href="{html.escape(to)}" style="{style}">{words}</a>',
        ),
    )


def text_address(to: str) -> str:
    """Where a link goes, as the plain-text part says it: an email address without its ``mailto:``."""
    return to[len("mailto:") :] if to.lower().startswith("mailto:") else to


def _text_link(words: str, to: str) -> str:
    address = text_address(to)
    return words if words == address else f"{words} ({address})"


_PLAIN = _Writer(text=str, bold=str, italic=str, link=_text_link)


def inline_text(line: str) -> str:
    """One line for the plain-text part: no stars, and a link as `words (address)`."""
    return _write(line, _PLAIN)
