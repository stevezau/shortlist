"""plexapi casts a library key to int; everything that stores or looks one up uses the string form."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition
from __future__ import annotations

from shortlist.engine import pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from tests.conftest import make_profile, plextv_user
from tests.unit.pipeline_support import ctx  # noqa: F401


def test_an_integer_keyed_library_is_indexed_delivered_and_recorded_under_its_string_key(
    ctx: EngineContext, mock_plextv
):
    ctx.plex.sections.return_value[0].key = 1
    mock_plextv.users = [plextv_user(100, "sarah")]

    report = pipeline_mod.run(ctx, [make_profile("sarah", account_id=100)])

    assert list(ctx.section_index) == ["1"]
    picks = report.users[0].picks
    assert {(p.section_key, p.library, p.rating_key) for p in picks} == {("1", "Movies", 1010), ("1", "Movies", 1020)}
    assert [entry["library_key"] for entry in report.users[0].breakdown] == ["1"]
