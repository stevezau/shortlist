"""Thread pool helpers for the engine."""

from __future__ import annotations

import contextvars
from collections.abc import Callable, Sequence
from concurrent.futures import Executor


def map_in_context[T, R](pool: Executor, fn: Callable[[T], R], items: Sequence[T]) -> list[R]:
    """``fn`` over ``items`` on ``pool``, in order, each call in a copy of the caller's context.

    A pool thread starts with an empty context, so a warning logged there would lose the run it belongs to
    (the run's Log tab keeps only records tagged with it). The copies are made here, on the caller's thread:
    a ``copy_context()`` inside the mapped call would copy the worker's empty one.
    """
    contexts = [contextvars.copy_context() for _ in items]
    return list(pool.map(lambda context, item: context.run(fn, item), contexts, items))
