"""Group-label backfill, code claims and sentinel cleanup against the fake PMS."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients.plex_pms import SENTINEL_TITLE_PREFIX, PlexClient
from shortlist.engine.context import EngineContext
from shortlist.engine.models import EngineConfig, RunReport, UserProfile, UserType
from shortlist.engine.plex.group_labels import backfill_group_labels, claim_codes, remove_leftover_sentinels
from shortlist.engine.plex.privacy import complete_code, row_group_labels
from tests.fakes.fake_plex import FakeCollection, FakePlexState, FakeUser, make_fake_plex
from tests.log_support import captured_messages
from tests.uvicorn_thread import UvicornThread


@pytest.fixture
def pms():
    state = FakePlexState()
    state.users[201] = FakeUser(id=201, username="sarah")
    state.users[202] = FakeUser(id=202, username="mike")
    server = UvicornThread(make_fake_plex(state)).start()
    yield state, server.url
    server.stop()


def _add(state, key, section, labels, title=None):
    state.collections[key] = FakeCollection(
        rating_key=key, title=title or f"Row {key}", section_id=section, labels=list(labels)
    )


def _codes(code):
    return [label.capitalize() for label in row_group_labels(code)]


def _ctx(state, url, *, dry_run=False, group_labels=True, codes=None, claim=None):
    ctx = EngineContext(
        config=EngineConfig(dry_run=dry_run, group_labels=group_labels),
        plex=PlexClient(url, state.owner_token),
        plextv=MagicMock(),
        tmdb=MagicMock(),
        history_source=MagicMock(),
        curator=MagicMock(),
        snapshots=MagicMock(),
    )
    ctx.known_slugs = {201: "sarah", 202: "mike"}
    ctx.group_codes = dict(codes or {})
    ctx.claim_group_code = claim
    return ctx


def _report(dry_run=False):
    return RunReport(started_at=datetime.now(UTC), dry_run=dry_run)


def _labels(state, key):
    return {label.lower() for label in state.collections[key].labels}


class TestBackfill:
    def test_missing_labels_are_added_in_one_call_per_section_and_label(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist_sarah"])
        _add(state, 2, 2, ["Shortlist_sarah"])
        _add(state, 3, 1, ["Shortlist_mike"])
        report = _report()

        backfill_group_labels(_ctx(state, url, codes={201: 0, 202: 0b1111111}), report)

        adds = [w for w in report.group_label_writes if w["action"] == "add"]
        # sarah (code 0) has 7 labels in two sections, mike 7 in one: one call each, so no label repeats per section.
        assert len(adds) == len({(w["section_key"], w["label"]) for w in adds}) == 21
        assert all(w["applied"] for w in adds)
        assert _labels(state, 1) >= set(row_group_labels(0)) | {"shortlist_sarah"}
        assert _labels(state, 2) >= set(row_group_labels(0))
        assert _labels(state, 3) >= set(row_group_labels(0b1111111))

    def test_every_add_lands_before_any_remove(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist_sarah", *_codes(0b1111111)])

        report = _report()
        backfill_group_labels(_ctx(state, url, codes={201: 0}), report)

        actions = [w["action"] for w in report.group_label_writes]
        assert "add" in actions
        assert "remove" in actions
        assert actions.index("remove") > len(actions) - 1 - actions[::-1].index("add")

    def test_a_doubled_bit_or_a_foreign_code_is_corrected_to_the_owners(self, pms):
        state, url = pms
        doubled = [*_codes(0b0000101), "Shortlistgroup_1_1"]  # bit 1 holds both values
        _add(state, 1, 1, ["Shortlist_sarah", *doubled])
        _add(state, 2, 2, ["Shortlist_sarah", *_codes(0b1111111)])

        backfill_group_labels(_ctx(state, url, codes={201: 0b0000101}), _report())

        for key in (1, 2):
            assert complete_code(_labels(state, key)) == 0b0000101
            assert "shortlist_sarah" in _labels(state, key)

    def test_shared_rows_foreign_collections_and_uncoded_owners_are_untouched(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist__shared_family"])
        _add(state, 2, 1, ["Kometa_thing", "Shortlistgroup_2_1"])
        _add(state, 3, 1, ["Shortlist_mike"])  # mike has no code
        before = {k: list(c.labels) for k, c in state.collections.items()}

        report = _report()
        backfill_group_labels(_ctx(state, url, codes={201: 3}), report)

        assert {k: c.labels for k, c in state.collections.items()} == before
        assert report.group_label_writes == []

    def test_dry_run_writes_nothing_and_records_the_plan(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist_sarah"])
        report = _report(dry_run=True)

        backfill_group_labels(_ctx(state, url, dry_run=True, codes={201: 5}), report)

        assert state.collections[1].labels == ["Shortlist_sarah"]
        assert len(report.group_label_writes) == 7
        assert not any(w["applied"] for w in report.group_label_writes)

    def test_a_failed_call_is_recorded_and_the_rest_continue(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist_sarah", *_codes(0b1111111)])
        ctx = _ctx(state, url, codes={201: 0})
        real = ctx.plex.edit_labels_batch

        def flaky(section_key, keys, label, *, remove=False):
            if label == "shortlistgroup_0_0":
                raise RuntimeError("boom")
            real(section_key, keys, label, remove=remove)

        ctx.plex.edit_labels_batch = flaky
        report = _report()

        backfill_group_labels(ctx, report)

        failed = [w for w in report.group_label_writes if not w["applied"]]
        assert [w["label"] for w in failed] == ["shortlistgroup_0_0"]
        assert "boom" in failed[0]["error"]
        assert "shortlistgroup_6_0" in _labels(state, 1)
        # With an add missing, nothing is taken off: the row keeps the labels it has.
        assert "shortlistgroup_6_1" in _labels(state, 1)

    def test_a_code_another_owners_rows_carry_is_logged_as_a_conflict(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist_sarah", *_codes(9)])
        _add(state, 2, 1, ["Shortlist_mike", *_codes(9)])
        report = _report()

        with captured_messages("ERROR") as errors:
            backfill_group_labels(_ctx(state, url, codes={201: 9, 202: 10}), report)

        assert errors == ["Group code 9 is carried by the rows of 2 different people: ['mike', 'sarah']"]
        conflicts = [w for w in report.group_label_writes if w["action"] == "conflict"]
        assert conflicts == [{"action": "conflict", "code": 9, "slugs": ["mike", "sarah"], "applied": False}]
        assert complete_code(_labels(state, 2)) == 10

    def test_nothing_runs_when_group_labels_are_off(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist_sarah"])
        report = _report()

        backfill_group_labels(_ctx(state, url, group_labels=False, codes={201: 5}), report)

        assert state.collections[1].labels == ["Shortlist_sarah"]
        assert report.group_label_writes == []


def _profile(account_id, name):
    return UserProfile(username=name, plex_account_id=account_id, user_type=UserType.SHARED, slug=name)


class TestClaims:
    def test_claim_never_offers_a_code_a_row_carries(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist_mike", *_codes(6)])
        ctx = _ctx(state, url, codes={202: 6})
        offered = []

        def claim(account_id, taken):
            offered.append((account_id, taken))
            return 7

        ctx.claim_group_code = claim
        sarah = _profile(201, "sarah")

        claim_codes(ctx, [sarah], ctx.plex.owned_collections())

        assert offered == [(201, frozenset({6}))]
        assert ctx.group_codes == {201: 7, 202: 6}
        assert sarah.group_code == 7

    def test_an_owner_of_a_row_without_a_code_claims_one_though_not_in_the_run(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist_mike"])
        ctx = _ctx(state, url, claim=lambda account_id, taken: 4)

        claim_codes(ctx, [], ctx.plex.owned_collections())

        assert ctx.group_codes == {202: 4}

    def test_a_code_claimed_this_run_is_not_offered_to_the_next_account(self, pms):
        state, url = pms
        ctx = _ctx(state, url)
        seen = []

        def claim(account_id, taken):
            seen.append(taken)
            return len(taken)

        ctx.claim_group_code = claim

        claim_codes(ctx, [_profile(201, "sarah"), _profile(202, "mike")], {})

        assert seen == [frozenset(), frozenset({0})]

    def test_nothing_is_claimed_when_the_label_read_is_not_believed(self, pms):
        """Rows that only read as unlabelled leave their codes out of `taken`; a full pool could hand one out."""
        state, url = pms
        ctx = _ctx(state, url)
        asked = []
        ctx.claim_group_code = lambda a, t: asked.append(a) or 3
        sarah = _profile(201, "sarah")

        claim_codes(ctx, [sarah], {}, False)

        assert asked == []
        assert sarah.group_code is None

    @pytest.mark.parametrize(
        "dry_run, group_labels, claim", [(True, True, True), (False, False, True), (False, True, False)]
    )
    def test_claims_are_skipped_in_dry_run_and_when_off(self, pms, dry_run, group_labels, claim):
        state, url = pms
        ctx = _ctx(state, url, dry_run=dry_run, group_labels=group_labels, codes={202: 1})
        asked = []
        ctx.claim_group_code = (lambda a, t: asked.append(a) or 3) if claim else None
        sarah = _profile(201, "sarah")

        claim_codes(ctx, [sarah], {})

        assert asked == []
        assert 201 not in ctx.group_codes
        assert sarah.group_code is None

    @pytest.mark.parametrize("dry_run, group_labels", [(False, False), (True, True), (True, False)])
    def test_a_coded_account_keeps_its_code_on_the_profile_whatever_the_setting(self, pms, dry_run, group_labels):
        # A coded owner's new row carries its code, or trimmed accounts would list it until the next merge.
        state, url = pms
        ctx = _ctx(state, url, dry_run=dry_run, group_labels=group_labels, codes={201: 5})
        sarah, mike = _profile(201, "sarah"), _profile(202, "mike")

        claim_codes(ctx, [sarah, mike], {})

        assert sarah.group_code == 5
        assert mike.group_code is None

    def test_a_failed_claim_leaves_the_profile_codeless(self, pms):
        state, url = pms
        ctx = _ctx(state, url, claim=lambda account_id, taken: None)
        sarah = _profile(201, "sarah")

        claim_codes(ctx, [sarah], {})

        assert sarah.group_code is None

    def test_a_claim_that_raises_midway_leaves_every_profile_matching_the_map(self, pms):
        state, url = pms

        def claim(account_id, taken):
            if account_id == 202:
                raise RuntimeError("database is locked")
            return 4

        ctx = _ctx(state, url, claim=claim)
        sarah, mike = _profile(201, "sarah"), _profile(202, "mike")

        with pytest.raises(RuntimeError):
            claim_codes(ctx, [sarah, mike], {})

        assert ctx.group_codes == {201: 4}
        assert (sarah.group_code, mike.group_code) == (4, None)


class TestSentinels:
    def test_leftover_sentinels_are_deleted_and_nothing_else(self, pms):
        state, url = pms
        sentinel = ["Shortlist", "Shortlistgroup_0_0", "Shortlistgroup_0_1"]
        _add(state, 1, 1, sentinel, title=f"{SENTINEL_TITLE_PREFIX}abc")
        _add(state, 2, 1, ["Shortlist_sarah"])
        _add(state, 3, 1, sentinel, title="Some other title")
        _add(state, 4, 2, ["Kometa"], title=f"{SENTINEL_TITLE_PREFIX}foreign")
        report = _report()

        remove_leftover_sentinels(_ctx(state, url), report)

        assert set(state.collections) == {2, 3, 4}
        assert [w["action"] for w in report.group_label_writes] == ["delete_sentinel"]

    def test_a_check_a_stopped_run_left_unlabelled_is_deleted_by_its_title(self, pms):
        state, url = pms
        _add(state, 1, 1, [], title=f"{SENTINEL_TITLE_PREFIX}1a2b3c4d")
        _add(state, 2, 1, [], title="Kometa: Top 10")
        _add(state, 3, 1, [], title=f"{SENTINEL_TITLE_PREFIX}no suffix")
        report = _report()

        remove_leftover_sentinels(_ctx(state, url), report)

        assert set(state.collections) == {2, 3}, "without its random suffix the title alone proves nothing"
        assert report.group_label_writes[0]["applied"] is True

    def test_dry_run_deletes_no_sentinel(self, pms):
        state, url = pms
        _add(state, 1, 1, ["Shortlist", "Shortlistgroup_0_0", "Shortlistgroup_0_1"], title=f"{SENTINEL_TITLE_PREFIX}a")
        report = _report(dry_run=True)

        remove_leftover_sentinels(_ctx(state, url, dry_run=True), report)

        assert set(state.collections) == {1}
        assert report.group_label_writes[0]["applied"] is False
