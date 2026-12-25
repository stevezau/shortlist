"""`unhidden_rows_on_home` against a RECORDED real PMS `/hubs` response.

The canary that answers "Plex stored our filter — is it actually applying it?". Every case here
replays `tests/fixtures/pms_hubs_shared_account.json`, captured from a real server on 2026-08-18
with a shared account's own token, rather than a hand-built hub list: the detector's whole job is to
read a shape this repo does not control, and a mock would only prove it reads the shape I imagined.

The clean case is the weak half — a detector that always returned `[]` would pass it. The one that
matters is `test_it_fires_when_another_persons_row_is_on_this_home`, which replays the SAME real
response and re-attributes it, and is the offline twin of the live check run against a
real server on 2026-08-18 (Guest: clean under their own slug, four ratingKeys under another's).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from shortlist.engine.privacy import unhidden_rows_on_home

FIXTURE = Path(__file__).parent.parent / "fixtures" / "pms_hubs_shared_account.json"

#: ratingKeys of the rows in the recording, by whose they are.
GUEST_ROWS = [624682, 624683, 624690, 624691]
SHARED_ROW = [577628, 577629]


@dataclass
class _Row:
    rating_keys: list[int] = field(default_factory=list)


@pytest.fixture
def hubs() -> list[dict]:
    """The recorded response, unpacked exactly as `PlexClient.user_hubs` unpacks it."""
    return json.loads(FIXTURE.read_text())["MediaContainer"]["Hub"]


@pytest.fixture
def owned() -> dict[str, _Row]:
    """What `owned_collections()` returns for that server, trimmed to the rows in the recording."""
    return {
        "guest": _Row(GUEST_ROWS),
        "someone-else": _Row([700001, 700002]),
        "_shared_popular": _Row(SHARED_ROW),
    }


class TestAgainstTheRealResponse:
    def test_an_account_seeing_only_its_own_rows_reads_clean(self, hubs, owned):
        assert unhidden_rows_on_home(hubs, owned, "guest") == []

    def test_it_fires_when_another_persons_row_is_on_this_home(self, hubs, owned):
        """The teeth. Same real hubs, read as somebody else's account: the four rows that were
        legitimately theirs are now four rows of another person's on this Home, and every one is
        reported. A detector that could never fire passes the clean case above and fails here."""
        assert unhidden_rows_on_home(hubs, owned, "someone-else") == GUEST_ROWS


class TestTheRefusals:
    def test_no_rows_of_ours_means_no_finding(self, hubs):
        """First run, or a failed collections read. Every hub in the recording belongs to another
        tool as far as we know, and 'sees none of ours' must not become 'sees all of theirs'."""
        assert unhidden_rows_on_home(hubs, {}, "guest") == []

    def test_an_empty_home_is_clean_not_an_error(self, owned):
        assert unhidden_rows_on_home([], owned, "someone-else") == []


class TestTheShapeItReadsIsTheRecordedOne:
    """Rule 11: the detector against the recorded Home response, which also carries hubs that are no row."""

    def test_home_carries_hubs_that_are_not_collections_and_they_are_never_rows(self, hubs, owned):
        """Continue Watching and Recently Added share this response. Anything that treated every
        hub as a row would report them, and they belong to no user at all."""
        not_collections = [h for h in hubs if "/library/collections/" not in h["key"]]
        assert len(not_collections) == 2, "the recording keeps two, so this asserts against real ones"
        assert unhidden_rows_on_home(not_collections, owned, "someone-else") == []


@dataclass
class _Acct:
    """One account as the spot-check will encounter it."""

    name: str
    kind: str = "shared"
    labelled: bool = True  # does its share filter already carry our excludes?
    outcome: str = "clean"  # clean | raise | leak | no_token


class TestTheSpotCheckGivesUp:
    """The 3-attempt cap, and what a capped run is then entitled to CLAIM.

    Two review findings meet here. The cap itself (2026-08-18, MEDIUM): the check needs ONE working
    account per type, so a failed read tries the next candidate, and nothing bounded that retry — a
    46-user server with broken hub reads paid 46 sequential reads nightly to learn nothing. And the
    regression the cap introduced (same review): `attempts` is per type while
    `filters_enforcement_measured` is one bool for the run.

    Driven directly rather than through `engine_run`: the fake's roster only ever yields three
    candidates, so a run-level test passes whether the cap exists or not. It was written that way
    first and proved nothing — the cap could be deleted and it stayed green.
    """

    def _drive(self, accts: list[_Acct]):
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

    def test_it_stops_after_three_failures_instead_of_walking_every_account(self):
        reads, _ = self._drive([_Acct(f"user{i}", outcome="raise") for i in range(40)])
        assert reads == ["user0", "user1", "user2"], f"walked {len(reads)} accounts; the cap is 3 per type"

    def test_a_healthy_server_costs_exactly_one_read_per_type(self):
        """The cap bounds FAILURE only. Nothing here should get slower on a server that works."""
        reads, report = self._drive([_Acct(f"user{i}") for i in range(40)])
        assert reads == ["user0"]
        assert report.filters_enforcement_measured is True

    def test_an_account_with_no_token_is_passed_over_for_the_next(self):
        reads, report = self._drive([_Acct("tokenless", outcome="no_token"), _Acct("next")])
        assert reads == ["next"]
        assert report.filters_enforcement_measured is True

    def test_accounts_with_no_token_leave_the_run_unmeasured(self):
        """Nothing was read, so nothing may be published as clean."""
        reads, report = self._drive([_Acct(f"user{i}", outcome="no_token") for i in range(2)])
        assert reads == []
        assert report.filters_enforcement_measured is False

    def test_each_type_gets_its_own_budget(self):
        reads, _ = self._drive(
            [*(_Acct(f"s{i}", outcome="raise") for i in range(1, 4)), _Acct("m1", kind="managed", outcome="raise")]
        )
        assert reads == ["s1", "s2", "s3", "m1"], "one type's exhausted budget must not silence another"

    def test_an_unreadable_type_is_never_reported_as_clean_by_another_types_success(self):
        """The regression the cap introduced, in the shape the review reproduced it.

        Three shared accounts fail, the fourth is genuinely LEAKING and is never reached, and a
        managed account reads clean. The old flag went True on the managed success, the run persisted
        `filters_not_enforced: {}`, and the notification — which reads the newest run carrying that
        key — CLEARED the "Plex is ignoring the privacy filter" card while the leak was live. Worse
        than a missed detection: an active all-clear over a real exposure.
        """
        reads, report = self._drive(
            [
                *(_Acct(f"s{i}", outcome="raise") for i in range(3)),
                _Acct("s-leaking", outcome="leak"),
                _Acct("m1", kind="managed"),
            ]
        )

        assert "s-leaking" not in reads, "precondition: the cap means the leaking account is not reached"
        assert report.filters_not_enforced == {}, "precondition: so the run genuinely found nothing"
        assert report.filters_enforcement_measured is False, (
            "the shared type produced no reading at all, so this run may not publish an all-clear"
        )

    def test_a_finding_publishes_even_when_another_type_could_not_be_read(self):
        """The opposite error, which the fix must not introduce: gating publication on FULL coverage
        would discard a leak we actually saw because some other account type was unreachable."""
        _, report = self._drive(
            [_Acct("s-leaking", outcome="leak"), *(_Acct(f"m{i}", kind="managed", outcome="raise") for i in range(5))]
        )

        assert list(report.filters_not_enforced.values()) == [{"username": "s-leaking", "found": GUEST_ROWS}]
        assert report.filters_enforcement_measured is True, "a finding must always reach the run's stats"

    def test_an_account_without_our_excludes_does_not_consume_the_budget(self):
        """The accounting sits AFTER the eligibility guards on purpose. Hoisted above them, a server
        whose first three shared accounts are new invitees — no excludes written yet — would spend
        the whole budget on accounts that get skipped anyway and never check the type at all."""
        reads, report = self._drive([*(_Acct(f"new{i}", labelled=False) for i in range(3)), _Acct("established")])

        assert reads == ["established"]
        assert report.filters_enforcement_measured is True
