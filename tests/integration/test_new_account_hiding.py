"""A Plex account that has just joined: what it can list while a pass is still working (#327)."""

from __future__ import annotations

import pytest

from shortlist.engine import pipeline
from shortlist.engine.models import FilterWritten
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.privacy import enforced_excludes, expected_verified_code
from tests.fakes.fake_plex import FakeUser
from tests.integration.group_labels_support import NAMES, World
from tests.integration.group_labels_support import _fake_servers as _fake_servers
from tests.integration.group_labels_support import world as world

KIM = 205
EVERYONE = set(NAMES)
PAIR = {"shortlistgroup_0_0", "shortlistgroup_0_1"}


def _join(world: World) -> None:
    """Kim accepts the invite: an empty filter, and a push that makes the Plex server re-read its accounts, so a
    filter written in the next few seconds is stored and never applied (measured: 1.4 s lost, 8 s applied)."""
    world.state.users[KIM] = FakeUser(id=KIM, username="kim")
    world.state.write_gap_s = 8.0
    world.state.last_filter_write_at = world.clock[0]
    world.clock[0] += 2


def _ctx(world: World, **changes):
    ctx = world.ctx(dry_run=changes.pop("dry_run", False))
    ctx.delivered_keys = {(name, "picked", "1"): 9000 + i for i, name in enumerate(NAMES.values(), start=1)}
    for name, value in changes.items():
        setattr(ctx if hasattr(ctx, name) else ctx.config, name, value)
    return ctx


def _sees(world: World) -> set[int]:
    return world.foreign_rows_visible_to(KIM, lists_own_row=False)


@pytest.fixture
def at_the_sweep(world, monkeypatch):
    """What Kim can list, and how long the pass has run, when it starts on its first slow step."""
    seen: list[tuple[set[int], float]] = []
    sweep = pipeline._sweep_phase

    def spy(ctx, report):
        seen.append((_sees(world), world.clock[0]))
        return sweep(ctx, report)

    monkeypatch.setattr(pipeline, "_sweep_phase", spy)
    return seen


def test_a_new_account_stops_seeing_private_rows_before_the_pass_does_anything_slow(world, at_the_sweep):
    _join(world)
    assert _sees(world) == EVERYONE, "with an empty filter it lists every private row"
    joined = world.clock[0]
    before = {a: dict(world.state.users[a].filters) for a in NAMES}

    report = engine_run(_ctx(world), [])

    visible, at = at_the_sweep[0]
    assert visible == set()
    assert at - joined < 20, "the full flush gap would leave it on show for half a minute"
    assert _sees(world) == set()
    assert not report.promotion_blockers
    assert {a: world.state.users[a].filters for a in NAMES} == before, "nobody else's filter changed"


def test_the_end_of_run_merge_still_adds_each_persons_label(world):
    """The group excludes earn no credit until the server is seen to apply them, so both must be there."""
    _join(world)
    writes: list[FilterWritten] = []
    ctx = _ctx(world)
    ctx.on_write = writes.append

    engine_run(ctx, [])

    for field in ("filterMovies", "filterTelevision"):
        hidden = enforced_excludes(world.filter_of(KIM, field))
        assert hidden == PAIR | {f"shortlist_{name}" for name in NAMES.values()}
    kims = [w for w in writes if isinstance(w, FilterWritten) and w.account_id == KIM]
    assert len(kims) == 2, "the early write is audited too"
    assert world.snapshots.get(KIM).filters["filterMovies"] == "", "saved as it was before the first write"


def test_a_condition_the_owner_set_on_the_new_account_is_kept(world, at_the_sweep):
    _join(world)
    world.state.users[KIM].filters["filterMovies"] = "contentRating=G"

    engine_run(_ctx(world), [])

    assert at_the_sweep[0][0] == set()
    assert world.filter_of(KIM).startswith("contentRating=G&label!=")


