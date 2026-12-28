"""Verify, trim and flush of share filters against the fake PMS and plex.tv.

The fake models what was measured live: a plex.tv filter write less than `write_gap_s` after the previous one is
stored but never applied on the PMS until a later write outside the gap pushes (`FakePlexState.write_gap_s`).
Time is virtual: the engine's clock and sleep and the fake's clock are one counter that only sleeping advances.
"""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from __future__ import annotations

from typing import ClassVar
from unittest.mock import MagicMock

import pytest

from shortlist.engine import pipeline
from shortlist.engine.clients.plex_pms import SENTINEL_TITLE_PREFIX, PlexClient
from shortlist.engine.clients.plextv import FilterWriteRefused, PlexTvClient
from shortlist.engine.context import EngineContext, MemoryFlushDebt
from shortlist.engine.models import FLUSH_GAP_S, FilterWritten, RowSwept, RunReport, TrimChanged
from shortlist.engine.pipeline import _exclude_first_rows, _trim_phase
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex import filter_flush, group_labels
from shortlist.engine.plex.delivery import row_marker
from shortlist.engine.plex.privacy import PAIR_CODE, enforced_excludes, group_excludes, row_group_labels
from tests.fakes.fake_plex import (
    FakeCollection,
)
from tests.integration.group_labels_support import (  # noqa: F401
    CODES,
    NAMES,
    ROW_KEYS,
    World,
    _fake_servers,
    _report,
    _run_step,
    world,
)
from tests.log_support import captured_messages

FIELDS = ("filterMovies", "filterTelevision")

# What a run knows of the rows it saw at its start or built: here, everybody's.
STORED = {name: f"Shortlist_{name}" for name in NAMES.values()}


class TestVerify:
    def test_an_account_is_recorded_only_when_the_check_is_absent_for_it_and_present_for_the_owner(self, world):
        ctx, report = world.ctx(), _report()
        profiles = [world.profile(a) for a in CODES]

        _run_step(world, ctx, profiles, report)

        assert report.group_verifications == CODES
        created = [w for w in report.group_label_writes if w["action"] == "create_sentinel"]
        assert len(created) == 2, "one privacy check per library"

    def test_an_account_whose_filter_is_not_applied_gets_no_record(self, world):
        # plex.tv holds the group excludes, the PMS still applies nothing: the check stays visible to it.
        world.state.users[202].unpushed_filters = {"filterMovies": "", "filterTelevision": ""}
        ctx, report = world.ctx(), _report()

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert 202 not in report.group_verifications
        assert report.trim_skipped["mike"] == "sentinel_visible"
        assert {201, 203} <= set(report.group_verifications)

    def test_an_allow_list_account_hiding_the_check_for_other_reasons_gets_no_record(self, world):
        world.state.users[203].filters.update({"filterMovies": "label=Kids", "filterTelevision": "label=Kids"})
        ctx, report = world.ctx(), _report()

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert 203 not in report.group_verifications
        assert report.trim_skipped["jess"] == "group_excludes_missing"

    def test_an_account_with_an_allow_list_is_never_verified_even_with_every_group_exclude(self, world):
        # `label=Kids` can hide the check by itself, so its absence proves nothing about the excludes.
        excludes = world.filter_of(203)
        world.state.users[203].filters.update(
            {"filterMovies": f"label=Kids&{excludes}", "filterTelevision": f"label=Kids&{excludes}"}
        )
        ctx, report = world.ctx(), _report()

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert 203 not in report.group_verifications
        assert report.trim_skipped["jess"] == "allow_list"
        assert {201, 202} <= set(report.group_verifications), "accounts without an allow list are still verified"

    def test_an_allow_list_account_verified_earlier_is_not_trimmed(self, world):
        excludes = world.filter_of(203)
        world.state.users[203].filters.update({"filterMovies": f"label=Kids&{excludes}"})
        ctx, report = world.ctx(verified=tuple(CODES)), _report()

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert 203 not in report.filter_trims
        assert world.filter_of(203) == f"label=Kids&{excludes}"

    def test_an_account_with_no_token_is_skipped(self, world):
        ctx, report = world.ctx(), _report()
        ctx.pms_for_user = lambda user: (
            None if user.plex_account_id == 203 else PlexClient(world.url, f"server-{user.plex_account_id}")
        )

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert report.trim_skipped["jess"] == "no_token"
        assert 203 not in report.group_verifications

    @pytest.mark.parametrize("opens_before_it_stops", [1, 2], ids=["listing-libraries", "listing-collections"])
    def test_a_token_lost_part_way_through_the_check_counts_as_a_failed_read(self, world, opens_before_it_stops):
        ctx, report = world.ctx(), _report()
        opened: list[int] = []

        def pms_for_user(user):
            if user.plex_account_id == 203:
                opened.append(203)
                if len(opened) > opens_before_it_stops:
                    return None
            return PlexClient(world.url, f"server-{user.plex_account_id}")

        ctx.pms_for_user = pms_for_user

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert report.trim_skipped["jess"] == "read_failed"
        assert 203 not in report.group_verifications

    def test_the_sentinel_is_gone_afterwards_and_carries_no_person_label(self, world, monkeypatch):
        ctx, report = world.ctx(), _report()
        seen: list[set[str]] = []
        real = group_labels._remove_sentinels

        def spy(ctx_, sentinels, report_):
            seen.extend({tag.tag.lower() for tag in s.labels} for s in sentinels)
            real(ctx_, sentinels, report_)

        monkeypatch.setattr(group_labels, "_remove_sentinels", spy)

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert seen and all({"shortlist", "shortlistgroup_0_0", "shortlistgroup_0_1"} == labels for labels in seen), (
            seen
        )
        assert not [t for t in world.titles() if t.startswith(SENTINEL_TITLE_PREFIX)]

    def test_the_sentinel_is_removed_even_when_a_step_raises(self, world, monkeypatch):
        ctx, report = world.ctx(), _report()

        def boom(_pms):
            raise RuntimeError("PMS fell over")

        monkeypatch.setattr(PlexClient, "visible_collection_keys", boom)

        with pytest.raises(RuntimeError):
            _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert not [t for t in world.titles() if t.startswith(SENTINEL_TITLE_PREFIX)]

    def test_a_check_plex_made_and_then_answered_with_an_error_is_removed(self, world, monkeypatch):
        ctx, report = world.ctx(), _report()
        real = PlexClient.create_collection

        def applies_then_times_out(pms, section, title, items):
            real(pms, section, title, items)
            raise TimeoutError("read timed out")

        monkeypatch.setattr(PlexClient, "create_collection", applies_then_times_out)

        with pytest.raises(TimeoutError):
            _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert not [t for t in world.titles() if t.startswith(SENTINEL_TITLE_PREFIX)]


