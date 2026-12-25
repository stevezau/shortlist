"""Rows Plex sorts, end to end against the fake PMS: create, update in place, and switch who sorts.

The fake answers as the recorded server does (`pms_smart_id_list_row.json`): a smart id-list row lists with
smart="1" and its rule as `content`, its children come back in the rule's sort, and a PUT to its items
endpoint replaces the rule and keeps the ratingKey.
"""

from __future__ import annotations

import pytest

from shortlist.engine.clients.plex_pms import PlexClient, is_smart, smart_row_sort
from shortlist.engine.delivery import row_marker, strip_marker
from shortlist.engine.models import EngineConfig, MediaType, Pick, RowSpec, plex_sort
from tests.conftest import make_profile
from tests.fakes.fake_plex import make_fake_plex, seed_state
from tests.unit.delivery_support import deliver_rows
from tests.uvicorn_thread import UvicornThread

pytestmark = pytest.mark.integration

RATING = "audienceRating:desc"


@pytest.fixture
def fake():
    state = seed_state()
    server = UvicornThread(make_fake_plex(state)).start()
    yield state, PlexClient(server.url, state.owner_token)
    server.stop()


def _picks(state, keys: list[int]) -> list[Pick]:
    return [
        Pick(
            tmdb_id=state.movies[k].tmdb_id,
            rating_key=k,
            title=state.movies[k].title,
            rank=n,
            reason="r",
            media_type=MediaType.MOVIE,
        )
        for n, k in enumerate(keys, start=1)
    ]


def _spec(**kw) -> RowSpec:
    return RowSpec(slug="gems", name_template="Gems", size=5, media="movie", **kw)


def _rows(state) -> list:
    return [c for c in state.collections.values() if "Shortlist_sarah" in c.labels]


def _deliver(plex: PlexClient, state, keys: list[int], spec: RowSpec) -> None:
    deliver_rows(
        plex,
        make_profile(),
        _picks(state, keys),
        EngineConfig(),
        spec,
        order_work=[],
        plex_sort=plex_sort(spec),
    )


class TestTheClient:
    def test_a_created_row_is_smart_and_lists_its_children_in_plexs_order(self, fake):
        state, plex = fake
        section = plex.sections(("movie",))[0]
        wanted = [101, 102, 103, 104]

        created = plex.create_smart_collection(section, "Row", wanted, RATING)

        assert is_smart(created) is True
        assert smart_row_sort(created) == RATING
        fake_row = state.collections[int(created.ratingKey)]
        assert fake_row.smart_ids == wanted
        expected = sorted(wanted, key=lambda k: state.movies[k].audience_rating, reverse=True)
        assert [i.ratingKey for i in created.items()] == expected

    def test_a_newest_first_row_lists_children_by_release_date_not_id(self, fake):
        state, plex = fake
        section = plex.sections(("movie",))[0]
        wanted = [101, 102, 103, 104]

        created = plex.create_smart_collection(section, "Row", wanted, "originallyAvailableAt:desc")

        expected = sorted(wanted, key=lambda k: state.movies[k].originally_available_at, reverse=True)
        assert expected != wanted
        assert [i.ratingKey for i in created.items()] == expected
        assert [str(i.originallyAvailableAt.date()) for i in created.items()] == [
            state.movies[k].originally_available_at for k in expected
        ]

    def test_a_created_row_joins_the_warm_collection_cache(self, fake):
        _state, plex = fake
        section = plex.sections(("movie",))[0]
        plex._section_collections(section)

        created = plex.create_smart_collection(section, "Row", [101], "random")

        assert created in plex._section_collections(section)

    def test_replacing_the_rule_keeps_the_row_and_skips_ids_that_are_gone(self, fake):
        state, plex = fake
        section = plex.sections(("movie",))[0]
        created = plex.create_smart_collection(section, "Row", [101, 102], RATING)

        plex.set_smart_items(created, [103, 104, 99999], "random")

        row = state.collections[int(created.ratingKey)]
        assert row.smart_ids == [103, 104, 99999]
        assert row.smart_sort == "random"
        assert sorted(i.ratingKey for i in plex.reread_collection(created).items()) == [103, 104]
        assert [c.ratingKey for c in plex.sections(("movie",))[0].collections()] == [created.ratingKey]


class TestDelivery:
    def test_a_plex_row_is_created_labelled_and_left_alone_when_nothing_changes(self, fake):
        state, plex = fake
        spec = _spec(sorted_by="plex", pick_order="rating")

        _deliver(plex, state, [101, 102, 103], spec)
        (row,) = _rows(state)
        _deliver(plex, state, [101, 102, 103], spec)

        assert row.smart_ids == [101, 102, 103]
        assert row.smart_sort == RATING
        assert "Shortlist" in row.labels
        assert row.mode == 0, "browse-hidden like every new row"
        assert strip_marker(row.title) == "Gems"
        assert row.smart_rule_writes == 0, "the PMS received no rule PUT"

    def test_a_changed_membership_rewrites_the_rule_and_keeps_the_ratingKey(self, fake):
        state, plex = fake
        spec = _spec(sorted_by="plex", pick_order="rating")
        _deliver(plex, state, [101, 102, 103], spec)
        (before,) = _rows(state)
        key = before.rating_key

        _deliver(plex, state, [102, 103, 104], spec)

        (after,) = _rows(state)
        assert after.rating_key == key
        assert after.smart_ids == [102, 103, 104]

    def test_a_changed_order_rewrites_the_sort(self, fake):
        state, plex = fake
        _deliver(plex, state, [101, 102], _spec(sorted_by="plex", pick_order="rating"))

        _deliver(plex, state, [101, 102], _spec(sorted_by="plex", pick_order="shuffle"))

        (row,) = _rows(state)
        assert row.smart_sort == "random"

    def test_switching_to_shortlist_replaces_the_smart_row_with_a_hand_picked_one(self, fake):
        state, plex = fake
        _deliver(plex, state, [101, 102, 103], _spec(sorted_by="plex", pick_order="rating"))
        (smart,) = _rows(state)

        _deliver(plex, state, [101, 102, 103], _spec(pick_order="best"))

        (manual,) = _rows(state)
        assert manual.rating_key != smart.rating_key
        assert manual.smart_ids is None
        assert manual.item_keys == [101, 102, 103]
        assert smart.rating_key not in state.collections
        assert "Shortlist_sarah" in manual.labels

    def test_switching_to_plex_replaces_the_hand_picked_row_with_a_smart_one(self, fake):
        state, plex = fake
        _deliver(plex, state, [101, 102, 103], _spec(pick_order="rating"))
        (manual,) = _rows(state)

        _deliver(plex, state, [101, 102, 103], _spec(sorted_by="plex", pick_order="rating"))

        (smart,) = _rows(state)
        assert smart.rating_key != manual.rating_key
        assert smart.smart_ids == [101, 102, 103]
        assert manual.rating_key not in state.collections
        assert row_marker(make_profile().plex_account_id) in smart.title
