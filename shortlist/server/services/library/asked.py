"""Reads "like The Matrix" and "without Inception" out of a search of the library, so neither is taken for a plot.

A wrong reading hides titles, so anything unsure stays as words, and the page shows each part read for the owner to
take off.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.engine.picking.title_match import title_words

#: Most words read as one name.
_NAME_WORDS = 10
#: Most titles a name such as "Star Wars" stands for.
_SERIES_MAX = 50
#: Most words after "without" that are looked for in what titles are about.
_ABOUT_WORDS = 3

_MARK = re.compile(
    r"(?P<break>,\s*|(?<!\S)but\s+|(?<!\S)and\s+)?(?<![\w'\u2019-])(?:"
    r"(?P<without>(?:not\s+(?:(?:any\s?thing|much)\s+)?|nothing\s+)like|not|no|without(?:\s+any)?|except(?:\s+for)?|excluding)"
    r"|(?P<like>(?:more\s+|just\s+|a\s+bit\s+|a\s+lot\s+)?like|similar\s+to))\s+(?=\S)",
    re.IGNORECASE,
)
_NEXT = re.compile(r"\s*(?:,|&|(?:and|or|nor)(?=\s))\s*(?=\S)", re.IGNORECASE)
#: What may follow a name. Anything else means the name goes on, or was never one.
_AFTER = re.compile(
    r"\s*(?:$|[,.;!?&]|(?:but|and|or|nor|with|without|not|no|from|that|which|rated|starring|please|except|excluding|"
    r"films?|movies?|shows?|series)\b)",
    re.IGNORECASE,
)
_YEAR = re.compile(r"\s+\(?((?:18|19|20)\d\d)\)?$")
_SHOW_ME = re.compile(r"\b(?:show|give|find|get)\s+(?:me|us)\b\s*", re.IGNORECASE)
_UNREAD = re.compile(r"(?:^|,|\bbut\b)\s*(?:(?:but|and)\s+)?(?:not|no|without)\b.*?(?=,|\band\b|$)", re.IGNORECASE)
_FILM_WORDS = re.compile(r"\b(?:films?|movies?)\b", re.IGNORECASE)
#: "show" alone is mostly a verb, or part of "talk show".
_SHOW_WORDS = re.compile(r"\b(?:tv\s+shows?|shows|(?:a|an|any|another)\s+show|(?:tv\s+)?series|tv)\b", re.IGNORECASE)
_ARTICLE = re.compile(r"^(?:the|a|an) ")
_THINGS = frozenset(
    {
        *("film", "films", "movie", "movies", "show", "shows", "series", "tv", "something"),
        *("anything", "things", "stuff", "title", "titles", "one", "ones"),
    }
)
_FILLER = _THINGS | frozenset(
    {
        *("a", "an", "the", "and", "or", "but", "i", "im", "m"),
        *("we", "want", "would", "to", "watch", "see", "find", "me", "some"),
        *("any", "good", "great", "best", "more", "that", "are", "is", "please"),
        *("in", "on", "my", "library", "with", "of", "similar"),
    }
)
#: Fewest letters in a name that may be a title spelled wrong.
_SPELLED_MIN = 5
#: Most names in one search looked for by spelling, which compares every title in the library.
_SPELLED_TRIES = 2
#: What says how long, old or good, and never what a story is about: "no longer than 2 hours", "but not too long".
_LIMITS = frozenset(
    {
        *("as", "longer", "more", "less", "later", "older", "earlier", "newer", "over", "under", "before", "after"),
        *("too", "long", "short", "old", "new", "good", "bad", "boring", "very", "so", "that", "really", "in", "on"),
        "from",
    }
)
#: Other names for a genre, and the names a server may list it under. The search box reads filters out of the same words
#: with `ALIASES` in web/src/lib/library-query.ts; a test keeps the two the same.
GENRE_ALIASES: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        ("sci-fi", "scifi", "sci fi", "sifi", "si-fi", "science fiction"),
        ("Science Fiction", "Sci-Fi & Fantasy", "Sci-Fi"),
    ),
    (("docs", "documentaries"), ("Documentary",)),
    (("kids", "children", "children's", "family"), ("Family", "Children", "Kids")),
    (("animated", "cartoons"), ("Animation",)),
    (("romantic",), ("Romance",)),
)


@dataclass(frozen=True)
class Part:
    """One thing read out of a search."""

    kind: Literal["like", "without", "media"]
    #: As the page names it.
    name: str
    #: Text that reads as this part again.
    text: str


@dataclass
class Asked:
    """A search as it was read. With no ``parts`` it is ``words`` alone, as typed."""

    words: str
    parts: list[Part] = field(default_factory=list)
    like: list[TitleRow] = field(default_factory=list)
    media: MediaType | None = None
    #: Titles to leave out: by TMDB id, so every copy goes, and by ratingKey.
    titles: set[tuple[MediaType, int]] = field(default_factory=set)
    rating_keys: set[int] = field(default_factory=set)

    def passes(self, row: TitleRow) -> bool:
        return (row.media, row.tmdb_id) not in self.titles and row.rating_key not in self.rating_keys

    def view(self) -> dict:
        """``words`` left to search for, and each part with the search that is left when it is taken off."""
        return {
            "words": self.words,
            "parts": [{"kind": part.kind, "name": part.name, "rest": self._rest(part)} for part in self.parts],
        }

    def _rest(self, gone: Part) -> str:
        # A comma before each part, because one is only read at the start, after a comma or after a kind of title.
        kept = [part.text for part in self.parts if part is not gone]
        return ", ".join(text for text in (self.words, *kept) if text)


def _plain(text: str) -> str:
    return _ARTICLE.sub("", title_words(text))


def _called(table: LibraryTable, name: str) -> tuple[list[TitleRow], list[TitleRow]]:
    """The titles called exactly ``name``, and every title with its words in the name."""
    wanted = _plain(name)
    rows = table.by_name(wanted, limit=_SERIES_MAX) if wanted else []
    return [row for row in rows if wanted in (_plain(row.title), _plain(_YEAR.sub("", row.title)))], rows


def titles_called(table: LibraryTable, name: str) -> list[TitleRow]:
    """The titles called exactly ``name``, only those of its year when it ends in one."""
    year = _YEAR.search(name)
    if year and (dated := [row for row in _called(table, name[: year.start()])[0] if row.year == int(year[1])]):
        return dated
    exact = _called(table, name)[0]
    # "Arrival" is not "The Arrival" when the library has both.
    return [row for row in exact if title_words(_YEAR.sub("", row.title)) == title_words(name)] or exact


def _titles(table: LibraryTable, name: str, *, series: bool) -> list[TitleRow]:
    """The titles called ``name``, and with ``series`` or when there are none, those that start with it."""
    year = _YEAR.search(name)
    if year and (dated := [r for r in _titles(table, name[: year.start()], series=False) if r.year == int(year[1])]):
        return dated
    wanted = _plain(name)
    exact, rows = _called(table, name)
    if exact and not series:
        return exact
    # "Star Wars" is no title's whole name. One word must be all there is before a colon, or "home" is Home Alone.
    one_word = " " not in title_words(name)
    begins = [
        row
        for row in rows
        if (_plain(row.title.split(":")[0]) == wanted if one_word else _plain(row.title).startswith(f"{wanted} "))
    ]
    return [*exact, *(row for row in begins if row not in exact)]


def _genre_names(table: LibraryTable) -> dict[str, set[str]]:
    """Every way of typing a genre this library has, as its words, and the genres it means."""
    genres = table.genre_names()
    names: dict[str, set[str]] = {}
    for typed, listed in GENRE_ALIASES:
        if meant := set(listed) & set(genres):
            for name in typed:
                names.setdefault(title_words(name), set()).update(meant)
    for genre in genres:
        name = title_words(genre)
        for typed_name in (name, f"{name[:-1]}ies" if name.endswith("y") else f"{name}s"):
            names.setdefault(typed_name, set()).add(genre)
    return names


def _names(text: str) -> list[str]:
    """What the start of ``text`` may name, longest first."""
    ends = [match.end() for match in re.finditer(r"\S+", text)][:_NAME_WORDS]
    # "matrix," and "matrix?" end at their last letter, and "Wall-E" or "M*A*S*H" is one word.
    found = [text[:end].rstrip(" ,.;!?") for end in reversed(ends)]
    return [name for name in dict.fromkeys(found) if name and _AFTER.match(text[len(name) :])]


class _Reader:
    def __init__(self, table: LibraryTable, text: str):
        self.table, self.text = table, text
        self.genres = _genre_names(table)
        self.asked = Asked(text)
        self.spelled = 0

    def read(self) -> Asked:
        kept, at, opened = [], 0, True
        search_from = 0
        while mark := _MARK.search(self.text, search_from):
            before = self.text[at : mark.start()]
            starts = bool(mark["break"] and mark["break"].strip().lower() != "and")
            follows = opened and not before.strip()
            sure = starts or follows or (mark["like"] and mark["like"].lower().startswith("similar"))
            alone = not self.asked.parts and not before.strip()
            end = self._part(mark, alone) if sure or self._ends_in_a_kind(before) else None
            if end is None:
                search_from = mark.end()
                continue
            kept.append(before)
            at = search_from = end
            opened = True
        if not self.asked.parts:
            return self.asked
        self._leave([*kept, self.text[at:]])
        return self.asked

    def _ends_in_a_kind(self, before: str) -> bool:
        """Whether "like" or "without" after ``before`` is about titles: "comedies like", never "talking like"."""
        words = title_words(before)
        last = words.rsplit(" ", 1)[-1]
        if last in _THINGS:
            return True
        return any(words == ending or words.endswith(f" {ending}") for ending in self.genres)

    def _part(self, mark: re.Match[str], alone: bool) -> int | None:
        """Read what follows ``mark``, and any names joined to it. Returns where it ends, or None if it says nothing.

        ``alone`` is that nothing was said before it: "no escape" is then a title the library lacks, not a thing to
        leave out.
        """
        at, end = mark.end(), None
        # "no zombies" names a thing in a story. "not scary" is only sure to be one after "but" or a comma.
        mark_word = (mark["without"] or "").lower()
        about = _ABOUT_WORDS if not mark_word.startswith("not") else 1 if mark["break"] else 0
        if alone:
            about = 0
        while True:
            left = self.text[at:]
            length = self._like(left) if mark["like"] else self.without(left, about, said=mark_word)
            if length is None:
                break
            end = at + length
            more = _NEXT.match(self.text, end)
            if more is None:
                break
            at = more.end()
        return end

    def _like(self, text: str) -> int | None:
        names = _names(text)
        for name in names:
            if rows := _titles(self.table, name, series=False):
                return self._liked(rows, name)
        # A title spelled wrong. Only the name up to the next joining word, or half a sentence would be one.
        if names and len(names[-1]) >= _SPELLED_MIN and self.spelled < _SPELLED_TRIES:
            self.spelled += 1
            if rows := self.table.by_close_name(names[-1], limit=1):
                return self._liked(rows, names[-1])
        return None

    def _liked(self, rows: list[TitleRow], name: str) -> int:
        self.asked.like += rows
        # The title itself is not an answer to what is like it.
        self.asked.titles |= {(row.media, row.tmdb_id) for row in rows}
        self._add("like", rows, name)
        return len(name)

    def without(self, text: str, about: int, *, said: str) -> int | None:
        """Leave out what the start of ``text`` names. Returns where the name ends, or None if it names nothing here.

        ``about`` is the most words that may name a thing in a story and not a title, genre or person.
        ``said`` is the word before it: "no zombies" means zombies, also when a title is called that."""
        names = _names(text)
        for name in names:
            if genres := sorted(self.genres.get(_plain(name), ())):
                every, rest = self.table.passing(), self.table.passing(without_genres=genres)
                self.asked.rating_keys |= every - rest
                # "kids" can be two genres. Named as typed then, or the tag tells half of what is left out.
                self._add("without", genres[0] if len(genres) == 1 else name, name)
                return len(name)
            rows = _titles(self.table, name, series=True)
            # "not as good" is no word on As Good as It Gets. "Without bad boys" does mean all of them.
            if said.startswith("no") and _plain(name).split(" ")[0] in _LIMITS:
                rows = [row for row in rows if _plain(row.title) == _plain(name)]
            # "no wizards" is about wizards, though one title starts "Wizards:".
            if rows and (" " in name or not about or any(_plain(row.title) == _plain(name) for row in rows)):
                self.asked.titles |= {(row.media, row.tmdb_id) for row in rows}
                if said == "no" and about and " " not in name:
                    self.asked.rating_keys |= self.table.with_phrase(name)
                self._add("without", rows, name)
                return len(name)
            if " " in name and (keys := self.table.with_phrase(name, people=True)):
                self.asked.rating_keys |= keys
                self._add("without", name, name)
                return len(name)
        for name in names:
            words = _plain(name).split()
            if (
                0 < len(words) <= about
                and words[0] not in _LIMITS
                and (keys := self.table.with_phrase(" ".join(words)))
            ):
                self.asked.rating_keys |= keys
                self._add("without", name, name)
                return len(name)
        return None

    def _add(self, kind: Literal["like", "without"], found: Sequence[TitleRow] | str, typed: str) -> None:
        if isinstance(found, str):
            name = found
        else:
            exact = _plain(found[0].title) == _plain(typed) or len(found) == 1
            name = found[0].title if exact else typed
        self.asked.parts.append(Part(kind, name, f"{kind} {typed}"))

    def _leave(self, pieces: list[str]) -> None:
        """Keep the words that say something, and "films" or "shows" as a part of their own."""
        ends = re.compile(r"^(?:(?:but|and|or)\b|[\s,.;!?])+|(?:\b(?:but|and|or)|[\s,.;!?])+$", re.IGNORECASE)
        if self.asked.like:
            # "but not as scary", unread: searching for it would find what is scary.
            pieces = [_UNREAD.sub("", piece) for piece in pieces]
        words = " ".join(filter(None, (ends.sub("", " ".join(piece.split())) for piece in pieces)))
        words = _SHOW_ME.sub("", words)
        films, shows = _FILM_WORDS.search(words), _SHOW_WORDS.search(words)
        if bool(films) is not bool(shows):
            self.asked.media = MediaType.MOVIE if films else MediaType.SHOW
            self.asked.parts.append(Part("media", *(("Films", "films") if films else ("Shows", "shows"))))
            words = " ".join((_FILM_WORDS if films else _SHOW_WORDS).sub(" ", words).split())
        self.asked.words = "" if all(word in _FILLER for word in title_words(words).split()) else words


def read(table: LibraryTable, words: str) -> Asked:
    """``words`` as titles to be like, things to leave out, and the words left. Reads the library copy only."""
    # A title that has all the words is what was typed: "Not Another Teen Movie", "Like Mike".
    if _MARK.search(words) is None or table.by_name(words, limit=1):
        return Asked(words)
    return _Reader(table, words).read()


def leaving_out(table: LibraryTable, names: Sequence[str]) -> tuple[Asked, tuple[str, ...]]:
    """What "without" each of ``names`` leaves out: a title, a genre, a person or a thing in the story. Beside it, the
    names that mean something this library has."""
    reader = _Reader(table, "")
    known = [name for name in names if reader.without(name, _ABOUT_WORDS, said="without") is not None]
    return reader.asked, tuple(known)