class TestRemoveSentinels:
    def test_a_refused_delete_leaves_the_collection_and_is_recorded(self, world, monkeypatch):
        ctx, report = world.ctx(), _report()
        sentinel = MagicMock(ratingKey=7, librarySectionID=1)

        def refuse(_pms, _collection):
            raise PermissionError("not a privacy-check collection")

        monkeypatch.setattr(PlexClient, "delete_privacy_sentinel", refuse)

        group_labels._remove_sentinels(ctx, [sentinel], report)

        sentinel.delete.assert_not_called()
        [entry] = report.group_label_writes
        assert entry["applied"] is False
        assert entry["error"].startswith("PermissionError")


class TestTrim:
    def test_an_account_verified_in_an_earlier_run_is_trimmed_and_one_verified_now_is_not(self, world):
        ctx, report = world.ctx(verified=(201,)), _report()
        profiles = [world.profile(a) for a in CODES]

        ok = _run_step(world, ctx, profiles, report)

        assert ok
        assert set(report.filter_trims) == {201}
        assert world.filter_of(201) == "label!=" + ",".join(sorted(group_excludes(1)))
        assert "Shortlist_sarah" in world.filter_of(202), "mike was verified this run, so he waits for the next"
        assert report.group_verifications.get(202) == 2
        assert world.foreign_rows_visible_to(201) == set(), "nobody's rows leak after the trim"
        assert report.filter_trims[201]["verified"] is True

    def test_a_trim_is_announced_when_written_and_again_when_checked(self, world):
        """A process killed between the two has still told the server what it took out of the filter."""
        ctx, report = world.ctx(verified=(201,)), _report()
        writes: list = []
        ctx.on_write = writes.append

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        trims = [w for w in writes if isinstance(w, TrimChanged)]
        assert [(w.account_id, w.trim["verified"]) for w in trims] == [(201, False), (201, True)]
        assert any(isinstance(w, FilterWritten) and w.account_id == 201 for w in writes[: writes.index(trims[0])])

    def test_a_pass_that_dies_after_its_filter_writes_has_announced_each_one(self, world):
        for account_id in CODES:
            world.state.users[account_id].filters.update({"filterMovies": "", "filterTelevision": ""})
        ctx = world.ctx()
        ctx.config.group_labels = False
        ctx.group_codes = {}
        ctx.sleep = _die
        writes: list = []
        ctx.on_write = writes.append

        with pytest.raises(_Died):
            engine_run(ctx, [])

        assert sorted(w.account_id for w in writes if isinstance(w, FilterWritten)) == sorted(CODES)

    def test_every_verified_account_is_trimmed_and_nobody_sees_a_foreign_row(self, world):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()

        ok = _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert ok
        for account_id, code in CODES.items():
            assert world.filter_of(account_id) == "label!=" + ",".join(sorted(group_excludes(code)))
            assert world.foreign_rows_visible_to(account_id) == set()

    def test_trim_writes_are_flushed_so_the_server_applies_every_one(self, world):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        # Three writes at the same instant: only the first is pushed, the flush pushes the rest.
        assert all(world.state.users[a].unpushed_filters is None for a in CODES)
        assert all(world.state.users[a].effective_filters == world.state.users[a].filters for a in CODES), (
            "the PMS applies what plex.tv holds"
        )

    def test_a_lost_trim_write_leaves_more_hidden_and_is_retried_next_run(self, world, monkeypatch):
        ctx, report = world.ctx(verified=(201,)), _report()
        real = ctx.plextv.update_user_filters
        calls = {"n": 0}

        def flaky(account_id, fields):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("plex.tv 503")
            real(account_id, fields)

        monkeypatch.setattr(ctx.plextv, "update_user_filters", flaky)
        profiles = [world.profile(201)]

        _run_step(world, ctx, profiles, report)

        assert "Shortlist_mike" in world.filter_of(201), "nothing was taken away"
        assert report.trim_skipped["sarah"] == "write_failed"
        assert world.foreign_rows_visible_to(201) == set()

        report2 = _report()
        _run_step(world, ctx, profiles, report2)

        assert "Shortlist_mike" not in world.filter_of(201)
        assert report2.filter_trims[201]["verified"] is True

    def test_a_leak_after_the_trim_is_merged_back_and_flushed_logged_as_error_and_blocks_promotion(self, world):
        ctx, report = world.ctx(verified=(201,)), _report()
        with captured_messages("ERROR") as errors:
            # mike's row loses its group labels on the server after we read them: the trim then exposes it.
            ok = _run_step(
                world,
                ctx,
                [world.profile(201)],
                report,
                after_read=lambda: _strip_group_labels_after_the_read(world, 202),
            )

        assert ok is False
        assert any("visible after the trim" in message for message in errors)
        assert report.filter_trims[201]["undone"] is True
        assert "Shortlist_mike" in world.filter_of(201)
        assert world.foreign_rows_visible_to(201) == set(), "the labels are back and the server applies them"

    def test_an_undo_that_could_not_be_flushed_is_recorded_as_not_put_back(self, world, monkeypatch):
        ctx, report = world.ctx(verified=(201,)), _report()
        flush = filter_flush.flush_filters

        def flush_fails_on_the_undo(flush_ctx, flush_report):
            if flush_report.filter_trims.get(201, {}).get("undone"):
                return False
            return flush(flush_ctx, flush_report)

        monkeypatch.setattr(group_labels.filter_flush, "flush_filters", flush_fails_on_the_undo)

        ok = _run_step(
            world,
            ctx,
            [world.profile(201)],
            report,
            after_read=lambda: _strip_group_labels_after_the_read(world, 202),
        )

        assert ok is False
        assert "flush" in report.filter_trims[201]["undo_error"]

    def test_a_dry_run_writes_nothing_and_creates_no_sentinel(self, world):
        ctx, report = world.ctx(dry_run=True, verified=(201,)), _report()
        before = {a: dict(world.state.users[a].filters) for a in CODES}
        next_key = world.state.next_rating_key

        ok = _run_step(world, ctx, [world.profile(201), world.profile(202)], report)

        assert ok
        assert {a: dict(world.state.users[a].filters) for a in CODES} == before
        assert world.state.next_rating_key == next_key
        assert report.filter_trims[201]["removed"], "the plan is recorded"
        assert report.group_verifications == {}


