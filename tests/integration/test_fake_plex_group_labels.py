"""The fake PMS answers batch label edits and per-account collection listings as the recorded server does."""

from __future__ import annotations

import json

import httpx
import pytest

from shortlist.engine.clients.plex_pms import PlexClient
from tests.fakes.fake_plex import FakeCollection, FakePlexState, FakeUser, make_fake_plex, make_fake_plextv
from tests.unit.clients_support import FIXTURES
from tests.uvicorn_thread import UvicornThread

pytestmark = pytest.mark.integration

GROUP = "shortlistgroup_3_1"


@pytest.fixture
def fake():
    state = FakePlexState()
    state.users[201] = FakeUser(id=201, username="sarah")
    for key in (1, 2, 3):
        state.collections[key] = FakeCollection(
            rating_key=key, title=f"Row {key}", section_id=1, labels=["Zz_keep_a", "Zz_keep_b"]
        )
    server = UvicornThread(make_fake_plex(state)).start()
    yield state, server.url
    server.stop()


def _recorded_labels_after(step_prefix: str) -> list[str]:
    steps = json.loads((FIXTURES / "pms_collection_label_batch_edit.json").read_text())["steps"]
    step = next(s for s in steps if s["step"].startswith(step_prefix))
    return step["labels_after"]["<rk1>"]


def test_batch_add_keeps_existing_labels_as_recorded(fake):
    state, url = fake
    PlexClient(url, state.owner_token).edit_labels_batch("1", [1, 2], "zz_added_x")

    assert sorted(state.collections[1].labels) == _recorded_labels_after("(a)")
    assert sorted(state.collections[2].labels) == _recorded_labels_after("(a)")
    assert state.collections[3].labels == ["Zz_keep_a", "Zz_keep_b"]


def test_batch_remove_takes_only_that_label(fake):
    state, url = fake
    client = PlexClient(url, state.owner_token)
    client.edit_labels_batch("1", [1, 2], "zz_added_x")

    client.edit_labels_batch("1", [1, 2], "zz_added_x", remove=True)

    assert sorted(state.collections[1].labels) == _recorded_labels_after("(c)")


def test_a_label_already_there_is_not_added_twice_whatever_its_case(fake):
    state, url = fake
    PlexClient(url, state.owner_token).edit_labels_batch("1", [1], "ZZ_KEEP_A")

    assert state.collections[1].labels == ["Zz_keep_a", "Zz_keep_b"]


def test_a_shared_account_lists_only_collections_its_filter_admits(fake):
    state, url = fake
    PlexClient(url, state.owner_token).edit_labels_batch("1", [2], GROUP)
    state.users[201].filters["filterMovies"] = f"label!={GROUP}"

    seen_by_sarah = PlexClient(url, "server-201").visible_collection_keys()
    seen_by_owner = PlexClient(url, state.owner_token).visible_collection_keys()

    assert seen_by_sarah == {1, 3}
    assert seen_by_owner == {1, 2, 3}


def test_filter_lag_serves_the_old_filter_for_n_reads(fake):
    state, url = fake
    PlexClient(url, state.owner_token).edit_labels_batch("1", [2], GROUP)
    state.filter_lag_reads = 4  # two libraries, so two full reads
    sarah = PlexClient(url, "server-201")
    plextv = UvicornThread(make_fake_plextv(state)).start()
    try:
        httpx.put(
            f"{plextv.url}/api/users/201",
            params={"filterMovies": f"label!={GROUP}"},
            headers={"X-Plex-Token": state.owner_token},
        ).raise_for_status()
    finally:
        plextv.stop()

    reads = []
    for _ in range(4):
        sarah.invalidate_collections_cache()
        reads.append(sarah.visible_collection_keys())

    assert reads == [{1, 2, 3}, {1, 2, 3}, {1, 3}, {1, 3}]
