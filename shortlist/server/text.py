"""Wording helpers for sentences the server writes for a person."""

from __future__ import annotations

from collections.abc import Sequence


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