class TestFlush:
    def _privacy_sync(self, world: World, ctx: EngineContext) -> RunReport:
        for account_id in CODES:
            world.state.users[account_id].filters.update({"filterMovies": "", "filterTelevision": ""})
        ctx.config.group_labels = False
        ctx.group_codes = {}
        return engine_run(ctx, [])

    def test_writes_inside_the_gap_are_dropped_by_the_server_without_a_flush(self, world):
        report = self._privacy_sync(world, world.ctx(flush=False))

        assert report.ok
        stored = [bool(world.filter_of(a)) for a in CODES]
        assert all(stored), "plex.tv holds every filter"
        assert world.foreign_rows_visible_to(202) | world.foreign_rows_visible_to(203), "the later writes never applied"

    def test_a_flush_makes_the_server_apply_every_write_of_a_privacy_sync(self, world):
        report = self._privacy_sync(world, world.ctx(flush=True))

        assert report.ok
        for account_id in CODES:
            assert world.foreign_rows_visible_to(account_id) == set()

    def _written(self, world: World, ctx: EngineContext, report: RunReport, account_ids: list[int]) -> list[int]:
        """Record one write per account in order (each a second apart) and return the accounts a flush sends."""
        for account_id in account_ids:
            filter_flush.record_filter_write(
                ctx, report, world.profile(account_id), {"filterMovies": ("", world.filter_of(account_id))}
            )
            world.clock[0] += 1
        sent: list[int] = []
        real = ctx.plextv.update_user_filters
        ctx.plextv.update_user_filters = lambda account_id, fields: (sent.append(account_id), real(account_id, fields))[
            0
        ]
        return sent

    def test_a_flush_whose_last_written_account_left_goes_through_the_latest_one_still_shared(self, world):
        ctx, report = world.ctx(), _report()
        sent = self._written(world, ctx, report, [201, 202, 203])
        world.state.users.pop(203)

        assert filter_flush.flush_filters(ctx, report) is True

        assert sent == [202]
        assert report.unflushed_filter_writes == {}

    def test_a_flush_refused_for_one_account_goes_through_the_next(self, world):
        ctx, report = world.ctx(), _report()
        sent = self._written(world, ctx, report, [201, 202, 203])
        accept = ctx.plextv.update_user_filters

        def refuse_the_newest(account_id, fields):
            if account_id == 203:
                raise FilterWriteRefused("HTTP 422")
            accept(account_id, fields)

        ctx.plextv.update_user_filters = refuse_the_newest

        assert filter_flush.flush_filters(ctx, report) is True

        assert sent == [202]
        assert report.unflushed_filter_writes == {}

    def test_a_flush_refused_for_every_written_account_stays_owed(self, world):
        ctx, report = world.ctx(), _report()
        self._written(world, ctx, report, [202, 203])
        ctx.plextv.update_user_filters = MagicMock(side_effect=FilterWriteRefused("HTTP 422"))

        assert filter_flush.flush_filters(ctx, report) is False

        assert [c.args[0] for c in ctx.plextv.update_user_filters.call_args_list] == [203, 202]
        assert set(report.unflushed_filter_writes) == {202, 203}

    def test_a_flush_never_sends_a_filter_missing_the_excludes_this_run_wrote(self, world):
        ctx, report = world.ctx(), _report()
        self._written(world, ctx, report, [202])
        written = enforced_excludes(world.filter_of(202))
        # plex.tv answers the flush read with an older value that lacks what the run wrote.
        world.state.users[202].filters["filterMovies"] = "label!=Shortlist_sarah"

        assert filter_flush.flush_filters(ctx, report) is True

        assert {x for x in written if x.startswith(("shortlist_", "shortlistgroup_"))} <= enforced_excludes(
            world.filter_of(202)
        )

    def test_a_flush_where_every_written_account_left_fails_and_stays_owed(self, world):
        ctx, report = world.ctx(), _report()
        sent = self._written(world, ctx, report, [202, 203])
        world.state.users.pop(202)
        world.state.users.pop(203)

        assert filter_flush.flush_filters(ctx, report) is False

        assert sent == []
        assert set(report.unflushed_filter_writes) == {202, 203}

    def test_a_dry_run_flush_writes_nothing(self, world):
        ctx = world.ctx(dry_run=True)
        report = self._privacy_sync(world, ctx)

        assert report.ok
        assert all(world.filter_of(a) == "" for a in CODES)

    def test_a_first_row_merged_early_is_flushed_before_the_function_returns(self, world):
        ctx, report = world.ctx(), _report()
        for account_id in CODES:
            world.state.users[account_id].filters.update({"filterMovies": "", "filterTelevision": ""})
        ctx.group_codes = {}
        ctx.config.group_labels = False
        users = [world.profile(a) for a in CODES]
        stored = {NAMES[a]: f"Shortlist_{NAMES[a]}" for a in CODES}
        start = world.clock[0]

        assert _exclude_first_rows(
            ctx, users, stored, report, who="sarah", planned={}, start_rows={}, start_marked=None
        )

        assert world.clock[0] - start >= FLUSH_GAP_S, "the early merge waits out the flush gap before its re-send"
        assert world.foreign_rows_visible_to(202) == set() and world.foreign_rows_visible_to(203) == set()
        assert "Shortlist_sarah" in world.filter_of(203)

    def test_an_exception_after_some_writes_still_flushes_them(self, world, monkeypatch):
        ctx = world.ctx()
        for account_id in CODES:
            world.state.users[account_id].filters.update({"filterMovies": "", "filterTelevision": ""})
        ctx.config.group_labels = False
        ctx.group_codes = {}
        ctx.unmanaged_account_ids = {203}

        def boom(*_args, **_kwargs):
            raise RuntimeError("PMS fell over")

        monkeypatch.setattr(pipeline, "_leave_sharing_alone", boom)

        with pytest.raises(RuntimeError):
            engine_run(ctx, [])

        assert world.foreign_rows_visible_to(201) == set()
        assert world.foreign_rows_visible_to(202) == set(), "this write came inside the gap and needs the flush"


class _Died(BaseException):
    """The process going away: nothing in the engine may catch it."""


def _die(*_args, **_kwargs):
    raise _Died


class TestAFlushOwedOutlivesItsPass:
    def _unflushed_pass(self, world: World) -> MemoryFlushDebt:
        """A privacy sync that writes every filter and dies in the wait before its flush."""
        for account_id in CODES:
            world.state.users[account_id].filters.update({"filterMovies": "", "filterTelevision": ""})
        debt = MemoryFlushDebt()
        ctx = world.ctx(debt=debt)
        ctx.config.group_labels = False
        ctx.group_codes = {}
        ctx.sleep = _die
        with pytest.raises(_Died):
            engine_run(ctx, [])
        assert world.foreign_rows_visible_to(202) | world.foreign_rows_visible_to(203), "writes the PMS never applied"
        return debt

    def _next_pass(self, world: World, debt: MemoryFlushDebt, *, dry_run: bool = False) -> EngineContext:
        ctx = world.ctx(debt=debt, dry_run=dry_run)
        ctx.config.group_labels = False
        ctx.group_codes = {}
        return ctx

    def test_the_next_pass_makes_the_server_apply_it_though_it_writes_nothing_of_its_own(self, world):
        debt = self._unflushed_pass(world)

        report = engine_run(self._next_pass(world, debt), [])

        assert report.ok
        assert report.filter_writes == {}
        assert report.filter_flushed
        assert not debt.owed()
        for account_id in CODES:
            assert world.foreign_rows_visible_to(account_id) == set()

    def test_the_next_pass_promotes_nothing_while_the_owed_flush_cannot_be_made(self, world, monkeypatch):
        debt = self._unflushed_pass(world)
        ctx = self._next_pass(world, debt)
        monkeypatch.setattr(ctx.plextv, "update_user_filters", MagicMock(side_effect=RuntimeError("plex.tv 503")))

        report = engine_run(ctx, [])

        assert "share-filter writes could not be flushed to the server" in report.promotion_blockers
        assert debt.owed()

    def test_a_dry_run_leaves_the_flush_owed(self, world):
        debt = self._unflushed_pass(world)
        before = {a: world.state.users[a].unpushed_filters for a in CODES}

        engine_run(self._next_pass(world, debt, dry_run=True), [])

        assert debt.owed()
        assert {a: world.state.users[a].unpushed_filters for a in CODES} == before


