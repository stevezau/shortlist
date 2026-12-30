"""One or two sentences that say what a title is about, from the longer text a library or TMDB has for it."""

from __future__ import annotations

import re

from shortlist.engine.requests.offers import may_link

#: Whole sentences are added while they fit in the first. One sentence alone, or a cut one, may run to the second.
ABOUT_CHARS, LONGEST = 150, 200
#: A line shorter than this says too little ("New York, 1896."), so the next sentence goes with it.
_TOO_SHORT = 40
#: As much of a text as is read. Finding where its sentences end takes seconds on one of many thousands.
_MOST_READ = 1000
#: A cut is made at a comma, a semicolon or a dash when that keeps this much, and else at a word.
_KEEP = 120
_SHORT_FORMS = frozenset(
    {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "mt", "sgt", "capt", "col", "gen", "lt", "rev", "hon"}
    | {"vs", "etc", "inc", "ltd", "co", "no", "vol"}
)
#: The two long dashes, by their numbers: this file's own words use neither.
_DASHES = chr(0x2014) + chr(0x2013)
#: Where a sentence may end: its mark, any closing quote or bracket, then a space or the end.
_END = re.compile(r"[.!?\u2026][\"'\u201d\u2019)\]]*(?=\s|$)")
_PAUSE = re.compile(rf"[,;{_DASHES}]\s| - ")
#: What a row writes for a title it picked from one they watched: the title, then what the two share.
_LEAD = "Because you watched"
_FROM_A_ROW = re.compile(rf"{_LEAD} (?P<watched>.+?)(?:: | [{_DASHES}-] )more .+")


def _ends_a_sentence(text: str, at: int) -> bool:
    """Whether the mark at ``at`` ends a sentence, and is not the stop of "Mr.", of an initial or of "U.S."."""
    if text[at] != ".":
        return True
    last = re.search(r"[\w.]*$", text[:at])[0].rsplit(".", 1)[-1]
    # "J." and "U.S." are one letter before each stop.
    return not (last.lower() in _SHORT_FORMS or len(last) == 1)


def _cut(text: str) -> str:
    """``text``, which is too long, cut to at most `LONGEST` with "…" on its end: at a pause when one comes late
    enough, else at a word."""
    room = text[: LONGEST - 1]
    pauses = [found.start() for found in _PAUSE.finditer(room) if found.start() >= _KEEP]
    at = pauses[-1] if pauses else room.rfind(" ")
    kept = room[:at] if at > 0 else room
    return f"{kept.rstrip(' ,;:-' + _DASHES)}\u2026"


def about(text: str) -> str:
    """A line of ``text`` for under a title: its first sentences while they fit in about 150 characters, its first
    sentence alone up to 200, or that sentence cut with "…". "" for no text, or for one with a link in it.

    Only the first 1,000 characters are read."""
    text = " ".join("".join(c if c.isprintable() else " " for c in text[:_MOST_READ]).split())
    if may_link(text):
        return ""
    if len(text) <= ABOUT_CHARS:
        return text
    ends = [found.end() for found in _END.finditer(text) if _ends_a_sentence(text, found.start())] or [len(text)]
    if ends[0] > LONGEST:
        return _cut(text)
    taken = max([end for end in ends if end <= ABOUT_CHARS], default=ends[0])
    if taken < _TOO_SHORT and taken < len(text):
        following = next(end for end in [*ends, len(text)] if end > taken)
        return text[:following] if following <= LONGEST else _cut(text)
    return text[:taken]


def reason_parts(reason: str, watched: str = "") -> tuple[str, str]:
    """``reason`` as the words before the title they watched and that title, without the genres a row adds after
    it, which the email already shows beside the title. Any other reason, an AI's own words included, is
    returned whole with no title: where a title ends in a sentence nobody here wrote is not known. ``watched`` is
    the title behind a pick when that is on record, which marks it in a sentence with no genres too."""
    if watched and reason == f"{_LEAD} {watched}":
        return _LEAD, watched
    found = _FROM_A_ROW.fullmatch(reason)
    return (_LEAD, found["watched"]) if found else (reason, "")


def brief_reason(reason: str, watched: str = "") -> str:
    """`reason_parts` as one line."""
    return " ".join(part for part in reason_parts(reason, watched) if part)
