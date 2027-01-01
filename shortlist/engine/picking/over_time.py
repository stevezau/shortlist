"""Night-to-night controls on an AI row (#138): no repeats within N days, and keep-out rows.

Pure functions over a history the adapter supplies; nothing here reads the database or Plex.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Set
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Protocol

from shortlist.engine.models import Candidate, MediaType, OverTime, TitleKey


class PickHistory(Protocol):
    """What rows showed on earlier real runs, read by the adapter from its own records."""

    def first_shown_since(self, user_slug: str, row_slug: str, since: date) -> set[TitleKey]:
        """Titles whose FIRST real-run appearance for (user, row) is on or after ``since``."""
        ...

    def latest(self, user_slug: str, row_slug: str) -> set[TitleKey]:
        """The picks of the newest real run that wrote (user, row); empty when there is none."""
        ...


@dataclass(frozen=True)
class ExclusionResult:
    kept: list[Candidate]
    dropped: int
    skipped: bool  # True when exclusions were ignored to avoid emptying the row
    ignored: bool = False  # True when nothing they allow was left: every title kept is an excluded one


def excluded_titles(
    over_time: OverTime,
    *,
    user_slug: str,
    row_slug: str,
    today: date,
    history: PickHistory | None,
    built_this_run: Mapping[tuple[str, str], set[TitleKey]],
) -> set[TitleKey]:
    """Cooldown titles plus avoid-rows titles."""
    excluded: set[TitleKey] = set()
    if over_time.repeat_cooldown_days is not None and history is not None:
        since = today - timedelta(days=over_time.repeat_cooldown_days)
        excluded |= history.first_shown_since(user_slug, row_slug, since)
    for avoid_slug in over_time.avoid_rows:
        if avoid_slug == row_slug:
            continue
        built = built_this_run.get((user_slug, avoid_slug))
        if built is not None:
            excluded |= built
        elif history is not None:
            excluded |= history.latest(user_slug, avoid_slug)
    return excluded


def apply_exclusions(
    candidates: list[Candidate],
    excluded: set[TitleKey],
    *,
    at_least: int = 0,
    carried: Collection[TitleKey] = (),
    finished: Set[tuple[int, MediaType]] = frozenset(),
    finished_room: int = 0,
    fill_only: bool = False,
) -> ExclusionResult:
    """Drop excluded candidates, keeping order. If that would leave nothing, ignore the exclusions. If it would
    leave the row fewer than ``at_least``, ``carried`` included, the best excluded ones follow the rest until it has
    that many. At most ``finished_room`` of the ``finished`` titles count or come back: the row's watched share drops
    the rest. With ``fill_only``, nothing left is not a reason to ignore them all: only what reaches ``at_least``
    comes back."""
    if not excluded:
        return ExclusionResult(kept=candidates, dropped=0, skipped=False)
    kept = [c for c in candidates if c.key not in excluded]
    if not kept and not fill_only:
        return ExclusionResult(kept=candidates, dropped=0, skipped=bool(candidates), ignored=bool(candidates))
    in_row = [*carried, *(c.key for c in kept)]
    done = sum(key in finished for key in in_row)
    short_by = at_least - (len(in_row) - done) - min(done, finished_room)
    back: list[Candidate] = []
    for candidate in candidates:
        if len(back) >= short_by:
            break
        if candidate.key not in excluded:
            continue
        if candidate.key in finished:
            if done >= finished_room:
                continue
            done += 1
        back.append(candidate)
    kept += back
    return ExclusionResult(
        kept=kept,
        dropped=len(candidates) - len(kept),
        skipped=bool(back),
        ignored=bool(back) and len(back) == len(kept),
    )