class TestATrimThatNeverReachedItsCheck:
    def test_the_verification_is_gone_before_the_write_so_the_next_merge_puts_the_labels_back(self, world):
        verified = {201: CODES[201]}
        ctx = world.ctx()
        ctx.group_verified = dict(verified)
        ctx.forget_group_verification = lambda account_id: verified.pop(account_id, None)
        ctx.sleep = _die

        with pytest.raises(_Died):
            _run_step(world, ctx, [world.profile(201)], _report())

        assert "Shortlist_mike" not in world.filter_of(201), "the trim was written"
        assert verified == {}
        after = world.ctx()
        after.group_verified = verified
        engine_run(after, [])
        assert "Shortlist_mike" in world.filter_of(201)

    def test_the_record_is_already_gone_when_the_trim_is_sent(self, world, monkeypatch):
        ctx = world.ctx(verified=(201,))
        order: list[str] = []
        ctx.forget_group_verification = lambda _account_id: order.append("forgotten")
        send = ctx.plextv.update_user_filters

        def sent(account_id, fields):
            order.append("sent")
            send(account_id, fields)

        monkeypatch.setattr(ctx.plextv, "update_user_filters", sent)

        _run_step(world, ctx, [world.profile(201)], _report())

        assert order[:2] == ["forgotten", "sent"]

    def test_a_clean_check_records_the_verification_again(self, world):
        ctx, report = world.ctx(verified=(201,)), _report()
        forgotten: list[int] = []
        ctx.forget_group_verification = forgotten.append

        _run_step(world, ctx, [world.profile(201)], report)

        assert forgotten == [201]
        assert report.group_verifications == {201: CODES[201]}


class TestPrivacySyncNeverTrims:
    def test_a_privacy_sync_creates_no_sentinel_and_trims_nothing(self, world):
        ctx = world.ctx()
        for account_id in CODES:
            world.state.users[account_id].filters.update({"filterMovies": "", "filterTelevision": ""})
        next_key = world.state.next_rating_key

        report = engine_run(ctx, [])

        assert report.trim_ran is False
        assert world.state.next_rating_key == next_key, "no collection was created"
        assert report.filter_trims == {}
        for account_id, code in CODES.items():
            assert {x.casefold() for x in group_excludes(code)} <= enforced_excludes(world.filter_of(account_id))

    def test_leaving_an_account_alone_clears_its_group_excludes_and_its_record(self, world):
        ctx = world.ctx()
        ctx.unmanaged_account_ids = {203}

        report = engine_run(ctx, [])

        assert "shortlistgroup" not in world.filter_of(203).lower()
        assert "shortlist_" not in world.filter_of(203).lower()
        assert 203 in report.group_verifications_cleared
        assert 201 not in report.group_verifications_cleared


class TestEveryAccountOnTheServerIsCovered:
    """Accounts that are not in the run (disabled, paused, no Shortlist row) carry the long filters too."""

    def test_accounts_outside_the_run_are_verified_and_trimmed(self, world):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()

        ok = _trim_phase(ctx, [world.profile(201)], STORED, report)

        assert ok
        assert set(report.filter_trims) == set(CODES)
        for account_id, code in CODES.items():
            assert world.filter_of(account_id) == "label!=" + ",".join(sorted(group_excludes(code)))
            assert world.foreign_rows_visible_to(account_id) == set()

    def test_accounts_outside_the_run_are_verified_when_they_have_no_record(self, world):
        ctx, report = world.ctx(), _report()

        _trim_phase(ctx, [world.profile(201)], STORED, report)

        assert report.group_verifications == CODES

    def test_an_account_with_no_code_uses_the_pair_and_is_verified_then_trimmed(self, world):
        pair = group_excludes(None)
        world.state.users[203].filters.update(
            {name: "label!=" + ",".join(sorted(pair | {"Shortlist_sarah", "Shortlist_mike"})) for name in FIELDS}
        )
        ctx = world.ctx()
        del ctx.group_codes[203]

        first = _report()
        _trim_phase(ctx, [world.profile(201)], STORED, first)

        assert first.group_verifications[203] == PAIR_CODE
        assert "Shortlist_sarah" in world.filter_of(203), "verified this run, trimmed the next"

        ctx.group_verified = dict(first.group_verifications)
        second = _report()
        assert _trim_phase(ctx, [world.profile(201)], STORED, second)

        assert world.filter_of(203) == "label!=" + ",".join(sorted(pair))
        assert world.foreign_rows_visible_to(203, lists_own_row=False) == set()

    def test_the_owner_a_left_alone_account_and_a_profiled_account_are_never_touched(self, world):
        state = world.state
        state.users[202].restriction_profile = "older_kid"
        state.users[202].restricted = state.users[202].home = True
        ctx = world.ctx(verified=tuple(CODES))
        ctx.unmanaged_account_ids = {203}
        before = {a: world.filter_of(a) for a in (202, 203)}

        _trim_phase(ctx, [world.profile(201)], STORED, _report())

        assert {a: world.filter_of(a) for a in (202, 203)} == before


