"""When a fact is worth saying, and the plain words for it."""

from __future__ import annotations

from dataclasses import dataclass, field

from shortlist.server.services.suggestions.facts import PLAYED_DAYS, RowFacts

FEWER_PEOPLE = "fewer_people"
REFRESH_DAYS = "refresh_days"
TURN_OFF = "turn_off"
NEW_AGENT_ROW = "new_agent_row"

#: The fewest facts before a rule speaks.
MIN_AGE_DAYS = 21
MIN_PEOPLE = 5
#: Below this share of a row's people playing from it, it is offered to fewer.
LOW_PLAY_SHARE = 0.2
UNCHANGED_DAYS = 14
WEEKLY = 7
#: Trending titles the libraries hold before a new row is worth proposing.
MIN_TRENDING_OWNED = 5


@dataclass(frozen=True)
class Candidate:
    kind: str
    collection_id: int | None
    title: str
    reason: str
    #: The counts behind the words, and what accepting needs.
    payload: dict = field(default_factory=dict)


def for_row(row: RowFacts) -> list[Candidate]:
    """What the rules say about one row. Turning it off and showing it to fewer people are never both offered."""
    if row.age_days < MIN_AGE_DAYS or row.people < MIN_PEOPLE:
        return []
    found = []
    counts = {"people": row.people, "played": row.played}
    if row.played == 0:
        found.append(
            Candidate(
                TURN_OFF,
                row.collection_id,
                f"Turn off {row.name}",
                f"{row.people} people have this row and nobody played anything from it in the last {PLAYED_DAYS} days.",
                counts,
            )
        )
    elif row.played < row.people * LOW_PLAY_SHARE:
        found.append(
            Candidate(
                FEWER_PEOPLE,
                row.collection_id,
                f"Show {row.name} to fewer people",
                f"{row.people} people have this row and {row.played} played something from it "
                f"in the last {PLAYED_DAYS} days.",
                counts,
            )
        )
    slow = row.refresh_days is not None and (row.refresh_days == 0 or row.refresh_days > WEEKLY)
    if slow and row.played and row.unchanged_days is not None and row.unchanged_days >= UNCHANGED_DAYS:
        found.append(
            Candidate(
                REFRESH_DAYS,
                row.collection_id,
                f"Refresh {row.name} weekly",
                f"Its titles have been the same for {row.unchanged_days} days.",
                {"days": row.unchanged_days, "refresh_days": WEEKLY},
            )
        )
    return found
