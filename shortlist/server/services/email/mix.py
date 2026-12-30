"""Which of a person's ranked titles one part of the email holds, when it may hold movies and shows.

The ranking decides, unless the owner asked for one of each (``email.one_of_each``): then a part of two or more that
would be all movies or all shows gives its last place to the best of the other kind, when the person has one.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

#: ``email.media``: what kinds of title the email holds.
BOTH, MOVIE, SHOW = "both", "movie", "show"
KINDS = (BOTH, MOVIE, SHOW)


def top[T, R](
    ranked: Sequence[T],
    count: int,
    *,
    kind: Callable[[T], object],
    usable: Callable[[T], R | None],
    mix: bool,
) -> list[R]:
    """The first ``count`` of ``ranked`` that are usable, best first.

    Args:
        ranked: Every title that may be offered, best first.
        count: The most to return.
        kind: Whether a title is a film or a show.
        usable: What is sent for a title, or None for one that cannot be sent. It may cost a lookup, so it is
            asked of no more titles than it takes.
        mix: Give the last place to the best title of the other kind when the rest are all one kind.
    """
    chosen: list[tuple[T, R]] = []
    at = 0
    while at < len(ranked) and len(chosen) < count:
        found = usable(ranked[at])
        if found is not None:
            chosen.append((ranked[at], found))
        at += 1
    if mix and count >= 2 and len(chosen) == count and len({kind(title) for title, _ in chosen}) == 1:
        only = kind(chosen[0][0])
        for title in ranked[at:]:
            if kind(title) != only and (found := usable(title)) is not None:
                chosen[-1] = (title, found)
                break
    return [found for _, found in chosen]
