"""When group excludes may stand in for a person label: only the ones a filter already enforces in full, and only
for an account whose code the server verified in an earlier run. Plus the trim's pure planning."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock

from hypothesis import given, settings
from hypothesis import strategies as st

from shortlist.engine import filter_flush, group_labels
from shortlist.engine import pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from shortlist.engine.models import OwnedRow, RunReport
from shortlist.engine.privacy import (
    PAIR_CODE,
    enforced_excludes,
    group_excludes,
    plan_trim,
    row_group_labels,
    shortlist_labels_in,
    verified_row_groups,
)
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401
from tests.unit.privacy_support import (
    coded_row,
    codes,
    hidden_everywhere,
    sync_account,
    titlecase,
)


def _enforcing(code: int | None) -> dict[str, str]:
    excludes = ",".join(sorted(group_excludes(code)))
    return {"filterMovies": f"label!={excludes}", "filterTelevision": f"label!={excludes}"}


class TestCreditNeedsEveryGroupExcludeAlreadyEnforced:
    def test_six_of_seven_group_excludes_earn_no_credit(self):
        six = sorted(group_excludes(5))[:-1]
        out, _ = sync_account(
            "label!=" + ",".join(six),
            code=5,
            row_groups={"shortlist_ann": [coded_row(9)]},
            stored={"ann": "Shortlist_ann"},
        )
        assert "Shortlist_ann" in out["filterMovies"]

    def test_all_seven_earn_credit_for_a_row_they_hide(self):
        out, _ = sync_account(
            _enforcing(5)["filterMovies"],
            code=5,
            row_groups={"shortlist_ann": [coded_row(9)]},
            stored={"ann": "Shortlist_ann"},
        )
        assert "Shortlist_ann" not in out["filterMovies"]

    def test_the_no_code_pair_earns_credit_for_a_coded_row_once_enforced(self):
        out, _ = sync_account(
            _enforcing(None)["filterMovies"],
            code=None,
            row_groups={"shortlist_ann": [coded_row(9)]},
            stored={"ann": "Shortlist_ann"},
        )
        assert "Shortlist_ann" not in out["filterMovies"]

    def test_the_no_code_pair_earns_nothing_for_a_row_without_a_code(self):
        out, _ = sync_account(
            _enforcing(None)["filterMovies"],
            code=None,
            row_groups={"shortlist_ann": [frozenset()]},
            stored={"ann": "Shortlist_ann"},
        )
        assert "Shortlist_ann" in out["filterMovies"]


class TestOwnCodeExcludesComeOut:
    def test_every_label_the_accounts_own_code_spells_is_removed_in_the_write(self):
        own = row_group_labels(6)
        out, _ = sync_account("label!=" + ",".join(own), code=6, row_groups={}, stored={})
        for field in ("filterMovies", "filterTelevision"):
            assert not {x for x in own if x in out[field].lower()}
            assert enforced_excludes(out[field]) >= {x.casefold() for x in group_excludes(6)}


class TestAfterAnUninstall:
    """Group excludes hide rows. After an uninstall there are none, and the owner was told their filters are back."""

    def _sync(self, ctx: EngineContext, mock_plextv, *, uninstalled: bool, rows: dict) -> list[int]:  # noqa: F811
        ctx.config.group_labels = True
        ctx.config.uninstalled = uninstalled
        ctx.group_codes = {100: 5}
        ctx.plex.owned_collections.return_value = rows
        ctx.plex.marked_account_ids.return_value = set()
        ctx.plex.marked_collections.return_value = {}
        mock_plextv.users = [plextv_user(100, "sarah")]

        pipeline_mod.run(ctx, [])

        return [call.args[0] for call in mock_plextv.update_user_filters.call_args_list]

    def test_an_empty_server_is_left_as_the_uninstall_restored_it(self, ctx: EngineContext, mock_plextv):  # noqa: F811
        assert self._sync(ctx, mock_plextv, uninstalled=True, rows={}) == []

    def test_without_an_uninstall_every_account_still_gets_its_group_excludes(
        self,
        ctx: EngineContext,  # noqa: F811
        mock_plextv,
    ):
        assert self._sync(ctx, mock_plextv, uninstalled=False, rows={}) == [100]

    def test_a_row_an_uninstall_left_behind_is_still_hidden(self, ctx: EngineContext, mock_plextv):  # noqa: F811
        rows = {"ann": OwnedRow(label="Shortlist_ann", rating_keys=[1])}

        assert self._sync(ctx, mock_plextv, uninstalled=True, rows=rows) == [100]
        (_account, fields), _ = mock_plextv.update_user_filters.call_args
        assert "Shortlist_ann" in fields["filterMovies"]
        assert enforced_excludes(fields["filterMovies"]) >= {x.casefold() for x in group_excludes(5)}


def _credited(ctx: EngineContext, user, rows):  # noqa: F811
    """What the pipeline's share-filter writers pass as `row_groups` for this account."""
    return verified_row_groups(
        rows,
        group_code=ctx.group_codes.get(user.plex_account_id),
        verified_code=ctx.group_verified.get(user.plex_account_id),
    )