class TestAPersonWhoGotNoRowLeavesNoNameBehind:
    """A run excludes everyone who might get a row before it builds any. Someone who then gets none has a name in
    every filter that hides nothing."""

    STORED: ClassVar = {slug: label for slug, label in STORED.items() if slug != "jess"}

    def _jess_has_no_row(self, world: World) -> None:
        del world.state.collections[ROW_KEYS[203]]

    def test_the_name_is_trimmed_and_the_next_run_does_not_write_it_again(self, world):
        self._jess_has_no_row(world)
        ctx, users = world.ctx(verified=tuple(CODES)), [world.profile(a) for a in CODES]
        assert "Shortlist_jess" in world.filter_of(201) and "Shortlist_jess" in world.filter_of(202)

        assert _trim_phase(ctx, users, self.STORED, _report())

        trimmed = {a: world.filter_of(a) for a in CODES}
        assert trimmed == {a: "label!=" + ",".join(sorted(group_excludes(code))) for a, code in CODES.items()}
        ctx.plex.invalidate_collections_cache()
        start_rows = ctx.plex.owned_collections()
        start_marked = (ctx.plex.marked_account_ids(), set(ctx.plex.marked_collections()))
        stored = {slug: row.label for slug, row in start_rows.items()}
        assert _exclude_first_rows(
            ctx,
            users,
            stored,
            _report(),
            who="new rows",
            planned={"jess": "Shortlist_jess"},
            start_rows=start_rows,
            start_marked=start_marked,
        )
        assert {a: world.filter_of(a) for a in CODES} == trimmed

    def test_a_first_row_built_after_the_trim_is_hidden_from_everyone_else(self, world):
        self._jess_has_no_row(world)
        assert _trim_phase(world.ctx(verified=tuple(CODES)), [world.profile(a) for a in CODES], self.STORED, _report())

        world.state.collections[ROW_KEYS[203]] = FakeCollection(
            rating_key=ROW_KEYS[203],
            title="Row of jess" + row_marker(203),
            section_id=1,
            labels=["Shortlist", "Shortlist_jess", *(x.capitalize() for x in row_group_labels(CODES[203]))],
        )

        assert world.foreign_rows_visible_to(201) == set()
        assert world.foreign_rows_visible_to(202) == set()

    def test_the_name_of_a_person_with_no_code_stays(self, world):
        self._jess_has_no_row(world)
        ctx, users = world.ctx(verified=(201, 202)), [world.profile(a) for a in CODES]
        users[2].group_code = None

        assert _trim_phase(ctx, users, self.STORED, _report())

        assert "Shortlist_jess" in world.filter_of(201), "their row would carry no group label to hide it by"
        assert "Shortlist_mike" not in world.filter_of(201), "everyone else is still trimmed"

    @pytest.mark.parametrize("missing", [(202,), tuple(CODES)], ids=["one-row", "every-row"])
    @pytest.mark.parametrize("known_from", ["this-run", "ledger"])
    def test_a_row_missing_from_the_listing_is_not_a_person_without_one(self, world, missing, known_from):
        """Plex can answer 200 with rows left out. Mike's row lacks its group labels, so only the name hides it."""
        world.state.collections[ROW_KEYS[202]].labels = ["Shortlist", "Shortlist_mike"]
        ctx, stored = world.ctx(verified=tuple(CODES)), dict(STORED)
        if known_from == "ledger":
            stored = {}
            ctx.delivered_keys = {(NAMES[a], "picked", "1"): ROW_KEYS[a] for a in CODES}
        left_out = {ROW_KEYS[a]: world.state.collections.pop(ROW_KEYS[a]) for a in missing}

        _trim_phase(ctx, [world.profile(a) for a in CODES], stored, _report())

        world.state.collections.update(left_out)
        assert "Shortlist_mike" in world.filter_of(201) and "Shortlist_mike" in world.filter_of(203)
        assert world.foreign_rows_visible_to(201) == set()
        assert world.foreign_rows_visible_to(203) == set()


def _strip_group_labels_after_the_read(world: World, owner: int) -> None:
    """The server drops an owner's group labels after the engine read them: whoever is trimmed then sees the row."""
    world.state.collections[ROW_KEYS[owner]].labels = ["Shortlist", f"Shortlist_{NAMES[owner]}"]


def _sentinels_left(world: World) -> list[str]:
    return [t for t in world.titles() if t.startswith(SENTINEL_TITLE_PREFIX)]


class TestALeakResetsTheVerification:
    def _leak(self, world: World, *, verified: tuple[int, ...] = (201,)):
        ctx, report = world.ctx(verified=verified), _report()
        ok = _run_step(
            world,
            ctx,
            [world.profile(a) for a in verified],
            report,
            after_read=lambda: _strip_group_labels_after_the_read(world, 202),
        )
        return ctx, report, ok

    def test_a_leaking_account_is_cleared_so_the_next_merge_re_adds_its_labels_and_it_is_verified_again(self, world):
        _ctx, report, ok = self._leak(world)

        assert ok is False
        assert report.group_verifications_cleared == [201]

    def test_an_unreadable_listing_after_the_trim_counts_as_a_leak(self, world, monkeypatch):
        monkeypatch.setattr(group_labels, "_exposed", lambda ctx, user, owned: None)

        _ctx, report, ok = self._leak(world)

        assert ok is False
        assert report.group_verifications_cleared == [201]
        assert report.filter_trims[201]["undone"] is True

    def test_one_failed_undo_write_does_not_stop_the_others_and_is_recorded(self, world, monkeypatch):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        real = ctx.plextv.update_user_filters

        def flaky(account_id, fields):
            puts_person_labels_back = any("shortlist_" in value.lower() for value in fields.values())
            if account_id == 202 and puts_person_labels_back:
                raise RuntimeError("plex.tv 503: PUT /api/users?X-Plex-Token=abc123")
            real(account_id, fields)

        monkeypatch.setattr(ctx.plextv, "update_user_filters", flaky)
        with captured_messages("ERROR") as errors:
            ok = _run_step(
                world,
                ctx,
                [world.profile(a) for a in CODES],
                report,
                after_read=lambda: _strip_group_labels_after_the_read(world, 201),
            )

        assert ok is False
        assert "Shortlist_sarah" in world.filter_of(203), "the account after the failed one was still put back"
        assert report.filter_trims[203]["undone"] is True
        assert report.filter_trims[202]["undone"] is False
        assert report.filter_trims[202]["undo_error"].startswith("RuntimeError")
        assert "abc123" not in report.filter_trims[202]["undo_error"], "a token never reaches a persisted entry"
        assert not any("abc123" in message for message in errors)
        assert {202, 203} <= set(report.group_verifications_cleared)
        assert any("could not be put back" in message for message in errors)


