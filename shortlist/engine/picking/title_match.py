"""Deciding whether two titles name one work: a proposal against what a person has watched, and a TMDB search
hit against the title that was asked for."""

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


def split_title(title: object) -> tuple[str, int | None]:
    """The name titles are matched on (curly quotes straightened, spacing and case folded, a trailing year
    dropped), and that year, if any."""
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


def release_year(item: dict) -> int | None:
    """The year a TMDB list item (a film or a show) came out, or None when TMDB has no date for it."""
    stamp = str(item.get("release_date") or item.get("first_air_date") or "")[:4]
    return int(stamp) if len(stamp) == 4 and stamp.isdigit() else None


_ARTICLES = frozenset({"the", "a", "an"})
_NUMBER_WORDS = {
    word: str(number)
    for number, word in enumerate(
        (
            *("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"),
            *("eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen"),
            *("nineteen", "twenty"),
        )
    )
}
_SUBTITLE = re.compile(r"\s*:\s*|\s+-\s+")


def _fold(title: str, *, numbers: bool = True) -> str:
    """A title as comparable words: no accents, case, punctuation or articles; "&" is "and"; numbers are digits
    (unless ``numbers`` is off)."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", title) if not unicodedata.combining(c))
    plain = re.sub(r"['\u2019]", "", plain.casefold().replace("&", " and "))
    words = re.sub(r"[^\w\s]", " ", plain).split()
    return " ".join((_NUMBER_WORDS.get(w, w) if numbers else w) for w in words if w not in _ARTICLES)


def _main_title(title: str) -> str:
    return _fold(_SUBTITLE.split(title, maxsplit=1)[0])


def _title_closeness(asked: str, name: str, *, original: bool = False) -> int:
    """How well one title name matches the asked one: 3 the same (``exact``), then looser: 2 the same once number
    words are digits, or one contains the other with a small length gap, 1 the same before a subtitle
    ("Rogue One" / "Rogue One: A Star Wars Story"). 0 is not the same. An original-language name is never exact."""
    want, got = _fold(asked), _fold(name)
    if not want or not got:
        return 0
    if _fold(asked, numbers=False) == _fold(name, numbers=False):
        return 2 if original else 3
    if want == got:
        return 2
    shorter, longer = sorted((want, got), key=len)
    if shorter in longer and (len(longer) - len(shorter)) <= 0.3 * len(longer):
        return 2
    main = _main_title(asked)
    return 1 if main and main == _main_title(name) else 0


def _match_rank(asked: str, year: int | None, hit: dict) -> tuple[int, int] | None:
    """How well a TMDB hit is the title asked for, or None when it is not that title.

    TMDB's search returns something for almost any words, so its top result can be anything ("The Italian Job"
    resolved to a docuseries). An exact title match needs no year, but when both sides have one they may differ
    by 1. Any looser match (a subtitle, containment, number words, an original-language name) is only believed
    when both sides HAVE a year and they agree within 1. Better is lower, for ``min``.
    """
    closeness = max(
        _title_closeness(asked, str(hit.get(field) or ""), original=field.startswith("original"))
        for field in ("title", "name", "original_title", "original_name")
    )
    if closeness == 0:
        return None
    hit_year = release_year(hit)
    if year is None or hit_year is None:
        return (-closeness, 0) if closeness == 3 else None
    gap = abs(hit_year - year)
    return (-closeness, gap) if gap <= 1 else None


def best_match(results: list[dict], asked: str, year: object) -> dict | None:
    """The search result that IS the asked title, or None when none of them is (`_match_rank`)."""
    year = _whole_year(year)
    ranked = [(rank, i, hit) for i, hit in enumerate(results) if (rank := _match_rank(asked, year, hit)) is not None]
    return min(ranked, key=lambda r: (r[0], r[1]))[2] if ranked else None