class TestCreditNeedsAServerRecord:
    def _credit(self, ctx: EngineContext, verified: int | None):  # noqa: F811
        ctx.group_codes = {100: 5}
        user = make_profile("sarah", account_id=100)
        ctx.group_verified = {} if verified is None else {100: verified}
        rows = {"shortlist_ann": [coded_row(9)]}
        return _credited(ctx, user, rows)

    def test_a_record_for_the_current_code_credits(self, ctx: EngineContext):  # noqa: F811
        assert self._credit(ctx, 5) == {"shortlist_ann": [coded_row(9)]}

    def test_no_record_credits_nothing(self, ctx: EngineContext):  # noqa: F811
        assert self._credit(ctx, None) == {}

    def test_a_record_for_an_older_code_credits_nothing(self, ctx: EngineContext):  # noqa: F811
        assert self._credit(ctx, 4) == {}

    def test_an_account_with_no_code_is_credited_on_a_pair_record(self, ctx: EngineContext):  # noqa: F811
        ctx.group_codes = {}
        ctx.group_verified = {100: PAIR_CODE}
        rows = {"shortlist_ann": [coded_row(9)]}
        assert _credited(ctx, make_profile("sarah", account_id=100), rows) == rows

    def test_a_record_for_a_code_does_not_credit_an_account_that_lost_its_code(self, ctx: EngineContext):  # noqa: F811
        ctx.group_codes = {}
        ctx.group_verified = {100: 5}
        rows = {"shortlist_ann": [coded_row(9)]}
        assert _credited(ctx, make_profile("sarah", account_id=100), rows) == {}

    def test_legacy_mode_stays_legacy(self, ctx: EngineContext):  # noqa: F811
        ctx.group_codes = {100: 5}
        assert _credited(ctx, make_profile("sarah", account_id=100), None) is None


class TestAFirstRowIsCreditedOnlyToVerifiedAccounts:
    def _first_row(self, ctx: EngineContext, mock_plextv, verified: bool, mike_uncoded: bool = False) -> list[int]:  # noqa: F811
        ctx.config.group_labels = True
        ctx.group_codes = {100: 1, 200: 2, 300: 3}
        sarah = OwnedRow(label="Shortlist_sarah", rating_keys=[501])
        sarah.group_labels = [frozenset(row_group_labels(1))]
        sarah.section_keys = ["1"]
        mock_plextv.users = [
            plextv_user(100, "sarah", filters=_enforcing(1)),
            plextv_user(200, "mike", filters=_enforcing(2)),
            plextv_user(300, "jess", filters=_enforcing(3)),
        ]
        written: list[int] = []

        def put(account_id, fields):
            written.append(account_id)
            for u in mock_plextv.users:
                if u.id == account_id:
                    u.filters.update(fields)

        mock_plextv.update_user_filters.side_effect = put
        users = [
            make_profile(n, account_id=a, group_code=ctx.group_codes[a])
            for a, n in ((100, "sarah"), (200, "mike"), (300, "jess"))
        ]
        if mike_uncoded:
            users[1].group_code = None
        ctx.group_verified = dict(ctx.group_codes) if verified else {}
        pipeline_mod._exclude_first_rows(
            ctx,
            users,
            {"sarah": "Shortlist_sarah", "mike": "Shortlist_mike"},
            RunReport(started_at=datetime.now(UTC)),
            who="mike",
            start_rows={"sarah": sarah},
            start_marked=({100}, {501}),
        )
        return written

    def test_a_verified_account_needs_no_write_for_a_coded_first_row(self, ctx, mock_plextv):  # noqa: F811
        assert self._first_row(ctx, mock_plextv, verified=True) == []

    def test_an_unverified_account_gets_the_person_label_early(self, ctx, mock_plextv):  # noqa: F811
        assert sorted(self._first_row(ctx, mock_plextv, verified=False)) == [100, 200, 300]

    def test_a_row_delivered_without_group_labels_is_never_credited_with_them(self, ctx, mock_plextv):  # noqa: F811
        """The profile is what delivery labels the row from. When it holds no code (a failed claim) the map's
        code must not be credited: every verified account still gets the person label early."""
        written = self._first_row(ctx, mock_plextv, verified=True, mike_uncoded=True)
        assert {100, 300} <= set(written)


