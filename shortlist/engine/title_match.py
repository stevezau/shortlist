"""Matching a title to the titles a person has watched, whatever year suffix or quote style it carries."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

_WHITESPACE = re.compile(r"\s+")
# Plex disambiguates same-named titles by ending them in the year: "Bluey (2018)".
_TRAILING_YEAR = re.compile(r"\s*\(((?:19|20)\d\d)\)$")
# Sources disagree by a year on when a title came out: a show's first-air year is the year it began or the year its
# first season finished, and a film's is its festival or its release year (see the notes in clients/tmdb.py).
_YEAR_SLACK = 1
_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})


def normalise_title(title: object) -> str:
    """The name titles are matched on: curly quotes straightened, spacing and case folded, a trailing year dropped."""
    return split_title(title)[0]


def split_title(title: object) -> tuple[str, int | None]:
    """A title as its ``normalise_title`` name and the year it ends in, if any."""
    text = _WHITESPACE.sub(" ", str(title or "").translate(_QUOTES)).strip().lower()
    found = _TRAILING_YEAR.search(text)
    if not found:
        return text, None
    return _TRAILING_YEAR.sub("", text) or text, int(found.group(1))


def title_words(text: str) -> str:
    """``text`` as its words: case and accents folded, punctuation and symbols read as single spaces.

    Only the combining accents U+0300-036F are dropped, so "Amélie" reads as "amelie" while the voicing marks of
    Japanese kana and the vowel signs of Indic scripts, which change the word, stay.
    """
    folded = unicodedata.normalize("NFKD", text).casefold()
    bare = unicodedata.normalize("NFC", "".join(c for c in folded if not "\u0300" <= c <= "\u036f"))
    # Unicode categories: letters, marks and numbers are word characters; everything else separates words.
    return " ".join("".join(c if unicodedata.category(c)[0] in "LMN" else " " for c in bare).split())


def _whole_year(year: object) -> int | None:
    return year if isinstance(year, int) and not isinstance(year, bool) else None


class TitleSet:
    """Titles to match proposals against, by name and, where both sides know one, by year.

    Plex ends a title in its year exactly when two titles share a name ("Doctor Who (2005)"), so a watched
    2005 series must not hide the 2023 one. A side without a year matches any year, so a missed match errs
    toward keeping the title: ``filter_candidates`` drops watched titles later by TMDB id.
    """

    def __init__(self, entries: Iterable[tuple[str, int | None]] = ()) -> None:
        self._years: dict[str, set[int | None]] = {}
        for title, year in entries:
            name, title_year = split_title(title)
            self._years.setdefault(name, set()).add(title_year or _whole_year(year))

    def matches(self, title: object, year: object = None) -> bool:
        """Whether ``title`` names one of these. Years must agree within a year when both are known."""
        name, title_year = split_title(title)
        proposed = title_year or _whole_year(year)
        return any(
            known is None or proposed is None or abs(known - proposed) <= _YEAR_SLACK
            for known in self._years.get(name, ())
        )
