"""The e2e harness's own rules: a stale SPA build, resetting the fake Plex, and checked setup writes."""

from __future__ import annotations

import os
from dataclasses import fields
from pathlib import Path

import pytest

from tests.e2e.conftest import SPA_BUILD_CONFIG, ShortlistApp, newest_build_input, restore_fake_plex
from tests.fakes.fake_plex import seed_state

pytestmark = pytest.mark.e2e


def _written(web: Path, name: str, mtime: int) -> Path:
    path = web / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")
    os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def web(tmp_path: Path) -> Path:
    for name in SPA_BUILD_CONFIG:
        _written(tmp_path, name, 1_000)
    _written(tmp_path, "src/main.tsx", 1_000)
    return tmp_path


@pytest.mark.parametrize(
    "name",
    ["index.html", "vite.config.ts", "tailwind.config.ts", "postcss.config.js", "package.json", "pnpm-lock.yaml"],
)
def test_a_change_outside_src_counts_as_a_build_input(web: Path, name: str) -> None:
    changed = _written(web, name, 2_000)

    assert newest_build_input(web) == changed


def test_a_test_file_is_not_a_build_input(web: Path) -> None:
    changed = _written(web, "src/pages/page.tsx", 2_000)
    _written(web, "src/test/setup.ts", 3_000)
    _written(web, "src/components/runs/callout.test.tsx", 3_000)

    assert newest_build_input(web) == changed


def test_a_reset_restores_every_field_but_the_one_the_harness_owns() -> None:
    state = seed_state()
    state.pms_url = "http://127.0.0.1:1"
    state.orphaned_titles.add("a deleted row")
    state.hub_order[1] = ["custom.collection.1.5001"]
    state.leaf_state[201] = {101: [1, 0]}
    state.invisible_to_show_read.add(301)
    state.write_gap_s = 30.0
    state.ignores_label_filter = True
    state.add_section(3, "movie", "Kids Movies")

    restore_fake_plex(state)

    fresh = seed_state()
    for field in fields(state):
        if field.name not in ("pms_url", "history"):
            assert getattr(state, field.name) == getattr(fresh, field.name), field.name
    assert state.pms_url == "http://127.0.0.1:1"
    assert len(state.history) > len(fresh.history), "the e2e watch history is longer than the seeded one"


def test_a_refused_setup_write_fails_at_the_call_that_made_it(app: ShortlistApp) -> None:
    with pytest.raises(AssertionError, match=r"PUT /api/settings answered 422"):
        app.put_settings({"requests.min_rating": "not a number"})


def test_api_returns_a_refusal_for_the_test_to_read(app: ShortlistApp) -> None:
    assert app.api("PUT", "/api/settings", json={"values": {"requests.min_rating": "not a number"}}).status_code == 422