person_rows = st.lists(st.tuples(codes, st.sampled_from(["complete", "partial", "empty"])), min_size=0, max_size=2)


class TestTheSpotCheckWaitsForPlexToApply:
    def _written(self, ctx: EngineContext, mock_plextv, at: list[float]):  # noqa: F811
        ctx.clock = lambda: at[0]
        report = RunReport(started_at=datetime.now(UTC))
        sarah = make_profile("sarah", account_id=100)
        report.filter_writes[100] = {"username": "sarah", "fields": {}}
        report.unflushed_filter_writes[100] = at[0]
        remote = plextv_user(100, "sarah", filters={"filterMovies": "label!=Shortlist_mike"})
        ctx.token_for_user = MagicMock(return_value="server-100")
        ctx.plex.user_hubs.return_value = []
        owned = {"mike": OwnedRow(label="Shortlist_mike", rating_keys=[2])}
        return report, sarah, remote, owned

    def test_a_flush_does_not_shorten_the_wait_after_the_write(self, ctx, mock_plextv):  # noqa: F811
        at = [1000.0]
        report, sarah, remote, owned = self._written(ctx, mock_plextv, at)
        at[0] = 1002.0
        filter_flush._mark_flushed(ctx, report)
        at[0] = 1010.0  # 10 s after the write, 8 s after the flush

        pipeline_mod._verify_filters_enforced(ctx, [sarah], {100: remote}, owned, True, report)

        ctx.token_for_user.assert_not_called()

    def test_the_account_is_read_once_30s_have_passed_since_the_flush_ended(self, ctx, mock_plextv):  # noqa: F811
        at = [1000.0]
        report, sarah, remote, owned = self._written(ctx, mock_plextv, at)
        at[0] = 1020.0
        filter_flush._mark_flushed(ctx, report)
        at[0] = 1025.0

        pipeline_mod._verify_filters_enforced(ctx, [sarah], {100: remote}, owned, True, report)
        ctx.token_for_user.assert_not_called()

        at[0] = 1031.0  # 30 s after the write, 11 s after the flush ended
        pipeline_mod._verify_filters_enforced(ctx, [sarah], {100: remote}, owned, True, report)
        ctx.token_for_user.assert_not_called()

        at[0] = 1051.0
        pipeline_mod._verify_filters_enforced(ctx, [sarah], {100: remote}, owned, True, report)
        ctx.token_for_user.assert_called()


