"""A Plex account that has just joined: what it can list while a pass is still working (#327)."""

from __future__ import annotations

import pytest

from shortlist.engine import pipeline
from shortlist.engine.models import FilterWritten
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.privacy import enforced_excludes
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
    at_sweep: list[str] = []
    monkeypatch.setattr(pipeline, "_sweep_phase", lambda ctx, report: at_sweep.append(world.filter_of(KIM)) or False)

    engine_run(_ctx(world, **changes), [])

    assert at_sweep == [""]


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
