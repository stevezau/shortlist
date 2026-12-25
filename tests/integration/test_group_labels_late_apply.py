"""The waits before a share filter is trusted: Plex applies a change seconds after it is written.

Here the fake PMS keeps serving an account's old filter for `LAG_S` of the virtual clock: longer than the flush's
own 5 s settle, shorter than the engine's 10 s apply wait. A check that does not wait reads the old filter and
believes it.
"""

from __future__ import annotations

import pytest
from loguru import logger

from shortlist.engine import group_labels
from shortlist.engine.privacy import row_groups_of
from tests.fakes.fake_plex import FakeUser
from tests.integration import test_group_labels_trim as trim

pytestmark = pytest.mark.integration

LAG_S = 8.0

# The same fake world as the trim tests: assigned here so pytest finds the two fixtures in this module.
_fake_servers = trim._fake_servers
world = trim.world


class _LateApply:
    def __init__(self, world: trim.World, monkeypatch):
        self.world = world
        self.stale: dict[int, tuple[dict[str, str], float]] = {}
        applied = FakeUser.effective_filters.fget

        def effective_filters(user: FakeUser) -> dict[str, str]:
            old, until = self.stale.get(user.id, ({}, 0.0))
            return old if world.clock[0] < until else applied(user)

        monkeypatch.setattr(FakeUser, "effective_filters", property(effective_filters))
        push = world.state.filter_written

        def filter_written(user: FakeUser, applied_before: dict[str, str]) -> None:
            # A push makes the PMS re-read every account, so any account it changes is late, not only the written one.
            users = list(world.state.users.values())
            before = {u.id: applied_before if u is user else dict(u.effective_filters) for u in users}
            push(user, applied_before)
            for other in users:
                if applied(other) != before[other.id]:
                    self.hold(other.id, before[other.id])

        monkeypatch.setattr(world.state, "filter_written", filter_written, raising=False)

    def hold(self, account_id: int, old: dict[str, str]) -> None:
        self.stale[account_id] = (dict(old), self.world.clock[0] + LAG_S)


def test_an_account_whose_filter_applies_during_the_wait_is_still_verified(world, monkeypatch):
    _LateApply(world, monkeypatch).hold(202, {"filterMovies": "", "filterTelevision": ""})
    ctx, report = world.ctx(), trim._report()

    trim._run_step(world, ctx, [world.profile(a) for a in trim.CODES], report)

    assert report.group_verifications == trim.CODES


def test_a_trim_that_exposes_a_row_is_caught_and_undone_although_the_filter_applies_late(world, monkeypatch):
    _LateApply(world, monkeypatch)
    ctx, report = world.ctx(verified=(201,)), trim._report()
    ctx.plex.invalidate_collections_cache()
    owned = ctx.plex.owned_collections("shortlist")
    # mike's row loses its group labels on the server after we read them: the trim then exposes it.
    world.state.collections[trim.ROW_KEYS[202]].labels = ["Shortlist", "Shortlist_mike"]
    # Another write just before (the merge's): the trim reaches the PMS only when the flush pushes it, so the
    # flush's own wait does not cover the apply lag.
    world.state.last_filter_write_at = world.clock[0]
    roster = {u.id: u for u in ctx.plextv.list_users()}
    errors: list[str] = []
    sink = logger.add(lambda m: errors.append(m.record["message"]), level="ERROR")

    try:
        ok = group_labels.verify_and_trim(
            ctx, [world.profile(201)], roster, owned, row_groups_of(owned.values()), report
        )
    finally:
        logger.remove(sink)

    assert ok is False
    assert report.filter_trims[201]["verified"] is False
    assert report.filter_trims[201]["undone"] is True
    assert report.group_verifications_cleared == [201]
    assert not any("after the trim was undone" in message for message in errors), "the undo check waits too"
    assert world.foreign_rows_visible_to(201) == set()
