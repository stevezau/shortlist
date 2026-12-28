"""Search the documentation shipped with this version, for Ask Shortlist."""

from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from shortlist.engine.library.table import match_expression

#: Every docs page in one file, from scripts/build_llms_full.py. The image copies it beside the code.
DOCS = Path(__file__).parents[3] / "docs" / "llms-full.txt"
#: Pages for people still choosing a tool. They repeat the guides in broader words and crowd out the page that helps.
_FOR_NEWCOMERS = re.compile(r"https://[^/]+/(plex-[\w-]+/|improve-plex-recommendations/)?")
SITE = "https://shortlistapp.dev/"
_LINK = re.compile(re.escape(SITE) + r"[^\s)>\]\"'*]*")
MAX_PARTS = 5
_PART_CHARS = 2_000
_PAGE = re.compile(r"^# (.+)\nSource: (https://\S+)\n", re.MULTILINE)
_HEADING = re.compile(r"^#{2,3} (.+?)(?: \{#([\w-]+)\})?\n", re.MULTILINE)


@dataclass(frozen=True)
class DocPart:
    """A section of a docs page, or a piece of one when the section is long."""

    page: str
    heading: str
    url: str
    text: str


def anchor(heading: str) -> str:
    """The heading id GitHub Pages actually produces, checked against the deployed HTML.

    Derived by fetching all 24 published pages and diffing their real `<h*, id=...>` values against
    this function, because the obvious sources are both wrong here. The stock `kramdown` gem DELETES
    underscores (`source_viewed_at` -> `sourceviewedat`), and trusting it cost a live regression:
    two correct anchors in the split reference were "fixed" into two broken ones. GitHub Pages runs
    kramdown with the GFM parser, which KEEPS them.

    The other detail worth keeping, and the one a tidier regex gets wrong: runs are not collapsed.
    Deleting a character that sat between two spaces leaves two spaces, and each becomes its own
    hyphen — "Requests (Radarr / Sonarr, or Overseerr)" is `requests-radarr--sonarr-or-overseerr`.

    Re-derive it the same way if it ever drifts: compare against the deployed site, never against a
    local markdown library.
    """
    # The slug comes from the RENDERED text, so inline code and link markup go first.
    heading = re.sub(r"`([^`]*)`", r"\1", heading)
    heading = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    heading = re.sub(r"^[^a-zA-Z]+", "", heading)
    heading = re.sub(r"[^a-zA-Z0-9 _-]", "", heading)
    return heading.replace(" ", "-").lower()


def _split(pattern: re.Pattern, text: str) -> list[tuple[re.Match | None, str]]:
    """``text`` cut before each match: what came before the first one, then each match with what follows it."""
    found = list(pattern.finditer(text))
    ends = [match.start() for match in found[1:]] + [len(text)]
    before = text[: found[0].start()] if found else text
    return [(None, before), *((match, text[match.end() : end]) for match, end in zip(found, ends, strict=False))]


def _pieces(text: str) -> list[str]:
    """``text`` in pieces of about ``_PART_CHARS``, cut between lines."""
    pieces = [""]
    for line in text.strip().removesuffix("\n---").splitlines(keepends=True):
        if pieces[-1] and len(pieces[-1]) + len(line) > _PART_CHARS:
            pieces.append("")
        pieces[-1] += line
    return [piece.strip() for piece in pieces if piece.strip()]


@cache
def parts() -> tuple[DocPart, ...]:
    """Every part of the docs for someone running Shortlist, or none when this install came without them."""
    if not DOCS.is_file():
        return ()
    found = []
    for page, body in _split(_PAGE, DOCS.read_text(encoding="utf-8"))[1:]:
        title, address = page.groups()
        if _FOR_NEWCOMERS.fullmatch(address):
            continue
        for section, text in _split(_HEADING, body):
            heading = section[1] if section else title
            url = f"{address}#{section[2] or anchor(heading)}" if section else address
            found.extend(DocPart(title, heading, url, piece) for piece in _pieces(text))
    return tuple(found)


def search(words: str) -> list[DocPart]:
    """The parts that best match any of ``words``, best first."""
    query = match_expression(words)
    if not query:
        return []
    everything = parts()
    # Built for each search: it takes about 20 ms, and nothing is shared between threads.
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE docs USING fts5(page, heading, text, tokenize='porter unicode61')")
        db.executemany(
            "INSERT INTO docs(rowid, page, heading, text) VALUES (?, ?, ?, ?)",
            ((number, part.page, part.heading, part.text) for number, part in enumerate(everything)),
        )
        best = db.execute(
            "SELECT rowid FROM docs WHERE docs MATCH ? ORDER BY bm25(docs, 2, 4, 1) LIMIT ?", (query, MAX_PARTS)
        ).fetchall()
    return [everything[number] for (number,) in best]


def only_real_links(answer: str) -> str:
    """``answer`` with every docs link that no search returns cut back to its page, or to the front page.

    The model can invent an address, or be talked by a title or a name into spelling out what it read in one.
    """
    real = {part.url for part in parts()}
    real |= {url.partition("#")[0] for url in real}

    def checked(link: re.Match) -> str:
        url = link[0].rstrip(".,;:")
        page = url.partition("#")[0]
        kept = url if url in real else page if page in real else SITE
        return kept + link[0][len(url) :]

    return _LINK.sub(checked, answer)
