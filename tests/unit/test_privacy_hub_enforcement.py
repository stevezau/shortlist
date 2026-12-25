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

import pytest

from shortlist.engine.privacy import unhidden_rows_on_home
from tests.unit.hub_enforcement_support import FIXTURE, GUEST_ROWS, _Acct, _drive_spot_check, _Row

SHARED_ROW = [577628, 577629]
KOMETA_ROWS = [506410, 527794, 343591]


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

    def test_the_shared_row_is_never_reported(self, hubs, owned):
        """It is on this Home, it is ours, and it is not theirs — every condition for a hit except
        the one that counts. A shared row is MEANT to be seen; reporting it would make the alert
        fire on every server that has one."""
        assert not set(unhidden_rows_on_home(hubs, owned, "someone-else")) & set(SHARED_ROW)

    def test_another_tools_collections_are_never_reported(self, hubs, owned):
        """Kometa's rows share this Home. Ours are identified by ratingKey against `owned`, so a
        row we did not create cannot be reported no matter who is looking — plex-safety rule 4."""
        assert not set(unhidden_rows_on_home(hubs, owned, "someone-else")) & set(KOMETA_ROWS)

    def test_rows_that_exist_but_are_not_on_this_home_are_not_reported(self, hubs, owned):
        """`someone-else`'s own rows (700001/700002) are in `owned` and absent from this recording —
        which is the filter WORKING. Reporting on existence rather than visibility would invert it."""
        assert not set(unhidden_rows_on_home(hubs, owned, "guest")) & {700001, 700002}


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

    def test_it_stops_after_three_failures_instead_of_walking_every_account(self):
        reads, _ = _drive_spot_check([_Acct(f"user{i}", outcome="raise") for i in range(40)])
        assert reads == ["user0", "user1", "user2"], f"walked {len(reads)} accounts; the cap is 3 per type"

    def test_a_healthy_server_costs_exactly_one_read_per_type(self):
        """The cap bounds FAILURE only. Nothing here should get slower on a server that works."""
        reads, report = _drive_spot_check([_Acct(f"user{i}") for i in range(40)])
        assert reads == ["user0"]
        assert report.filters_enforcement_measured is True

    def test_an_account_with_no_token_is_passed_over_for_the_next(self):
        reads, report = _drive_spot_check([_Acct("tokenless", outcome="no_token"), _Acct("next")])
        assert reads == ["next"]
        assert report.filters_enforcement_measured is True

    def test_accounts_with_no_token_leave_the_run_unmeasured(self):
        """Nothing was read, so nothing may be published as clean."""
        reads, report = _drive_spot_check([_Acct(f"user{i}", outcome="no_token") for i in range(2)])
        assert reads == []
        assert report.filters_enforcement_measured is False

    def test_each_type_gets_its_own_budget(self):
        reads, _ = _drive_spot_check(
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
        reads, report = _drive_spot_check(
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
        _, report = _drive_spot_check(
            [_Acct("s-leaking", outcome="leak"), *(_Acct(f"m{i}", kind="managed", outcome="raise") for i in range(5))]
        )

        assert list(report.filters_not_enforced.values()) == [{"username": "s-leaking", "found": GUEST_ROWS}]
        assert report.filters_enforcement_measured is True, "a finding must always reach the run's stats"

    def test_an_account_without_our_excludes_does_not_consume_the_budget(self):
        """The accounting sits AFTER the eligibility guards on purpose. Hoisted above them, a server
        whose first three shared accounts are new invitees — no excludes written yet — would spend
        the whole budget on accounts that get skipped anyway and never check the type at all."""
        reads, report = _drive_spot_check([*(_Acct(f"new{i}", labelled=False) for i in range(3)), _Acct("established")])

        assert reads == ["established"]
        assert report.filters_enforcement_measured is True


class TestTheLiveWantedCountMatchesTheRecordedOne:
    """The progress line must not emit a SUM over rows while the finished
    run records DISTINCT titles, so on a multi-row server the number moved backwards as the run
    ended — 3,000 wanted while it worked, 1,000 wanted once it stopped. Nothing was wrong with the
    requesting itself (the allocator already charges a shared title one slot); the two surfaces just
    counted different things and were read as the same thing.

    Both come from `requests.wanted_count`; the run-level check is in `test_pipeline_picking.py`.
    """

    def _demand_two_rows_sharing_a_title(self):
        from shortlist.engine.models import MediaType, MissingTitle

        def t(tmdb_id: int, title: str):
            return MissingTitle(tmdb_id, title, MediaType.MOVIE, 2021, 0.0, 0, demand=1)

        shared = t(1, "Both rows want this")
        return {
            "row-a": {(1, MediaType.MOVIE): shared, (2, MediaType.MOVIE): t(2, "only a")},
            "row-b": {(1, MediaType.MOVIE): shared, (3, MediaType.MOVIE): t(3, "only b")},
        }

    def test_it_counts_a_shared_title_once(self):
        from shortlist.engine.requests import wanted_count

        demand = self._demand_two_rows_sharing_a_title()

        assert wanted_count(demand.values(), set()) == 3, "three distinct titles are missing across the two rows"
        assert sum(len(m) for m in demand.values()) == 4, (
            "precondition: the naive sum double-counts the title both rows want, so this case can tell the two apart"
        )

    def test_a_handled_title_is_not_wanted(self):
        from shortlist.engine.requests import wanted_count

        demand = self._demand_two_rows_sharing_a_title()

        assert wanted_count(demand.values(), {(1, "movie")}) == 2

    def test_no_rows_is_zero_not_an_error(self):
        from shortlist.engine.requests import wanted_count

        assert wanted_count([], set()) == 0