class TestTheCanary:
    def test_one_account_is_trimmed_and_checked_before_any_other(self, world):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        before = {a: world.filter_of(a) for a in (202, 203)}

        # trimming sarah (the canary) exposes mike's row to her
        ok = _run_step(
            world,
            ctx,
            [world.profile(a) for a in CODES],
            report,
            after_read=lambda: _strip_group_labels_after_the_read(world, 202),
        )

        assert ok is False
        assert set(report.filter_trims) == {201}
        assert {a: world.filter_of(a) for a in (202, 203)} == before, "nobody else was trimmed"
        assert report.trim_skipped == {"mike": "canary_leaked", "jess": "canary_leaked"}

    def test_a_canary_whose_flush_failed_is_not_trusted_and_stops_the_rest(self, world, monkeypatch):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        before = {a: world.filter_of(a) for a in (202, 203)}
        calls = []

        def flush_fails_first(flush_ctx, flush_report):
            calls.append(1)
            return False if len(calls) == 1 else filter_flush.flush_filters(flush_ctx, flush_report)

        monkeypatch.setattr(group_labels.filter_flush, "flush_filters", flush_fails_first)

        # the trim, once the server applies it, exposes mike's row
        ok = _run_step(
            world,
            ctx,
            [world.profile(a) for a in CODES],
            report,
            after_read=lambda: _strip_group_labels_after_the_read(world, 202),
        )

        assert ok is False
        assert len(calls) == 1, "nothing else was flushed after the canary"
        assert report.filter_trims[201]["verified"] is False
        assert report.group_verifications_cleared == [201]
        assert set(report.filter_trims) == {201}
        assert {a: world.filter_of(a) for a in (202, 203)} == before, "nobody else was trimmed"
        assert report.trim_skipped == {"mike": "canary_unflushed", "jess": "canary_unflushed"}

    def test_a_canary_whose_own_write_failed_stops_the_rest(self, world, monkeypatch):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        calls = []

        def fail(account_id, fields):
            calls.append(account_id)
            raise RuntimeError("plex.tv down")

        monkeypatch.setattr(ctx.plextv, "update_user_filters", fail)
        before = {a: world.filter_of(a) for a in CODES}

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert len(calls) == 1, "only the canary was attempted"
        assert {a: world.filter_of(a) for a in CODES} == before
        assert report.trim_skipped == {
            "sarah": "write_failed",
            "mike": "canary_write_failed",
            "jess": "canary_write_failed",
        }

    def test_a_write_that_raised_and_cannot_be_read_back_is_unconfirmed_and_blocks_promotion(self, world, monkeypatch):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        attempted = []
        list_users = ctx.plextv.list_users

        def raise_after_write(account_id, fields):
            attempted.append(account_id)
            raise RuntimeError("timed out")

        def list_users_unless_written():
            if attempted:
                raise RuntimeError("plex.tv down")
            return list_users()

        monkeypatch.setattr(ctx.plextv, "update_user_filters", raise_after_write)
        monkeypatch.setattr(ctx.plextv, "list_users", list_users_unless_written)

        ok = _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert not ok
        assert len(attempted) == 1, "only the canary was attempted"
        assert report.filter_trims[attempted[0]]["verified"] is False
        assert attempted[0] in report.group_verifications_cleared
        assert {"mike", "jess"} <= set(report.trim_skipped)

    def test_a_filter_the_owner_edits_while_the_canary_is_checked_keeps_the_edit(self, world, monkeypatch):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        put = ctx.plextv.update_user_filters

        def edit_mike_after_the_first_write(account_id, fields):
            put(account_id, fields)
            if account_id == 201 and "contentRating" not in world.filter_of(202):
                world.state.users[202].filters["filterMovies"] = f"contentRating!=R&{world.filter_of(202)}"

        monkeypatch.setattr(ctx.plextv, "update_user_filters", edit_mike_after_the_first_write)

        assert _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert world.filter_of(202).startswith("contentRating!=R&label!=")
        assert "Shortlist_sarah" not in world.filter_of(202), "still trimmed"
        assert report.filter_trims[202]["fields"]["filterMovies"][0].startswith("contentRating!=R&")

    @pytest.mark.parametrize(
        ("edit", "why"),
        [
            pytest.param("label=Kids", "allow_list", id="gained-an-allow-list"),
            pytest.param("", "group_excludes_missing", id="lost-its-group-excludes"),
        ],
    )
    def test_an_edit_that_makes_the_trim_unsafe_stops_that_account_only(self, world, monkeypatch, edit, why):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        put = ctx.plextv.update_user_filters

        def edit_mike_after_the_first_write(account_id, fields):
            put(account_id, fields)
            if account_id == 201:
                kept = f"{edit}&{world.filter_of(202)}" if edit else ""
                world.state.users[202].filters["filterMovies"] = kept

        monkeypatch.setattr(ctx.plextv, "update_user_filters", edit_mike_after_the_first_write)

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert set(report.filter_trims) == {201, 203}
        assert report.trim_skipped["mike"] == why

    def test_an_account_that_cannot_be_read_again_is_not_trimmed(self, world, monkeypatch):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        before = {a: world.filter_of(a) for a in CODES}

        def down(_account_id):
            raise RuntimeError("plex.tv down")

        monkeypatch.setattr(ctx.plextv, "current_user", down)

        assert _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert {a: world.filter_of(a) for a in CODES} == before
        assert report.filter_trims == {}
        assert set(report.trim_skipped) == {"sarah", "mike", "jess"}

    @pytest.mark.parametrize("why", ["read_failed", "allow_list"])
    def test_a_canary_that_was_not_written_stops_the_rest(self, world, monkeypatch, why):
        """Only the canary is refused here; the others could be trimmed, but nobody would have gone first."""
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        before = {a: world.filter_of(a) for a in (202, 203)}
        current_user = ctx.plextv.current_user

        def refuse_the_canary(account_id):
            if account_id == 201 and why == "read_failed":
                raise RuntimeError("plex.tv down")
            return current_user(account_id)

        monkeypatch.setattr(ctx.plextv, "current_user", refuse_the_canary)
        plan_trims = group_labels._plan_trims

        def edit_sarah_after_the_plan(candidates, row_groups, report_):
            planned = plan_trims(candidates, row_groups, report_)
            if why == "allow_list" and len(candidates) > 1:
                world.state.users[201].filters["filterMovies"] = f"label=Kids&{world.filter_of(201)}"
            return planned

        monkeypatch.setattr(group_labels, "_plan_trims", edit_sarah_after_the_plan)

        assert _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert report.filter_trims == {}
        assert {a: world.filter_of(a) for a in (202, 203)} == before
        assert report.trim_skipped == {"sarah": why, "mike": "canary_skipped", "jess": "canary_skipped"}

    def test_an_account_whose_plex_cannot_be_opened_is_skipped_and_the_trimmed_ones_are_still_checked(self, world):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        pms_for_user = ctx.pms_for_user

        def down_for_jess_once_mike_is_trimmed(user):
            if user.plex_account_id == 203 and 202 in report.filter_trims:
                raise RuntimeError("Plex timed out")
            return pms_for_user(user)

        ctx.pms_for_user = down_for_jess_once_mike_is_trimmed

        assert _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert {a: trim["verified"] for a, trim in report.filter_trims.items()} == {201: True, 202: True}
        assert report.trim_skipped == {"jess": "read_failed"}
        assert not report.unflushed_filter_writes

    def test_an_account_whose_plex_cannot_be_opened_at_all_costs_only_itself(self, world):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        pms_for_user = ctx.pms_for_user

        def jess_is_down(user):
            if user.plex_account_id == 203:
                raise RuntimeError("Plex timed out")
            return pms_for_user(user)

        ctx.pms_for_user = jess_is_down

        assert _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert {a: trim["verified"] for a, trim in report.filter_trims.items()} == {201: True, 202: True}
        assert report.trim_skipped == {"jess": "read_failed"}

    def test_a_clean_canary_lets_the_rest_be_trimmed(self, world):
        ctx, report = world.ctx(verified=tuple(CODES)), _report()

        ok = _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert ok
        assert set(report.filter_trims) == set(CODES)