class TestPlanTrim:
    def _rows(self, spec):
        groups = {}
        for name, rows in spec.items():
            built = []
            for code, kind in rows:
                labels = set(row_group_labels(code))
                if kind == "partial":
                    labels = set(sorted(labels)[:3])
                elif kind == "empty":
                    labels = set()
                built.append(frozenset(labels))
            groups[f"shortlist_{name}"] = built
        return groups

    @settings(max_examples=200, deadline=None)
    @given(codes, st.fixed_dictionaries({"ann": person_rows, "bob": person_rows, "cat": person_rows}))
    def test_trim_property_never_leaves_a_foreign_row_visible(self, code, spec):
        groups = self._rows(spec)
        raw = "label!=" + ",".join(sorted(group_excludes(code) | {f"Shortlist_{n}" for n in spec}))
        trimmed, removed = plan_trim(raw, groups, group_code=code)
        for name, rows in groups.items():
            for row in rows or [frozenset()]:
                labels = {"Shortlist", name.capitalize(), *(titlecase(g) for g in row)}
                if hidden_everywhere(raw, labels):
                    assert hidden_everywhere(trimmed, labels), (raw, trimmed, name, row)
        assert {x.lower() for x in removed} <= {f"shortlist_{n}" for n in spec}

    def test_a_person_with_an_uncovered_row_keeps_the_label(self):
        raw = _enforcing(5)["filterMovies"] + ",Shortlist_ann,Shortlist_bob"
        groups = {"shortlist_ann": [coded_row(9), frozenset()], "shortlist_bob": [coded_row(9)]}

        trimmed, removed = plan_trim(raw, groups, group_code=5)

        assert removed == {"Shortlist_bob"}
        assert "Shortlist_ann" in trimmed and "Shortlist_bob" not in trimmed

    def test_shared_row_and_foreign_labels_are_never_removed(self):
        raw = _enforcing(5)["filterMovies"] + ",Shortlist__shared_popular,Kometa_x"
        trimmed, removed = plan_trim(raw, {"shortlist__shared_popular": [coded_row(9)]}, group_code=5)

        assert removed == set()
        assert trimmed == raw

    def test_nothing_is_trimmed_unless_every_group_exclude_is_enforced(self):
        six = ",".join(sorted(group_excludes(5))[:-1])
        raw = f"label!={six},Shortlist_ann"

        assert plan_trim(raw, {"shortlist_ann": [coded_row(9)]}, group_code=5) == (raw, set())

    def test_a_group_exclude_behind_a_pipe_does_not_count_as_enforced(self):
        raw = "contentRating=G|label!=" + ",".join(sorted(group_excludes(5))) + ",Shortlist_ann"

        assert plan_trim(raw, {"shortlist_ann": [coded_row(9)]}, group_code=5) == (raw, set())

    def test_trim_is_idempotent(self):
        raw = _enforcing(5)["filterMovies"] + ",Shortlist_ann"
        once, _ = plan_trim(raw, {"shortlist_ann": [coded_row(9)]}, group_code=5)

        assert plan_trim(once, {"shortlist_ann": [coded_row(9)]}, group_code=5) == (once, set())
        assert "Shortlist_ann" not in shortlist_labels_in(once, "shortlist")

    def test_the_owners_foreign_conditions_are_byte_identical(self):
        raw = "contentRating=G&label!=Kometa_x," + ",".join(sorted(group_excludes(5))) + ",Shortlist_ann"

        trimmed, _ = plan_trim(raw, {"shortlist_ann": [coded_row(9)]}, group_code=5)

        assert trimmed.startswith("contentRating=G&label!=Kometa_x,")

    def test_a_codeless_account_is_trimmed_against_the_pair(self):
        raw = _enforcing(None)["filterMovies"] + ",Shortlist_ann,Shortlist_bob"

        trimmed, removed = plan_trim(
            raw, {"shortlist_ann": [coded_row(9)], "shortlist_bob": [frozenset()]}, group_code=None
        )

        assert removed == {"Shortlist_ann"}
        assert "Shortlist_bob" in trimmed


class TestLabelsUnreadable:
    def test_a_marked_collection_with_no_person_label_makes_the_read_unbelieved(self):
        owned = {"mike": OwnedRow(label="Shortlist_mike", rating_keys=[1])}

        assert group_labels.labels_unreadable(owned, {200}, {1, 2}) is True

    def test_every_marked_collection_attributed_is_believed(self):
        owned = {"mike": OwnedRow(label="Shortlist_mike", rating_keys=[1, 2])}

        assert group_labels.labels_unreadable(owned, {200}, {1, 2}) is False

    def test_no_marked_collection_at_all_is_believed(self):
        assert group_labels.labels_unreadable({}, set(), set()) is False


class TestWriteAppliedAt:
    def test_a_flush_that_ended_before_the_write_applies_does_not_shorten_the_wait(self):
        report = RunReport(started_at=datetime.now(UTC))
        report.flushed_filter_writes[1] = (100.0, 105.0)
        report.unflushed_filter_writes.clear()

        assert filter_flush.write_applied_at(report, 1, 30.0) == 135.0

    def test_a_flush_that_ended_after_the_write_applied_sets_the_end(self):
        report = RunReport(started_at=datetime.now(UTC))
        report.flushed_filter_writes[1] = (100.0, 160.0)

        assert filter_flush.write_applied_at(report, 1, 30.0) == 190.0