@pytest.mark.parametrize(
    "changes",
    [
        {"unmanaged_account_ids": {KIM}},
        {"group_labels": False},
        {"uninstalled": True},
        {"delivered_keys": {}},
        {"dry_run": True},
    ],
    ids=lambda changes: next(iter(changes)),
)
def test_nothing_is_written_early_when_there_is_nothing_to_write_or_the_owner_said_not_to(world, monkeypatch, changes):
    _join(world)
    at_sweep: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        pipeline,
        "_sweep_phase",
        lambda ctx, report: at_sweep.append((world.filter_of(KIM), dict(report.filter_writes))) or False,
    )

    engine_run(_ctx(world, **changes), [])

    assert at_sweep == [("", {})], "nothing written, and nothing reported as written: a dry run says it once"


def test_a_pass_with_nobody_new_writes_nothing_and_does_not_wait(world, at_the_sweep):
    started = world.clock[0]

    engine_run(_ctx(world), [])

    assert at_the_sweep[0][1] == started
    assert [w for w in world.state.writes if w[0] == "plextv"] == []


def test_plex_tv_failing_on_the_early_read_leaves_it_to_the_merge(world):
    _join(world)
    ctx = _ctx(world)
    read, calls = ctx.plextv.list_users, []

    def fail_once():
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("plex.tv is down")
        return read()

    ctx.plextv.list_users = fail_once

    engine_run(ctx, [])

    assert _sees(world) == set()


def test_an_account_plex_tv_fails_on_does_not_stop_the_re_send_for_the_one_before_it(world, at_the_sweep):
    _join(world)
    world.state.users[KIM + 1] = FakeUser(id=KIM + 1, username="lee")
    ctx = _ctx(world)
    send, failed = ctx.plextv.update_user_filters, []

    def fail_for_lee_once(account_id, fields):
        if account_id == KIM + 1 and not failed:
            failed.append(account_id)
            raise ConnectionError("plex.tv is down")
        send(account_id, fields)

    ctx.plextv.update_user_filters = fail_for_lee_once

    engine_run(ctx, [])

    assert failed, "the second write must fail, or this proves nothing"
    assert at_the_sweep[0][0] == set()


@pytest.mark.parametrize(("failing", "tried"), [({206}, [206, 207, KIM]), ({206, 207}, [206, 207])])
def test_one_account_plex_tv_fails_on_leaves_nobody_else_on_show_and_an_outage_stops_the_early_writes(
    world, at_the_sweep, failing, tried
):
    for account_id in (206, 207):
        world.state.users[account_id] = FakeUser(id=account_id, username=f"new{account_id}")
    _join(world)
    ctx = _ctx(world)
    send, early = ctx.plextv.update_user_filters, []

    def fail_for_some(account_id, fields):
        if not at_the_sweep:
            early.append(account_id)
            if account_id in failing:
                raise ConnectionError("plex.tv failed on this account")
        send(account_id, fields)

    ctx.plextv.update_user_filters = fail_for_some

    engine_run(ctx, [])

    assert list(dict.fromkeys(early)) == tried
    assert at_the_sweep[0][0] == (EVERYONE if len(failing) == 2 else set())
    assert _sees(world) == set(), "the merge covers whoever was left"


def test_a_re_send_plex_ignored_is_not_reported_as_plex_ignoring_the_filter(world, at_the_sweep):
    """With the re-send dropped and the merge's write to Kim failed, the flush is what makes Plex apply the early
    write. Home still shows the old filter for the seconds that takes."""
    _join(world)
    for (
        account_id,
        user,
    ) in world.state.users.items():  # one account of a kind is checked, so Kim is the only managed one
        user.home = user.restricted = account_id == KIM
    for collection in world.state.collections.values():
        collection.promoted_shared_home = True
    world.state.write_gap_s, world.state.apply_lag_s = 12.0, 20.0
    ctx = _ctx(world)
    ctx.token_for_user = lambda user: f"server-{user.plex_account_id}"
    send, failed, flushes = ctx.plextv.update_user_filters, [], []

    def fail_the_merge(account_id, fields):
        if at_the_sweep and account_id == KIM and not failed:
            failed.append(account_id)
            raise ConnectionError("plex.tv is down")
        if failed:
            flushes.append(account_id)
        send(account_id, fields)

    ctx.plextv.update_user_filters = fail_the_merge

    report = engine_run(ctx, [])

    assert at_the_sweep[0][0] == EVERYONE, "the re-send must have been dropped, or this proves nothing"
    assert failed and flushes and report.filter_flushed
    assert report.filters_not_enforced == {}
    assert not report.filters_enforcement_measured, "nor may the pass claim it looked and found nothing"
    world.clock[0] += 20
    assert _sees(world) == set()


