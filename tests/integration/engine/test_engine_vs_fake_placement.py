"""The engine against the fake PMS, plex.tv and TMDB: where rows sit on the Home shelf.

Rosters leave out accounts with a restriction profile, as ``context_builder.enabled_profiles`` does (see #76).
"""

from __future__ import annotations

from shortlist.engine.models import (
    HubAnchor,
    RowSpec,
)
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.delivery import strip_marker
from tests.integration.engine.engine_vs_fake_support import EngineConfig, clients, engine_ctx, roster
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


def _placement_ctx(state, pms_url, rows):
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(
            row_size=12,
            min_history=5,
            candidates_pre_rank=40,
            max_seeds=12,
            rows=rows(plex),
            rows_defined=True,
            manage_shelf_order=True,
        ),
    )
    users = roster(plextv)
    return plex, ctx, users


def test_the_default_placement_puts_our_rows_above_plex_own_hubs(fakes):
    """The SHIPPED default (no placement set = top of the shelf), through the whole stack, on a shelf
    whose first hub is one of Plex's own.

    This is the arrangement every new install gets, and nothing full-stack could express it: the fake
    served no built-in hubs, and modelled shelf order as the insertion order of its collections, so a
    built-in could neither be moved nor moved past. Reaching the top therefore meant moving
    `movie.recentlyadded`, which the fake answered with a 500 that `_apply_placement` swallows.
    """
    state, pms_url, _tmdb_app = fakes
    plex, ctx, users = _placement_ctx(
        state,
        pms_url,
        lambda _plex: [RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=12)],
    )

    report = engine_run(ctx, users)

    assert not report.error, report.error
    failures = [e for e in report.hub_orderings if not e.placed]
    assert not failures, f"the default placement must not fail against a built-in: {failures}"
    for section in plex.sections():
        titles = [getattr(h, "title", "") for h in section.managedHubs()]
        assert "Recently Added" in titles, titles
        ours = [n for n, t in enumerate(titles) if "Picked for You" in t]
        assert ours, titles
        assert max(ours) < titles.index("Recently Added"), f"our rows must sit ABOVE Plex's own hub, got {titles}"


def test_a_row_renamed_in_place_does_not_make_the_next_pass_rebuild_the_shelf(fakes):
    """A rename leaves the shelf as it was, and the ordering pass must see that.

    Plex's manage listing keeps the title a collection had when it was promoted, and the fake now does
    too (`pms_managed_hub_renamed_collection.json`). While hubs were matched to rows by title, every
    row renamed in place read as a foreign hub, so the pass rebuilt the whole shelf and reported each
    row as put back. On a large production server that happened on most nights, because `{top_seed}` rows are renamed
    whenever their seed changes, and it is what kept the "something else is reordering" bell ringing.
    """
    state, pms_url, _tmdb_app = fakes

    def rows(gems_title: str):
        def build(p):
            return [
                RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=8),
                RowSpec(
                    slug="gems",
                    name_template=gems_title,
                    size=8,
                    hub_anchors={str(s.key): HubAnchor(anchor_row="picked") for s in p.sections()},
                ),
                # A row BELOW the renamed one, as that server's shared row sits below "Because you watched".
                # Without it a misread renamed row is simply the next foreign hub after `picked`, the
                # arrangement comes out the same, and this test passes with the bug in place.
                RowSpec(
                    slug="classics",
                    name_template="Classics {library_name}",
                    size=8,
                    hub_anchors={str(s.key): HubAnchor(anchor_row="gems") for s in p.sections()},
                ),
            ]

        return build

    plex, ctx, users = _placement_ctx(state, pms_url, rows("Hidden Gems {library_name}"))
    first = engine_run(ctx, users)
    assert not first.error, first.error
    assert any(e.repositioned for e in first.hub_orderings), "precondition: the first pass placed the rows"

    ledger = {}
    prefixes = (("Hidden Gems", "gems"), ("Classics", "classics"))
    for user in users:
        for section in plex.sections():
            for c in plex.find_owned_collections(section, f"shortlist_{user.slug}"):
                title = strip_marker(c.title)
                slug = next((row for prefix, row in prefixes if title.startswith(prefix)), "picked")
                ledger[(user.slug, slug, str(section.key))] = c.ratingKey
    shelf_before = {s.key: [h.identifier for h in s.managedHubs()] for s in plex.sections()}

    plex, ctx, users = _placement_ctx(state, pms_url, rows("Buried Treasure {library_name}"))
    ctx.delivered_keys = ledger
    second = engine_run(ctx, users)

    assert not second.error, second.error
    renamed = [c for s in plex.sections() for c in plex.find_owned_collections(s, f"shortlist_{users[0].slug}")]
    assert any(strip_marker(c.title).startswith("Buried Treasure") for c in renamed), "precondition: renamed in place"
    stale = [strip_marker(h.title) for s in plex.sections() for h in s.managedHubs()]
    assert any(t.startswith("Hidden Gems") for t in stale), "precondition: the manage listing kept the old title"
    assert second.hub_orderings == [], second.hub_orderings
    assert {s.key: [h.identifier for h in s.managedHubs()] for s in plex.sections()} == shelf_before


def test_an_anchor_the_owner_switched_off_in_plex_is_reported_not_silently_skipped(fakes):
    """The other half: a row anchored to one of Plex's own hubs that the owner has switched OFF.

    It occupies no position a viewer can see, so there is nothing to sit beside — and it must be said
    out loud rather than leaving the row at the bottom for ever with the pass reporting success.
    """
    state, pms_url, _tmdb_app = fakes
    plex, ctx, users = _placement_ctx(
        state,
        pms_url,
        lambda p: [
            RowSpec(
                slug="picked",
                name_template="✨ {library_name} Picked for You",
                size=12,
                hub_anchors={str(s.key): HubAnchor(anchor_title="By Genre") for s in p.sections()},
            )
        ],
    )

    report = engine_run(ctx, users)

    assert not report.error, report.error
    refused = [e for e in report.hub_orderings if not e.placed]
    assert refused, f"anchoring to a switched-off built-in must be reported: {report.hub_orderings}"
    assert all(e.reason == "anchor not found" for e in refused), refused
    # And the shelf really carries Plex's own hubs, so this was not asserted against a shelf of ours.
    titles = [getattr(h, "title", "") for h in plex.sections()[0].managedHubs()]
    assert "Recently Added" in titles and "By Genre" in titles, titles