class TestAFailureInTheTrimPhaseNeverCrashesTheRun:
    def test_an_exception_while_verifying_is_logged_and_the_check_collections_are_removed(self, world, monkeypatch):
        ctx, report = world.ctx(), _report()
        monkeypatch.setattr(PlexClient, "visible_collection_keys", lambda self: (_ for _ in ()).throw(OSError("down")))
        with captured_messages("ERROR") as errors:
            ok = _trim_phase(ctx, [world.profile(201)], STORED, report)

        assert ok is True, "a trim that never ran changed nothing"
        assert errors
        assert _sentinels_left(world) == []
        assert report.filter_trims == {}

    def test_an_exception_after_a_trim_wrote_blocks_promotion_and_clears_the_record(self, world, monkeypatch):
        ctx, report = world.ctx(verified=(201,)), _report()

        def boom(*_args):
            raise RuntimeError("PMS fell over")

        monkeypatch.setattr(group_labels, "_exposed", boom)

        ok = _trim_phase(ctx, [world.profile(201)], STORED, report)

        assert ok is False, "a trim that was never read back may have leaked"
        assert 201 in report.group_verifications_cleared
        assert _sentinels_left(world) == []


class TestAnUntrustworthyEnumerationTrimsNothing:
    @pytest.mark.parametrize("verified", [(), tuple(CODES)], ids=["nothing verified yet", "all verified"])
    def test_rows_of_ours_that_all_read_unlabelled_are_not_a_server_without_rows(self, world, verified):
        for key in ROW_KEYS.values():
            world.state.collections[key].labels = []
        ctx, report = world.ctx(verified=verified), _report()
        before = {a: world.filter_of(a) for a in CODES}
        next_key = world.state.next_rating_key

        ok = _trim_phase(ctx, [world.profile(201)], STORED, report)

        assert ok is True
        assert {a: world.filter_of(a) for a in CODES} == before
        assert report.filter_trims == {} and report.group_verifications == {}
        assert world.state.next_rating_key == next_key, "no privacy check was created either"

    def test_a_person_with_a_row_that_spells_no_complete_code_keeps_their_label(self, world):
        world.state.collections[ROW_KEYS[202]].labels = ["Shortlist", "Shortlist_mike", "Shortlistgroup_0_0"]
        ctx, report = world.ctx(verified=tuple(CODES)), _report()

        ok = _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert ok
        assert "Shortlist_mike" in world.filter_of(201)
        assert "Shortlist_mike" in world.filter_of(203)
        assert "Shortlist_sarah" not in world.filter_of(202), "everyone else is still trimmed"


class TestVerificationNeedsALibraryTheAccountCanList:
    def test_an_account_shared_none_of_the_checked_libraries_gets_no_record(self, world):
        world.state.users[203].shared_sections = {99}
        ctx, report = world.ctx(), _report()

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert 203 not in report.group_verifications
        assert report.trim_skipped["jess"] == "no_library"
        assert {201, 202} <= set(report.group_verifications)

    def test_an_account_shared_one_library_is_recorded_from_that_library_alone(self, world):
        world.state.users[203].shared_sections = {1}
        ctx, report = world.ctx(), _report()

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert report.group_verifications[203] == 3

    def test_an_account_that_still_lists_the_check_in_one_of_its_libraries_gets_no_record(self, world):
        # Applied for library 1 only: the check in library 2 is still listed.
        world.state.users[203].unpushed_filters = {"filterMovies": world.filter_of(203), "filterTelevision": ""}
        ctx, report = world.ctx(), _report()

        _run_step(world, ctx, [world.profile(a) for a in CODES], report)

        assert 203 not in report.group_verifications
        assert report.trim_skipped["jess"] == "sentinel_visible"


def _add_unlabelled_row_of(world: World, owner: int, key: int = 9102) -> None:
    """A second row of `owner`'s whose label re-read came back empty: only its title marker says it is ours."""
    world.state.collections[key] = FakeCollection(
        rating_key=key, title=f"Second row of {NAMES[owner]}" + row_marker(owner), section_id=1, labels=[]
    )


class TestAMarkedRowThatReadsUnlabelledGivesNoCredit:
    def test_one_unlabelled_row_stops_every_trim(self, world):
        _add_unlabelled_row_of(world, 202)
        ctx, report = world.ctx(verified=tuple(CODES)), _report()
        before = {a: world.filter_of(a) for a in CODES}

        ok = _trim_phase(ctx, [world.profile(201)], STORED, report)

        assert ok is True
        assert {a: world.filter_of(a) for a in CODES} == before
        assert report.filter_trims == {} and report.group_verifications == {}

    def test_the_trim_check_counts_a_visible_marked_row_that_is_not_the_accounts_own(self, world):
        _add_unlabelled_row_of(world, 202)
        ctx = world.ctx()
        ctx.plex.invalidate_collections_cache()
        owned = ctx.plex.owned_collections()

        assert group_labels._exposed(ctx, world.profile(201), owned) == [9102]
        assert group_labels._exposed(ctx, world.profile(202), owned) == []


class TestATrimWriteThatRaisedMayStillHaveLanded:
    @staticmethod
    def _store_then_raise(ctx, monkeypatch, *, only_first: bool = True):
        real = ctx.plextv.update_user_filters
        calls = {"n": 0}

        def stored_then_lost(account_id, fields):
            calls["n"] += 1
            real(account_id, fields)
            if calls["n"] == 1 or not only_first:
                raise RuntimeError("plex.tv 502 after storing")

        monkeypatch.setattr(ctx.plextv, "update_user_filters", stored_then_lost)

    def test_a_write_plex_tv_kept_is_treated_as_trimmed_and_checked(self, world, monkeypatch):
        ctx, report = world.ctx(verified=(201,)), _report()
        self._store_then_raise(ctx, monkeypatch)

        _run_step(world, ctx, [world.profile(201)], report)

        assert "Shortlist_mike" not in world.filter_of(201)
        assert "sarah" not in report.trim_skipped
        assert report.filter_trims[201]["verified"] is True
        assert world.state.users[201].unpushed_filters is None, "the stored write was flushed"

    def test_a_kept_write_that_leaks_is_undone_and_cleared(self, world, monkeypatch):
        ctx, report = world.ctx(verified=(201,)), _report()
        self._store_then_raise(ctx, monkeypatch)

        _run_step(
            world, ctx, [world.profile(201)], report, after_read=lambda: _strip_group_labels_after_the_read(world, 202)
        )

        assert 201 in report.group_verifications_cleared
        assert report.filter_trims[201]["undone"] is True
        assert "Shortlist_mike" in world.filter_of(201)


