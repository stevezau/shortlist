"""The waits before a share filter is trusted: Plex applies a change seconds after it is written.

Here the fake PMS keeps serving an account's old filter for `LAG_S` of the virtual clock: longer than the flush's
own 5 s settle, shorter than the engine's 10 s apply wait. A check that does not wait reads the old filter and
believes it.
"""

from __future__ import annotations

from shortlist.engine.plex import group_labels
from shortlist.engine.plex.privacy import row_groups_of
from tests.integration import group_labels_support as trim
from tests.log_support import captured_messages

LAG_S = 8.0

# The same fake world as the trim tests: assigned here so pytest finds the two fixtures in this module.
_fake_servers = trim._fake_servers
world = trim.world


def test_an_account_whose_filter_applies_during_the_wait_is_still_verified(world):
    world.state.apply_lag_s = LAG_S
    # 202's last change is still being applied: the PMS has yet to see any excludes for them.
    late = world.state.users[202]
    late.stale_filters, late.stale_until = {"filterMovies": "", "filterTelevision": ""}, world.clock[0] + LAG_S
    ctx, report = world.ctx(), trim._report()

    trim._run_step(world, ctx, [world.profile(a) for a in trim.CODES], report)

    assert report.group_verifications == trim.CODES


def test_a_trim_that_exposes_a_row_is_caught_and_undone_although_the_filter_applies_late(world):
    world.state.apply_lag_s = LAG_S
    ctx, report = world.ctx(verified=(201,)), trim._report()
    ctx.plex.invalidate_collections_cache()
    owned = ctx.plex.owned_collections()
    # mike's row loses its group labels on the server after we read them: the trim then exposes it.
    world.state.collections[trim.ROW_KEYS[202]].labels = ["Shortlist", "Shortlist_mike"]
    # Another write just before (the merge's): the trim reaches the PMS only when the flush pushes it, so the
    # flush's own wait does not cover the apply lag.
    world.state.last_filter_write_at = world.clock[0]
    roster = {u.id: u for u in ctx.plextv.list_users()}
    with captured_messages("ERROR") as errors:
        ok = group_labels.verify_and_trim(
            ctx, [world.profile(201)], roster, owned, row_groups_of(owned.values()), report
        )

    assert ok is False
    assert report.filter_trims[201]["verified"] is False
    assert report.filter_trims[201]["undone"] is True
    assert report.group_verifications_cleared == [201]
    assert not any("after the trim was undone" in message for message in errors), "the undo check waits too"
    assert world.foreign_rows_visible_to(201) == set()
