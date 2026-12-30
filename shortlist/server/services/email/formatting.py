"""The simple formatting an owner may type in their own words.

Inside a line: `**bold**`, `*italic*`, `[words](https://example.com)` and a bare `https://` address. A whole line:
`- ` starts a list item, `## ` a heading, `> ` a line of a highlight box, `---` is a divider, a line of nothing but
links is a row of buttons, and a line of up to three `![what it shows](https://example.com/a.jpg)` is pictures.
A line written `-> words <-` is centred, `-> words ->` sits on the right and `<- words ->` reaches both edges.
Lines written `| a | b |` are a table, whose cells take all of the above inside a line, pictures, and `<br>` for a
line break. An empty line between two lines is room in the email.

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
_ADDRESS = r"[^\s()<>\"'*\[\]]+"
_LINK = rf"\[(?P<words>[^\[\]]+)\]\((?P<to>(?:https?://|mailto:){_ADDRESS})\)"
# A star opens only before a word and closes only after one, and never in the middle of a word.
_TOKEN = re.compile(
    # A picture in the middle of a sentence is not drawn, and is not half a link either: it stays as typed.
    r"(?P<typed>!\[[^\[\]]*\]\([^\s()]*\))"
    rf"|(?P<link>{_LINK})"
    rf"|(?P<bare>https?://{_ADDRESS})"
    r"|(?P<bold>(?<![\w*])\*\*(?=[^\s*])(?P<strong>.+?)(?<=[^\s*])\*\*(?![\w*]))"
    r"|(?P<italic>(?<![\w*])\*(?=[^\s*])(?P<em>[^*]+?)(?<=\S)\*(?![\w*]))",
    re.IGNORECASE,
)
#: What an address may not end with when it stands alone in a sentence.
_TRAILING = ".,;:!?"
_ONE_LINK = re.compile(_LINK, re.IGNORECASE)
# A picture is read by the mail app of whoever gets the email, which shows only one it can fetch safely.
_PICTURE = rf"!\[(?P<alt>[^\[\]]*)\]\((?P<src>https://{_ADDRESS})\)"
_ONE_PICTURE = re.compile(
    rf"{_PICTURE}|\[{_PICTURE.replace('<alt>', '<alt2>').replace('<src>', '<src2>')}\]"
    rf"\((?P<to>(?:https?://|mailto:){_ADDRESS})\)",
    re.IGNORECASE,
)
_ROW = re.compile(r"\|(?P<cells>.*)\|")
_UNDER_HEADER = re.compile(r"\|(?:\s*:?-+:?\s*\|)+")
LEFT, CENTER, RIGHT, JUSTIFY = "left", "center", "right", "justify"
#: A whole line between two arrows sits where they point: both inwards, both to the right, or both outwards.
_PLACED = re.compile(r"(?P<open>->|<-)\s+(?P<words>\S(?:.*\S)?)\s+(?P<close>->|<-)")
_PLACES = {("->", "<-"): CENTER, ("->", "->"): RIGHT, ("<-", "->"): JUSTIFY}
#: The most pictures on one line, and the most columns in a table.
MAX_PICTURES, MAX_COLUMNS = 3, 4
#: The one piece of HTML a table's cell may hold, as a line break.
_BREAK = "<br>"
_HEADING = re.compile(r"#{1,6} +(?P<words>.*\S)")
_DIVIDER = re.compile(r"-{3,}")
_WHOLLY_BOLD = re.compile(r"\*\*[^*]+\*\*")

PARAGRAPH, LIST, HEADING, BOX, DIVIDER, BUTTONS = "paragraph", "list", "heading", "box", "divider", "buttons"
PICTURES, TABLE, SPACE = "pictures", "table", "space"
#: The most empty lines in a row that are kept.
MAX_EMPTY_LINES = 3
#: What starts every line of a block that runs over several lines.
_MARKS = {LIST: "- ", BOX: "> "}


@dataclass(frozen=True)
class Picture:
    #: What it shows, for somebody who cannot see it.
    alt: str
    src: str
    #: Where pressing it goes, "" for nowhere.
    to: str = ""


@dataclass(frozen=True)
class Block:
    """One paragraph, heading or divider, the lines of one list or highlight box, one row of buttons or of
    pictures, or one table."""

    kind: str = PARAGRAPH
    #: What was typed, without the mark that made it this kind. A divider has none, and room has one empty line
    #: for each line of it.
    lines: tuple[str, ...] = ()
    #: For buttons: each one's words and where it goes.
    links: tuple[tuple[str, str], ...] = ()
    pictures: tuple[Picture, ...] = ()
    #: For a table: every row holds the same number of cells, as typed. ``header``: the first row names the columns.
    rows: tuple[tuple[str, ...], ...] = ()
    header: bool = False
    #: For a table with a header: ``left``, ``center`` or ``right`` for each column.
    align: tuple[str, ...] = ()
    #: Where a paragraph, a heading, a row of buttons or a picture sits on its line. Only a paragraph is
    #: ``justify``.
    place: str = LEFT


def placed(line: str) -> tuple[str, str]:
    """``line`` without the arrows that place it, and where they place it: `-> words <-` in the middle,
    `-> words ->` on the right, `<- words ->` to both edges. Any other line is as typed, on the left."""
    found = _PLACED.fullmatch(line.strip())
    place = _PLACES.get((found["open"], found["close"])) if found else None
    return (found["words"], place) if found and place else (line, LEFT)


def _unstretched(place: str) -> str:
    """Where something that is not a paragraph sits: nothing but a paragraph's words reach both edges."""
    return LEFT if place == JUSTIFY else place