def test_someone_who_joins_after_an_uninstall_stopped_partway_is_covered_by_the_merge(world):
    """Its rows are still on the server."""
    _join(world)

    engine_run(_ctx(world, uninstalled=True), [])

    assert _sees(world) == set()


def test_someone_who_left_and_came_back_is_not_trusted_from_their_last_visit(world):
    """The server was once seen to hide rows from Kim by the group excludes alone. That says nothing about the filter
    just written, so the person labels go on too, and the full flush still follows a re-send Plex dropped."""
    _join(world)
    world.state.write_gap_s = 12.0  # the early re-send comes 10 s after the write, and is dropped
    ctx = _ctx(world)
    ctx.group_verified = {KIM: expected_verified_code(None)}

    report = engine_run(ctx, [])

    assert _sees(world) == set()
    assert {f"shortlist_{name}" for name in NAMES.values()} <= enforced_excludes(world.filter_of(KIM))
    assert report.group_verifications_cleared == [KIM]
    assert not ctx.flush_debt.owed()


def test_the_early_re_send_leaves_the_flush_owed(world, monkeypatch):
    """A pass that dies after it is made good by the next one, and its audit must not say it flushed."""
    _join(world)
    ctx = _ctx(world)
    monkeypatch.setattr(pipeline, "_sweep_phase", lambda ctx, report: False)

    report = engine_run(ctx, [])

    assert ctx.flush_debt.owed()
    assert not report.filter_flushed


def test_someone_who_joins_and_leaves_during_a_pass_does_not_block_it(world, monkeypatch):
    """Theirs is the only filter written, so the flush has to go through somebody else."""
    _join(world)
    ctx = _ctx(world)
    sweep = pipeline._sweep_phase

    def leave_then_sweep(ctx, report):
        world.state.users.pop(KIM)
        return sweep(ctx, report)

    monkeypatch.setattr(pipeline, "_sweep_phase", leave_then_sweep)

    report = engine_run(ctx, [])

    assert not report.promotion_blockers
    assert not ctx.flush_debt.owed()


def test_an_account_with_an_unreadable_filter_does_not_stop_the_one_after_it(world, at_the_sweep):
    world.state.users[KIM - 1] = FakeUser(id=KIM - 1, username="lee")
    world.state.users[KIM - 1].filters["filterTelevision"] = "not a filter"
    _join(world)

    engine_run(_ctx(world), [])

    assert at_the_sweep[0][0] == set()


@pytest.mark.parametrize("field", ["filterMovies", "filterTelevision"])
def test_labels_an_invite_joined_with_a_pipe_are_made_to_work(world, at_the_sweep, field):
    """plexapi joins conditions with `|`, which Plex reads as OR, so the labels hide nothing."""
    _join(world)
    pair = "label!=shortlistgroup_0_0%2Cshortlistgroup_0_1"
    world.state.users[KIM].filters.update({"filterMovies": pair, "filterTelevision": pair})
    world.state.users[KIM].filters[field] = f"contentRating!=R|{pair}"

    engine_run(_ctx(world), [])

    assert enforced_excludes(world.filter_of(KIM, field)) >= PAIR
    assert at_the_sweep[0][0] == set()
