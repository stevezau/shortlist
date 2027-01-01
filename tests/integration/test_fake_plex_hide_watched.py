"""A smart row that hides watched titles, against the fake PMS.

With the filter on, `collection.items()` read as the owner leaves out what the OWNER watched, so delivery has
to take the row's members from the id list in its rule.
"""

from __future__ import annotations

import pytest

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import CollectionDiff, EngineConfig, MediaType, Pick, RowSpec, plex_sort
from tests.conftest import make_profile
from tests.fakes.fake_plex import make_fake_plex, seed_state
from tests.log_support import captured_messages
from tests.unit.engine.plex.delivery_support import deliver_rows
from tests.uvicorn_thread import UvicornThread

TEN = list(range(101, 111))


@pytest.fixture
def fake():
    state = seed_state()
    state.history.clear()
    server = UvicornThread(make_fake_plex(state)).start()
    yield state, PlexClient(server.url, state.owner_token)
    server.stop()


def _spec(**kw) -> RowSpec:
    kw.setdefault("sorted_by", "plex")
    kw.setdefault("pick_order", "rating")
    kw.setdefault("hide_watched", True)
    kw.setdefault("media", "movie")
    return RowSpec(slug="gems", name_template="Gems", size=10, **kw)


def _picks(state, keys: list[int], media: MediaType = MediaType.MOVIE) -> list[Pick]:
    return [
        Pick(
            tmdb_id=state.item(k).tmdb_id if state.item(k) else k,
            rating_key=k,
            title=state.item(k).title if state.item(k) else f"Gone {k}",
            rank=n,
            reason="r",
            media_type=media,
        )
        for n, k in enumerate(keys, start=1)
    ]


def _deliver(plex, state, keys, spec, *, dry_run=False, media=MediaType.MOVIE) -> CollectionDiff:
    diff = CollectionDiff()
    breakdown: list[dict] = []
    deliver_rows(
        plex,
        make_profile(),
        _picks(state, keys, media),
        EngineConfig(dry_run=dry_run),
        spec,
        diff=diff,
        breakdown=breakdown,
        order_work=[],
        plex_sort=plex_sort(spec),
        dry_run=dry_run,
    )
    diff.breakdown = breakdown
    return diff


def _row(state):
    (row,) = [c for c in state.collections.values() if "Shortlist_sarah" in c.labels]
    return row


def _owner_watches(state, keys) -> None:
    for key in keys:
        assert state.scrobble(state.owner_pms_account_id, key)


class TestTheOwnerHasWatchedSomeOfTheRow:
    def test_a_second_run_writes_nothing_and_reports_no_change(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec())
        _owner_watches(state, TEN[:3])

        diff = _deliver(plex, state, TEN, _spec())

        assert _row(state).smart_rule_writes == 0
        assert (diff.added, diff.removed, len(diff.kept)) == ([], [], 10)

    def test_all_of_it_watched_keeps_the_row_and_still_adds_a_new_pick(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec())
        key = _row(state).rating_key
        _owner_watches(state, TEN)
        section = plex.sections(("movie",))[0]
        assert plex.find_owned_collections(section, "shortlist_sarah")[0].items() == []

        unchanged = _deliver(plex, state, TEN, _spec())
        changed = _deliver(plex, state, [*TEN[:9], 111], _spec())

        row = _row(state)
        assert row.rating_key == key, "not rebuilt"
        assert (unchanged.added, unchanged.removed) == ([], [])
        assert row.smart_ids == [*TEN[:9], 111]
        assert changed.added == [state.item(111).title]
        assert changed.removed == [state.item(110).title]
        assert not changed.created


class TestTheRule:
    def test_switching_it_on_or_off_is_one_rule_write_on_the_same_row_said_in_words(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec(hide_watched=False))
        row = _row(state)
        key, plain = row.rating_key, row.content

        on = _deliver(plex, state, TEN, _spec())
        filtered = row.content
        off = _deliver(plex, state, TEN, _spec(hide_watched=False))

        assert (row.rating_key, row.smart_rule_writes) == (key, 2)
        assert filtered == f"{plain}&unwatched=1"
        assert row.content == plain
        assert (on.added, on.removed, on.filter_change) == ([], [], "hide watched titles")
        assert on.breakdown[0]["filter_change"] == "hide watched titles"
        assert off.filter_change == "show watched titles"

    def test_switching_it_off_after_the_owner_watched_everything_adds_nothing_back(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec())
        _owner_watches(state, TEN)

        diff = _deliver(plex, state, TEN, _spec(hide_watched=False))

        assert (diff.added, diff.removed, len(diff.kept)) == ([], [], 10)

    def test_a_dry_run_says_it_and_writes_nothing(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec(hide_watched=False))

        diff = _deliver(plex, state, TEN, _spec(), dry_run=True)

        assert diff.filter_change == "hide watched titles"
        assert _row(state).smart_rule_writes == 0

    def test_a_show_row_filters_on_finished_episodes(self, fake):
        state, plex = fake

        _deliver(plex, state, [301, 302], _spec(media="show"), media=MediaType.SHOW)

        assert _row(state).content.endswith("&show.unwatchedLeaves=1")

    @pytest.mark.parametrize("kw", [{"rewatch": True}, {"sorted_by": "shortlist"}, {"pick_order": "best"}])
    def test_a_rewatch_row_and_a_hand_ordered_row_never_filter(self, fake, kw):
        state, plex = fake

        _deliver(plex, state, TEN, _spec(**kw))

        assert "unwatched" not in _row(state).content

    def test_a_setting_that_is_off_leaves_the_rule_as_it_was(self, fake):
        state, plex = fake

        _deliver(plex, state, TEN, _spec(hide_watched=False))

        assert _row(state).content.endswith(
            f"/library/sections/1/all?type=1&id={','.join(map(str, TEN))}&sort=audienceRating:desc"
        )


