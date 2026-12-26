"""Accounts and the driver for the hub enforcement spot-check."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

FIXTURE = Path(__file__).parent.parent.parent.parent / "fixtures" / "pms_hubs_shared_account.json"


#: ratingKeys of the rows in the recording, by whose they are.
GUEST_ROWS = [624682, 624683, 624690, 624691]


@dataclass
class _Row:
    rating_keys: list[int] = field(default_factory=list)


@dataclass
class _Acct:
    """One account as the spot-check will encounter it."""

    name: str
    kind: str = "shared"
    labelled: bool = True  # does its share filter already carry our excludes?
    outcome: str = "clean"  # clean | raise | leak | no_token


def _drive_spot_check(accts: list[_Acct]):
    from types import SimpleNamespace

    from shortlist.engine.models import RunReport, UserProfile, UserType
    from shortlist.engine.pipeline import _verify_filters_enforced

    reads: list[str] = []
    people, roster, by_token = [], {}, {}
    for i, a in enumerate(accts):
        profile = UserProfile(
            username=a.name, plex_account_id=300 + i, user_type=UserType(a.kind) if a.kind else UserType.SHARED
        )
        people.append(profile)
        ours = f"label!=shortlist_{profile.slug}"
        roster[profile.plex_account_id] = SimpleNamespace(
            filters={"filterMovies": ours if a.labelled else "label!=Kids"}, restriction_profile=""
        )
        by_token[f"server-{profile.plex_account_id}"] = a

    def token_for_user(profile):
        token = f"server-{profile.plex_account_id}"
        return None if by_token[token].outcome == "no_token" else token

    def user_hubs(token, path="/hubs"):
        acct = by_token[token]
        reads.append(acct.name)
        if acct.outcome == "raise":
            raise ConnectionError("PMS unreachable")
        return json.loads(FIXTURE.read_text())["MediaContainer"]["Hub"] if acct.outcome == "leak" else []

    ctx = SimpleNamespace(
        config=SimpleNamespace(dry_run=False),
        plex=SimpleNamespace(user_hubs=user_hubs),
        token_for_user=token_for_user,
        unmanaged_account_ids=set(),
    )
    report = RunReport(started_at=None, dry_run=False)
    # `owned` belongs to nobody in this audience, so any hub we return reads as a leak.
    _verify_filters_enforced(ctx, people, roster, {"absent-person": _Row(GUEST_ROWS)}, True, report)
    return reads, report
