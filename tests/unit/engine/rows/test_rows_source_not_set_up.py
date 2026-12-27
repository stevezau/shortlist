"""A row whose only source is not set up is kept as it is, and the run names the source."""

from dataclasses import replace

import pytest

from shortlist.engine import pipeline as pipeline_mod
from shortlist.engine.models import MediaType, Pick, RowSpec
from shortlist.engine.picking.candidates import GatherStats, gather_candidates
from tests.conftest import make_profile, plextv_user
from tests.unit.engine.picking.candidates_support import seed


def test_an_unusable_source_is_listed_with_what_it_is_missing(mock_tmdb):
    stats = GatherStats()

    pool = gather_candidates(mock_tmdb, [seed(1)], sources=["trakt"], trakt=None, stats=stats)

    assert pool == []
    assert [(s["source"], s["status"]) for s in stats.trace["sources"]] == [("trakt", "unavailable")]
    assert "Trakt" in stats.nothing_to_ask


def test_one_working_source_leaves_nothing_to_hold_back(mock_tmdb):
    stats = GatherStats()

    gather_candidates(mock_tmdb, [seed(1)], sources=["tmdb_similar", "trakt"], trakt=None, stats=stats)

    assert stats.nothing_to_ask == ""
    assert {s["source"]: s["status"] for s in stats.trace["sources"]} == {"tmdb_similar": "ok", "trakt": "unavailable"}


@pytest.mark.parametrize("rewatch", [False, True])
def test_only_a_row_that_needs_the_source_is_held_and_nobody_is_failed(ctx, mock_plextv, rewatch):
    mock_plextv.users = [plextv_user(100, "sarah")]
    ctx.config = replace(
        ctx.config,
        rows=[
            RowSpec(slug="picked", name_template="Picked for You", size=5, candidate_sources=["trakt"], rewatch=rewatch)
        ],
    )
    # A row they already have: rebuilt from an empty pool it would be written again without its weakest titles.
    ctx.previous_picks[("sarah", "picked", str(ctx.plex.sections()[0].key))] = [
        Pick(tmdb_id=tid, rating_key=1000 + tid, title=str(tid), rank=rank, reason="", media_type=MediaType.MOVIE)
        for rank, tid in enumerate((10, 20), start=1)
    ]

    user = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)]).users[0]

    assert user.status == "ok"
    if rewatch:
        # Built from what they finished, so the missing source holds nothing back.
        assert "Trakt is not set up" not in (user.reason or "")
        assert user.rows_considered == {"picked": "due"}
        return
    ctx.plex.create_collection.assert_not_called()
    assert "Trakt is not set up" in user.reason
    assert user.rows_considered == {"picked": "sources_unusable"}
    assert [s["status"] for g in user.trace["gathers"] for s in g["sources"]] == ["unavailable"]