class TestAFirstRowCreatedMidRunIsCreditedEarly:
    def test_every_verified_account_needs_no_write_for_a_row_created_this_run(self, world):
        """The start-of-run markers are the baseline, not the live listing: `create_collection` adds the new row to
        the live one, which would read as a marked row with unreadable labels and re-add the person label
        everywhere."""
        ctx = world.ctx(verified=(201, 202, 203))
        for account_id, code in CODES.items():
            others = {f"Shortlist_{n}" for b, n in NAMES.items() if b not in (account_id, 202)}
            enforced = f"label!={','.join(sorted(group_excludes(code) | others))}"
            world.state.users[account_id].filters.update({"filterMovies": enforced, "filterTelevision": enforced})
        world.state.collections.pop(ROW_KEYS[202])
        ctx.plex.invalidate_collections_cache()
        start_rows = ctx.plex.owned_collections()
        start_marked = pipeline._marked_or_none(ctx)
        section = ctx.plex.sections()[0]
        collection = ctx.plex.create_collection(section, "Row of mike" + row_marker(202), section.all(maxresults=1))
        ctx.plex.stored_label(collection, "Shortlist_mike", required=tuple(row_group_labels(2)))
        report = _report()
        users = [world.profile(a) for a in CODES]
        stored = {name: f"Shortlist_{name}" for name in NAMES.values()}

        assert _exclude_first_rows(
            ctx,
            users,
            stored,
            report,
            who="mike",
            planned={},
            start_rows=start_rows,
            start_marked=start_marked,
        )

        assert report.filter_writes == {}


class TestARowThatAppearsDuringDeliveryIsSweptBeforeTheMerge:
    """Plex created an unlabelled collection with one of our title markers in the middle of a run. Read at the
    merge it made the whole enumeration unbelievable, so every account's filter got one exclude per person."""

    STRAY_KEY = 9200

    def _ctx_with_a_stray_appearing_mid_run(self, world: World, *, dry_run: bool = False) -> EngineContext:
        ctx = world.ctx(dry_run=dry_run, verified=tuple(CODES))
        ctx.config.orphan_confirm_delay_s = 0.0
        for account_id, code in CODES.items():  # steady state: verified accounts hold group excludes alone
            trimmed = f"label!={','.join(sorted(group_excludes(code)))}"
            world.state.users[account_id].filters.update({"filterMovies": trimmed, "filterTelevision": trimmed})
        read_at_start = ctx.plex.owned_collections

        appeared = []

        def read_then_appear(*args, **kwargs):
            rows = read_at_start(*args, **kwargs)
            if not appeared:  # only after the run's first read of its rows, as in production
                appeared.append(self.STRAY_KEY)
                world.state.collections[self.STRAY_KEY] = FakeCollection(
                    rating_key=self.STRAY_KEY, title="Stray" + row_marker(202), section_id=1, labels=[]
                )
            return rows

        ctx.plex.owned_collections = read_then_appear
        return ctx

    def test_it_is_deleted_and_every_filter_keeps_group_excludes_instead_of_person_labels(self, world):
        ctx = self._ctx_with_a_stray_appearing_mid_run(world)

        report = engine_run(ctx, [])

        assert self.STRAY_KEY not in world.state.collections
        assert report.swept_rows == {"mike": ["Stray" + row_marker(202)]}
        for account_id, code in CODES.items():
            for name in FIELDS:
                written = enforced_excludes(world.filter_of(account_id, name))
                assert {x.casefold() for x in group_excludes(code)} <= written
                people = {f"shortlist_{n}" for n in NAMES.values()}
                assert not people & written, f"account {account_id} got person labels: {sorted(written)}"

    def test_the_trim_is_not_skipped(self, world):
        ctx = self._ctx_with_a_stray_appearing_mid_run(world)

        report = engine_run(ctx, [world.profile(201)])

        assert self.STRAY_KEY not in world.state.collections
        assert report.trim_ran is True, report.error

    def test_the_delete_comes_before_the_first_filter_write(self, world, monkeypatch):
        ctx = self._ctx_with_a_stray_appearing_mid_run(world)
        for account_id in CODES:  # unfiltered accounts, so the merge has something to write
            world.state.users[account_id].filters.update({"filterMovies": "", "filterTelevision": ""})
        events: list[str] = []
        real_delete = PlexClient.delete_owned_collection
        real_put = PlexTvClient.update_user_filters

        def delete(self, collection):
            events.append("delete")
            return real_delete(self, collection)

        def put(self, plex_account_id, fields):
            events.append("filter write")
            return real_put(self, plex_account_id, fields)

        monkeypatch.setattr(PlexClient, "delete_owned_collection", delete)
        monkeypatch.setattr(PlexTvClient, "update_user_filters", put)

        engine_run(ctx, [])

        assert events.count("delete") == 1
        assert "filter write" in events
        assert events.index("delete") < events.index("filter write")

    def test_a_failed_second_sweep_does_not_abort_the_run(self, world, monkeypatch):
        ctx = self._ctx_with_a_stray_appearing_mid_run(world)
        calls: list[int] = []
        real_sweep = pipeline.sweep_broken_rows

        def sweep(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("http://pms/?X-Plex-Token=secret")
            return real_sweep(*args, **kwargs)

        monkeypatch.setattr(pipeline, "sweep_broken_rows", sweep)
        before = {a: world.filter_of(a) for a in CODES}
        with captured_messages() as messages:
            report = engine_run(ctx, [])

        assert len(calls) == 2
        assert report.error is None
        # The stray survived, so the merge fell back to person labels: a changed filter proves it still ran.
        assert any(world.filter_of(a) != before[a] for a in CODES), "the merge did not run"
        assert any("RuntimeError" in m for m in messages)
        assert not any("secret" in m for m in messages)

    @pytest.mark.parametrize("dry_run", [False, True], ids=["live", "dry_run"])
    def test_each_swept_row_is_announced_once(self, world, dry_run):
        """A dry run's two sweeps both find the row; only one of them may say so."""
        ctx = self._ctx_with_a_stray_appearing_mid_run(world, dry_run=dry_run)
        writes: list = []
        ctx.on_write = writes.append

        engine_run(ctx, [])

        assert [w for w in writes if isinstance(w, RowSwept)] == [RowSwept("mike", "Stray" + row_marker(202))]

    def test_a_dry_run_deletes_nothing_and_reports_the_delete(self, world):
        ctx = self._ctx_with_a_stray_appearing_mid_run(world, dry_run=True)

        report = engine_run(ctx, [])

        assert self.STRAY_KEY in world.state.collections
        assert report.swept_rows == {"mike": ["Stray" + row_marker(202)]}
