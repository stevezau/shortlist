"""Wording helpers for sentences the server writes for a person."""

from __future__ import annotations

import re
from collections.abc import Sequence

# Emoji, and the joiners and variation marks between them. The built-in font has none, so each is drawn as an empty box.
_EMOJI = re.compile(r"[\U0001f000-\U0001faff\u2600-\u27bf\u2b00-\u2bff\u200d\ufe0f\u20e3\U000e0020-\U000e007f]")


def join_names(names: Sequence[str]) -> str:
    """``names`` as they read in a sentence: "a", "a and b", "a, b and c".

    Args:
        names: At least one name.

    Returns:
        The joined list.
    """
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def count_of(number: int, noun: str, plural: str = "") -> str:
    """ "1 row", "1,204 rows", "2 people": a count as it reads in a sentence.

    Args:
        number: How many.
        noun: The singular.
        plural: The plural, when adding "s" is not it.
    """
    return f"{number:,} {noun if number == 1 else plural or f'{noun}s'}"


def without_emoji(text: str) -> str:
    """``text`` as the built-in font can draw it."""
    return " ".join(_EMOJI.sub("", text).split())
