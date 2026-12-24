"""A low Plex rating stops a title seeding a row; it must not make the title look unwatched."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from tests.conftest import make_profile, make_watched, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401


def test_a_disliked_title_is_still_left_out_of_the_picks_as_watched(ctx: EngineContext, mock_plextv):
    ctx.config.dislike_threshold = 2.0
    ctx.history_source.fetch.return_value = [
        *[make_watched("Fargo", days_ago=i, tmdb_id=900, rating_key=999, user_rating=10.0) for i in range(1, 5)],
        make_watched("Candidate Ten", days_ago=2, tmdb_id=10, rating_key=1010, user_rating=2.0),
    ]
    mock_plextv.users = [plextv_user(100, "sarah")]

    report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

    assert report.ok, [(u.username, u.error) for u in report.users]
    assert [s["tmdb_id"] for s in report.users[0].trace["seeds"]] == [900], "the disliked title seeded"
    # The library holds 900, 10 and 20 and TMDB suggests 10 and 20; 10 is watched, however it was rated.
    assert [p.tmdb_id for p in report.users[0].picks] == [20]
