"""One collection that cannot be read or written must not leave the rows after it on screen."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from unittest.mock import MagicMock

import requests

import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.context import EngineContext
from tests.log_support import captured_messages


def _collection(rating_key: int, label: str = "Shortlist_robin") -> MagicMock:
    collection = MagicMock()
    collection.ratingKey = rating_key
    collection.title = f"row-{rating_key}"
    collection.labels = [MagicMock(tag=label)]
    return collection


def _converge(ctx: EngineContext, sections: list, **kw) -> pipeline_mod.RunReport:
    ctx.owner_slug = "owner"
    ctx.known_slugs = {1: "owner", 2: "robin"}
    ctx.plex.sections.return_value = sections
    ctx.plex.reads_as_on_owner_home.side_effect = lambda c: c.visibility().promotedToOwnHome
    report = pipeline_mod.RunReport(started_at=datetime.now(UTC))
    pipeline_mod.converge_phase(ctx, set(), report, **kw)
    return report


def _section(*collections: MagicMock) -> MagicMock:
    section = MagicMock(title="Movies", key=1)
    section.collections.return_value = list(collections)
    return section


def test_the_rows_after_a_failing_collection_are_still_taken_down(ctx: EngineContext):
    broken, stranded = _collection(1), _collection(2)
    broken.visibility.side_effect = RuntimeError("(500) server error")

    report = _converge(ctx, [_section(broken, stranded)])

    ctx.plex.demote_own_home.assert_called_once_with(stranded)
    assert report.converged == ["Shortlist_robin"]


def test_a_library_that_cannot_be_listed_does_not_stop_the_next_one(ctx: EngineContext):
    unlisted, stranded = _section(), _collection(2)
    unlisted.collections.side_effect = RuntimeError("(500) server error")

    report = _converge(ctx, [unlisted, _section(stranded)])

    assert report.converged == ["Shortlist_robin"]


def test_a_server_that_stopped_answering_ends_the_pass(ctx: EngineContext):
    rows = [_collection(n) for n in range(1, 11)]
    for row in rows:
        row.visibility.side_effect = requests.exceptions.ReadTimeout("read timed out")

    with captured_messages("DEBUG") as lines:
        _converge(ctx, [_section(*rows)])

    assert sum(row.visibility.called for row in rows) == pipeline_mod.PMS_GONE_AFTER
    assert any("stopped answering" in line for line in lines), lines


def test_an_orphan_a_dry_run_only_lists_is_no_sign_that_plex_still_answers(ctx: EngineContext):
    ctx.config.dry_run = ctx.may_delete_orphans = True
    rows = [_collection(n, "Shortlist_gone" if n % 3 == 0 else "Shortlist_robin") for n in range(1, 13)]
    for row in rows:
        row.visibility.side_effect = requests.exceptions.ReadTimeout("read timed out")

    report = _converge(ctx, [_section(*rows)])

    assert sum(row.visibility.called for row in rows) == pipeline_mod.PMS_GONE_AFTER
    assert report.orphans_removed == ["Shortlist_gone"]


def test_an_unknown_owners_row_is_demoted_under_the_write_lock_and_previewed_in_a_dry_run(ctx: EngineContext):
    stray = _collection(1, "Shortlist_gone")
    held: list[bool] = []
    ctx.write_lock = threading.Lock()
    ctx.plex.demote_all.side_effect = lambda *a, **kw: held.append(ctx.write_lock.locked()) or True
    ctx.plex.claims_any_surface.return_value = True

    _converge(ctx, [_section(stray)], may_delete=False)
    assert held == [True]

    ctx.config.dry_run = True
    with captured_messages("DEBUG") as lines:
        report = _converge(ctx, [_section(stray)], may_delete=False)

    assert held == [True], "a dry run writes nothing"
    assert any("[dry-run]" in line and "row-1" in line for line in lines), lines
    assert report.converged == ["Shortlist_gone"]