def _align(dashes: str) -> str:
    """Where a column sits, from its cell of the line under a table's header: `:---:` or `---:`, else left."""
    dashes = dashes.strip()
    if dashes.endswith(":"):
        return CENTER if dashes.startswith(":") else RIGHT
    return LEFT


def pictures(line: str) -> tuple[Picture, ...]:
    """The pictures of a line that holds one to three of them and nothing else, or none."""
    found = tuple(
        Picture(match["alt"] or match["alt2"] or "", match["src"] or match["src2"], match["to"] or "")
        for match in _ONE_PICTURE.finditer(line)
    )
    return found if 0 < len(found) <= MAX_PICTURES and not _ONE_PICTURE.sub("", line).strip() else ()


def cell_lines(cell: str) -> list[str]:
    """The lines of one cell of a table, which `<br>` breaks."""
    return [line.strip() for line in cell.split(_BREAK) if line.strip()]


def _table(lines: list[str]) -> Block:
    """Lines that are all `| a | b |` as one table: as many columns as its first row, four at most."""
    header = len(lines) > 1 and _UNDER_HEADER.fullmatch(lines[1]) is not None
    typed = [
        [cell.strip() for cell in line[1:-1].split("|")] for n, line in enumerate(lines) if not (header and n == 1)
    ]
    columns = min(len(typed[0]), MAX_COLUMNS)
    rows = tuple(tuple((row + [""] * columns)[:columns]) for row in typed)
    align = [_align(dashes) for dashes in lines[1][1:-1].split("|")] if header else []
    return Block(TABLE, rows=rows, header=header, align=tuple((align + [LEFT] * columns)[:columns]))


def only_links(line: str) -> tuple[tuple[str, str], ...]:
    """The links of a line that holds nothing else, or none."""
    links = tuple((match["words"], match["to"]) for match in _ONE_LINK.finditer(line))
    return links if links and not _ONE_LINK.sub("", line).strip() else ()


def blocks(text: str) -> list[Block]:
    """``text`` as what the owner meant by each line. Lines of a list or a highlight box in a row are one block.

    An empty line between two of them is room, up to three lines of it, and it ends a list, a box or a table. Empty
    lines before the first or after the last are nothing.
    """
    found: list[Block] = []
    rows: list[str] = []
    empty = 0
    for line in text.splitlines():
        if not line.strip():
            empty += 1
            if rows:
                found.append(_table(rows))
                rows = []
            continue
        if empty and found:
            found.append(Block(SPACE, ("",) * min(empty, MAX_EMPTY_LINES)))
        empty = 0
        if _ROW.fullmatch(line):
            rows.append(line)
            continue
        if rows:
            found.append(_table(rows))
            rows = []
        kind = next((kind for kind, mark in _MARKS.items() if line.startswith(mark) and line[len(mark) :].strip()), "")
        if kind:
            item = line[len(_MARKS[kind]) :].strip()
            if found and found[-1].kind == kind:
                found[-1] = Block(kind, (*found[-1].lines, item))
            else:
                found.append(Block(kind, (item,)))
            continue
        # A list item or a line of a box between arrows is a paragraph that starts with its mark.
        inner, place = placed(line)
        if heading := _HEADING.fullmatch(inner):
            # The arrows go round the whole line or round the heading's words.
            words, inside = placed(heading["words"])
            found.append(Block(HEADING, (words,), place=_unstretched(inside if place == LEFT else place)))
        elif _DIVIDER.fullmatch(line):
            found.append(Block(DIVIDER))
        elif links := only_links(inner):
            found.append(Block(BUTTONS, links=links, place=_unstretched(place)))
        elif shown := pictures(inner):
            found.append(Block(PICTURES, pictures=shown, place=_unstretched(place)))
        else:
            found.append(Block(lines=(inner,), place=place))
    if rows:
        found.append(_table(rows))
    return found


def wholly_bold(line: str) -> bool:
    """Whether the whole line is one run of bold, as the first line of a highlight box often is."""
    return _WHOLLY_BOLD.fullmatch(line) is not None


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
        if kind in inside or kind == "typed" or (kind == "bare" and "link" in inside):
            continue
        out.append(writer.text(line[at : match.start()]))
        at = match.end()
        within = inside | {kind}
        if kind == "bold":
            out.append(writer.bold(_write(match["strong"], writer, within)))
        elif kind == "italic":
            out.append(writer.italic(_write(match["em"], writer, within)))
        elif kind == "link":
            out.append(writer.link(_write(match["words"], writer, within), match["to"]))
        else:
            address = match["bare"].rstrip(_TRAILING)
            out.append(writer.link(writer.text(address), address))
            at = match.start() + len(address)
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