class TestAnIdPlexNoLongerHas:
    def test_it_counts_as_removed_once(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec())
        del state.sections[1].items[110]

        first = _deliver(plex, state, TEN, _spec())
        second = _deliver(plex, state, TEN, _spec())

        assert first.removed == ["Gone 110"]
        assert _row(state).smart_ids == TEN[:9]
        assert (second.added, second.removed, _row(state).smart_rule_writes) == ([], [], 1)


class TestWhoseWatchHistory:
    """Plex judges the rule by the server owner's history, for everyone, until the row says otherwise."""

    VIEWER = 201

    def test_each_viewer_loses_what_they_watched_and_keeps_what_the_owner_watched(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec())
        _owner_watches(state, TEN[:3])
        assert state.scrobble(self.VIEWER, TEN[9])

        row = _row(state)

        assert set(state.members_for(row, f"server-{self.VIEWER}")) == set(TEN[:9])
        assert set(state.members_for(row, state.owner_token)) == set(TEN[3:])

    def test_a_row_made_before_this_was_set_gets_it_on_the_next_run_without_touching_its_titles(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec())
        row = _row(state)
        row.filter_by_user = row.filter_by_user_writes = 0
        plex.invalidate_collections_cache()  # the next run reads Plex afresh

        first = _deliver(plex, state, TEN, _spec())
        second = _deliver(plex, state, TEN, _spec())

        assert (row.filter_by_user, row.filter_by_user_writes, row.smart_rule_writes) == (1, 1, 0)
        assert first.filter_change == first.breakdown[0]["filter_change"] == "hide titles each person has watched"
        assert second.filter_change == ""

    def test_a_dry_run_says_it_and_writes_nothing(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec())
        row = _row(state)
        row.filter_by_user = row.filter_by_user_writes = 0
        plex.invalidate_collections_cache()

        with captured_messages("INFO") as lines:
            diff = _deliver(plex, state, TEN, _spec(), dry_run=True)

        assert diff.filter_change == "hide titles each person has watched"
        assert any("[dry-run] sarah: would set the row in 'Movies' to hide" in line for line in lines)
        assert row.filter_by_user_writes == 0

    def test_a_row_that_hides_nothing_is_left_alone(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec(hide_watched=False))

        again = _deliver(plex, state, TEN, _spec(hide_watched=False))

        assert _row(state).filter_by_user_writes == 0
        assert again.filter_change == ""

    def test_a_new_row_is_reported_as_made_and_not_as_changed(self, fake):
        state, plex = fake

        diff = _deliver(plex, state, TEN, _spec())

        assert (diff.created, diff.filter_change) == (True, "")
        assert _row(state).filter_by_user == 1

    def test_a_hand_picked_row_that_could_not_be_switched_is_not_warned_about(self, fake):
        state, plex = fake
        _deliver(plex, state, TEN, _spec(sorted_by="shortlist", hide_watched=False))

        with captured_messages() as warnings:
            _deliver(plex, state, [901, 902], _spec())  # Plex holds neither, so there is nothing to rebuild it from

        assert _row(state).smart_ids is None
        assert any("Keeping the old row as it is" in w for w in warnings)
        assert not any("still hides" in w for w in warnings)

    def test_plex_refusing_it_does_not_cost_the_row(self, fake):
        state, plex = fake
        state.refuses_filter_by_user = True

        with captured_messages() as warnings:
            diff = _deliver(plex, state, TEN, _spec())

        assert len(diff.added) == 10
        assert "Shortlist_sarah" in _row(state).labels
        assert _row(state).filter_by_user == 0
        assert len([w for w in warnings if "still hides the server owner's watched titles" in w]) == 1
