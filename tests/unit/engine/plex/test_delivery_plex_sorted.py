"""Rows Plex sorts: delivery creates, updates and switches smart id-list rows."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
import requests

from shortlist.engine.clients.plex_pms import CollectionRejectedItems
from shortlist.engine.models import EngineConfig, RowSpec, plex_sort
from shortlist.engine.plex import delivery
from shortlist.engine.plex.delivery import row_marker
from tests.conftest import make_profile
from tests.log_support import captured_messages
from tests.unit.engine.plex.delivery_support import deliver_rows as _deliver_rows
from tests.unit.engine.plex.delivery_support import picks, plex_mock

RATING = "audienceRating:desc"


def deliver_rows(plex, profile, picks, config, spec, **kw):
    """Deliver as `rows/personal.py` does: the row's own spec decides the sort Plex is asked for."""
    return _deliver_rows(plex, profile, picks, config, spec, plex_sort=plex_sort(spec), **kw)


def _uri(sort: str) -> str:
    return f"server://M/com.plexapp.plugins.library/library/sections/1/all?type=1&id=1001,1002&sort={sort}"


def _spec(**kw) -> RowSpec:
    kw.setdefault("sorted_by", "plex")
    kw.setdefault("pick_order", "rating")
    return RowSpec(slug="gems", name_template="Gems", size=5, **kw)


def _plex(movies: MagicMock, shows: MagicMock) -> MagicMock:
    plex = plex_mock(movies, shows)
    # fetch_items hands back what Plex holds for the keys asked for, nothing missing.
    plex.fetch_items.side_effect = lambda keys: ([MagicMock(ratingKey=k) for k in keys], [])
    plex.create_smart_collection.return_value = MagicMock(ratingKey=7001, labels=[])
    plex.create_smart_collection.return_value.labels = []
    return plex


def _existing(profile, *, smart: bool, keys=(1001, 1002), sort: str = RATING, title: str = "Gems") -> MagicMock:
    row = MagicMock(ratingKey=555)
    row.title = title + row_marker(profile.plex_account_id)
    row.smart = smart
    row.content = _uri(sort) if smart else None
    row.items.return_value = [MagicMock(ratingKey=k, title=f"Movie {k - 1000}") for k in keys]
    return row


def _with_existing(plex: MagicMock, row: MagicMock, library) -> None:
    plex.find_owned_collections.side_effect = lambda section, label: [row] if section is library else []


def _row_write(plex, section, profile, *, plex_sort: str | None = None):
    return delivery._RowWrite(
        plex=plex,
        section=section,
        profile=profile,
        picks=picks(),
        title="Gems" + row_marker(profile.plex_account_id),
        label="shortlist_sarah",
        display="Gems",
        poster=None,
        artist=None,
        order_work=[],
        on_write=None,
        plex_sort=plex_sort,
        dry_run=False,
    )


def _log_lines(run, level: str = "INFO") -> list[str]:

    with captured_messages(level) as lines:
        run()
    return lines


class TestCreate:
    def test_a_new_plex_row_is_created_smart_from_the_fetched_keys(self, engine_config: EngineConfig, movies, shows):
        plex = _plex(movies, shows)
        order_work: list = []

        diff, stored = deliver_rows(plex, make_profile(), picks(), engine_config, _spec(), order_work=order_work)

        call = plex.create_smart_collection.call_args
        assert call.args[0] is movies
        assert call.args[1] == "Gems" + row_marker(make_profile().plex_account_id)
        assert list(call.args[2]) == [1001, 1002]
        assert call.args[3] == RATING
        plex.create_collection.assert_not_called()
        assert diff.created is True
        assert stored == "Shortlist_sarah"

    def test_a_new_plex_row_is_labelled_and_browse_hidden_like_any_row(self, engine_config, movies, shows):
        plex = _plex(movies, shows)
        row = plex.create_smart_collection.return_value

        deliver_rows(plex, make_profile(), picks(), engine_config, _spec())

        assert [(c.args[1], c.kwargs.get("extra")) for c in plex.stored_label.call_args_list] == [
            ("shortlist_sarah", "shortlist")
        ]
        assert plex.stored_label.call_args.args[0] is row
        plex.hide_from_browse.assert_called_once_with(row)

    def test_a_new_plex_row_is_never_queued_for_the_ordering_pass(self, engine_config, movies, shows):
        plex = _plex(movies, shows)
        order_work: list = []

        deliver_rows(plex, make_profile(), picks(), engine_config, _spec(), order_work=order_work)

        assert order_work == []

    def test_a_plex_row_whose_label_does_not_stick_is_deleted(self, engine_config, movies, shows):
        plex = _plex(movies, shows)
        row = plex.create_smart_collection.return_value
        plex.stored_label.side_effect = RuntimeError("label write failed")

        with pytest.raises(RuntimeError):
            deliver_rows(plex, make_profile(), picks(), engine_config, _spec())

        row.delete.assert_called_once()

    @pytest.mark.parametrize("order", ["best", "new_first", "rotate"])
    def test_an_order_plex_cannot_apply_is_created_by_hand_and_ordered_by_us(self, engine_config, movies, shows, order):
        plex = _plex(movies, shows)
        order_work: list = []

        deliver_rows(plex, make_profile(), picks(), engine_config, _spec(pick_order=order), order_work=order_work)

        plex.create_smart_collection.assert_not_called()
        plex.create_collection.assert_called_once()
        assert len(order_work) == 1


class TestUpdateInPlace:
    def test_a_membership_change_replaces_the_rule_and_keeps_the_row(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        row = _existing(profile, smart=True, keys=(1001, 1003))
        _with_existing(plex, row, movies)
        order_work: list = []

        breakdown: list[dict] = []
        diff, _ = deliver_rows(
            plex, profile, picks(), engine_config, _spec(), order_work=order_work, breakdown=breakdown
        )

        assert plex.set_smart_items.call_args.args == (row, [1001, 1002], RATING)
        assert plex.set_smart_items.call_args.kwargs == {"attempts": 1}, "the row retry owns this write"
        plex.set_items.assert_not_called()
        plex.create_smart_collection.assert_not_called()
        plex.delete_owned_collection.assert_not_called()
        assert order_work == []
        assert diff.created is False
        assert diff.added == ["Movie 2"]
        assert diff.removed == ["Movie 3"]
        assert breakdown[0]["rating_key"] == 555

    def test_a_changed_sort_alone_rewrites_the_rule(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        row = _existing(profile, smart=True, sort="random")
        _with_existing(plex, row, movies)

        deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[])

        assert plex.set_smart_items.call_args.args == (row, [1001, 1002], RATING)

    def test_a_row_that_already_matches_is_not_written(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        row = _existing(profile, smart=True)
        _with_existing(plex, row, movies)
        order_work: list = []

        diff, _ = deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=order_work)

        plex.set_smart_items.assert_not_called()
        plex.set_items.assert_not_called()
        assert order_work == []
        assert diff.kept == ["Movie 1", "Movie 2"]

    def test_a_pick_that_vanished_is_reported_and_left_out_of_the_rule(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        row = _existing(profile, smart=True, keys=(1001,))
        _with_existing(plex, row, movies)
        plex.fetch_items.side_effect = lambda keys: ([], list(keys))

        breakdown: list[dict] = []
        diff, _ = deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[], breakdown=breakdown)

        assert plex.set_smart_items.call_args.args == (row, [1001], RATING)
        assert diff.added == []
        assert [p["rating_key"] for p in breakdown[0]["picks"]] == [1001]

    def test_a_hand_picked_row_stays_on_the_hand_picked_write(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        row = _existing(profile, smart=False, keys=(1001, 1003))
        _with_existing(plex, row, movies)

        deliver_rows(plex, profile, picks(), engine_config, _spec(sorted_by="shortlist"), order_work=[])

        plex.set_smart_items.assert_not_called()
        plex.set_items.assert_called_once()


class TestSwitchingWhoSorts:
    def _calls(self, plex: MagicMock) -> list[str]:
        return [
            c[0]
            for c in plex.mock_calls
            if c[0] in {"create_smart_collection", "create_collection", "delete_owned_collection"}
        ]

    def test_a_row_moved_to_plex_is_created_smart_before_the_old_one_is_deleted(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        old = _existing(profile, smart=False)
        _with_existing(plex, old, movies)

        breakdown: list[dict] = []
        diff, _ = deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[], breakdown=breakdown)

        assert self._calls(plex) == ["create_smart_collection", "delete_owned_collection"]
        assert plex.delete_owned_collection.call_args.args[0] is old
        assert plex.create_smart_collection.call_args.args[3] == RATING
        plex.set_items.assert_not_called()
        assert diff.created is True
        assert breakdown[0]["rating_key"] == 7001

    def test_a_row_moved_to_shortlist_is_created_by_hand_before_the_old_one_is_deleted(
        self, engine_config, movies, shows
    ):
        plex, profile = _plex(movies, shows), make_profile()
        old = _existing(profile, smart=True)
        _with_existing(plex, old, movies)
        order_work: list = []

        diff, _ = deliver_rows(
            plex, profile, picks(), engine_config, _spec(sorted_by="shortlist"), order_work=order_work
        )

        assert self._calls(plex) == ["create_collection", "delete_owned_collection"]
        assert plex.delete_owned_collection.call_args.args[0] is old
        plex.create_smart_collection.assert_not_called()
        assert len(order_work) == 1
        assert diff.created is True

    def test_the_new_row_is_labelled_before_the_old_one_is_deleted(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _with_existing(plex, _existing(profile, smart=False), movies)

        deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[])

        names = [c[0] for c in plex.mock_calls]
        assert names.index("stored_label") < names.index("delete_owned_collection")

    def test_a_failed_create_keeps_the_old_row_and_deletes_nothing(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        old = _existing(profile, smart=False)
        _with_existing(plex, old, movies)
        plex.create_smart_collection.side_effect = RuntimeError("PMS refused")

        breakdown: list[dict] = []
        diff, stored = deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[], breakdown=breakdown)

        plex.delete_owned_collection.assert_not_called()
        assert diff.created is False
        assert breakdown[0]["rating_key"] == 555
        assert stored == "Shortlist_sarah"

    def test_a_dry_run_switch_writes_nothing(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _with_existing(plex, _existing(profile, smart=False), movies)

        diff, _ = deliver_rows(plex, profile, picks(), engine_config, _spec(), dry_run=True, order_work=[])

        plex.create_smart_collection.assert_not_called()
        plex.create_collection.assert_not_called()
        plex.delete_owned_collection.assert_not_called()
        plex.set_smart_items.assert_not_called()
        assert diff.created is True

    def test_a_dry_run_switch_is_logged(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _with_existing(plex, _existing(profile, smart=False), movies)

        lines = _log_lines(
            lambda: deliver_rows(plex, profile, picks(), engine_config, _spec(), dry_run=True, order_work=[])
        )

        assert any("would rebuild" in line and "so Plex sorts it" in line for line in lines), lines

    def test_a_dry_run_switch_to_shortlist_names_shortlist(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _with_existing(plex, _existing(profile, smart=True), movies)

        lines = _log_lines(
            lambda: deliver_rows(
                plex, profile, picks(), engine_config, _spec(sorted_by="shortlist"), dry_run=True, order_work=[]
            )
        )

        assert any("would rebuild" in line and "so Shortlist sorts it" in line for line in lines), lines

    def test_a_rename_rebuild_of_a_plex_row_stays_smart(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        old = _existing(profile, smart=True)

        row = _row_write(plex, movies, profile, plex_sort=RATING)

        rebuilt = delivery._rebuild_under_name(row, old)

        assert rebuilt is not None
        plex.create_smart_collection.assert_called_once()
        plex.create_collection.assert_not_called()


class TestACopyOfEachKindWithTheSameTitle:
    """A switch whose old-row delete failed leaves a hand-picked and a smart row under one title."""

    def _both(self, plex, profile, movies, *, smart_keys=(1001, 1003)):
        hand = _existing(profile, smart=False, keys=(1001, 1003))
        hand.ratingKey = 555
        smart = _existing(profile, smart=True, keys=smart_keys)
        smart.ratingKey = 777
        plex.find_owned_collections.side_effect = lambda section, label: [hand, smart] if section is movies else []
        return hand, smart

    def test_the_copy_the_ledger_names_is_updated_and_the_other_kind_is_deleted(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        hand, smart = self._both(plex, profile, movies)

        deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[], delivered_keys={"1": 777})

        assert plex.set_smart_items.call_args.args == (smart, [1001, 1002], RATING)
        assert [c.args[0] for c in plex.delete_owned_collection.call_args_list] == [hand]
        plex.create_smart_collection.assert_not_called()
        plex.create_collection.assert_not_called()

    def test_without_a_ledger_key_the_copy_of_the_wanted_kind_is_still_the_row(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        hand, smart = self._both(plex, profile, movies)

        breakdown: list[dict] = []
        deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[], breakdown=breakdown)

        assert plex.set_smart_items.call_args.args[0] is smart
        assert [c.args[0] for c in plex.delete_owned_collection.call_args_list] == [hand]
        plex.create_smart_collection.assert_not_called()
        assert breakdown[0]["rating_key"] == 777
        assert breakdown[0]["duplicates_removed"] == ["Gems"]

    def test_a_row_moved_to_shortlist_keeps_the_hand_picked_copy(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        hand, smart = self._both(plex, profile, movies)

        deliver_rows(plex, profile, picks(), engine_config, _spec(sorted_by="shortlist"), order_work=[])

        assert plex.set_items.call_args.args[0] is hand
        assert [c.args[0] for c in plex.delete_owned_collection.call_args_list] == [smart]
        plex.create_collection.assert_not_called()

    def test_a_dry_run_deletes_nothing(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        self._both(plex, profile, movies)

        deliver_rows(plex, profile, picks(), engine_config, _spec(), dry_run=True, order_work=[])

        plex.delete_owned_collection.assert_not_called()

    def test_a_failed_delete_of_the_other_copy_does_not_fail_the_row(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _hand, smart = self._both(plex, profile, movies)
        plex.delete_owned_collection.side_effect = RuntimeError("PMS busy")

        deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[])

        assert plex.set_smart_items.call_args.args[0] is smart


class TestARemovedDuplicateReachesItsLibrarysEntry:
    """The run page reads the per-library entry, whatever then happens to the row itself."""

    def _shared_with_a_leftover(self, plex, movies) -> tuple[RowSpec, MagicMock]:
        spec = _spec(shared=True)
        live = MagicMock(ratingKey=555, smart=False, content=None)
        live.title = "Gems" + row_marker(0)
        live.items.return_value = []
        leftover = MagicMock(ratingKey=777, smart=False, content=None)
        leftover.title = "Gems"
        plex.find_owned_collections.side_effect = lambda section, label: [live, leftover] if section is movies else []
        return spec, leftover

    def test_when_the_row_is_rebuilt_the_same_night(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        spec, leftover = self._shared_with_a_leftover(plex, movies)

        breakdown: list[dict] = []
        deliver_rows(plex, profile, picks(), engine_config, spec, order_work=[], breakdown=breakdown)

        plex.create_smart_collection.assert_called_once()
        assert leftover in [c.args[0] for c in plex.delete_owned_collection.call_args_list]
        assert breakdown[0]["duplicates_removed"] == ["Gems"]

    def test_when_the_rebuild_fails_and_the_old_row_is_kept(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        spec, _ = self._shared_with_a_leftover(plex, movies)
        plex.create_smart_collection.side_effect = RuntimeError("PMS down")

        breakdown: list[dict] = []
        deliver_rows(plex, profile, picks(), engine_config, spec, order_work=[], breakdown=breakdown)

        assert breakdown[0]["duplicates_removed"] == ["Gems"]


class TestAnotherRowsCollectionIsNeverAStray:
    """Two of one person's rows can render one title in one library; each is the other's look-alike."""

    def _both(self, plex, profile, movies):
        hand = _existing(profile, smart=False)
        hand.ratingKey = 555
        smart = _existing(profile, smart=True)
        smart.ratingKey = 777
        plex.find_owned_collections.side_effect = lambda section, label: [hand, smart] if section is movies else []
        return hand, smart

    def test_the_other_kind_is_deleted_when_no_other_row_holds_it(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        hand, _smart = self._both(plex, profile, movies)

        deliver_rows(
            plex, profile, picks(), engine_config, _spec(), order_work=[], other_rows_keys={"1": frozenset({9})}
        )

        assert [c.args[0] for c in plex.delete_owned_collection.call_args_list] == [hand]

    def test_a_collection_another_row_holds_in_this_library_is_kept(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        self._both(plex, profile, movies)

        deliver_rows(
            plex, profile, picks(), engine_config, _spec(), order_work=[], other_rows_keys={"1": frozenset({555})}
        )

        plex.delete_owned_collection.assert_not_called()
        # The smart copy is the row: taking the other row's hand-picked one would rebuild it as smart.
        plex.create_smart_collection.assert_not_called()
        plex.create_collection.assert_not_called()
        plex.set_items.assert_not_called()

    def test_a_key_another_row_holds_in_a_different_library_does_not_protect_a_stray(
        self, engine_config, movies, shows
    ):
        plex, profile = _plex(movies, shows), make_profile()
        hand, _smart = self._both(plex, profile, movies)

        deliver_rows(
            plex, profile, picks(), engine_config, _spec(), order_work=[], other_rows_keys={"2": frozenset({555})}
        )

        assert [c.args[0] for c in plex.delete_owned_collection.call_args_list] == [hand]


class TestThisRowsOwnCollectionBeatsAClaimedTitle:
    """Row A still wears the name row B now renders, because Plex refused or deferred A's rename."""

    def test_the_row_writes_to_its_own_collection_and_leaves_the_other_rows_alone(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        other_rows = _existing(profile, smart=False)
        own = _existing(profile, smart=False, title="Old name", keys=(1003,))
        own.ratingKey = 777
        plex.find_owned_collections.side_effect = lambda section, label: [other_rows, own] if section is movies else []

        deliver_rows(
            plex,
            profile,
            picks(),
            engine_config,
            _spec(sorted_by="shortlist"),
            order_work=[],
            delivered_keys={"1": 777},
            other_rows_keys={"1": frozenset({555})},
        )

        written = [c.args[0] for c in plex.set_items.call_args_list]
        assert written == [own]
        other_rows.editTitle.assert_not_called()


class TestAKeptRowIsRecordedUnderTheNameItHas:
    def test_a_failed_switch_records_the_old_rows_title_not_tonights(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _with_existing(plex, _existing(profile, smart=False, title="Last week's name"), movies)
        plex.create_smart_collection.side_effect = RuntimeError("(500) server error")

        breakdown: list[dict] = []

        deliver_rows(
            plex,
            profile,
            picks(),
            engine_config,
            _spec(),
            order_work=[],
            delivered_keys={"1": 555},
            breakdown=breakdown,
        )

        assert [e["row_title"] for e in breakdown if e["library_key"] == "1"] == ["Last week's name"]


class TestAnEmptyRuleIsNeverWritten:
    def test_a_row_whose_titles_all_left_plex_is_rebuilt_when_plex_refuses_new_ones(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        row = _existing(profile, smart=True, keys=())
        row.childCount = 0
        _with_existing(plex, row, movies)
        plex.set_smart_items.side_effect = CollectionRejectedItems("(400) bad_request")

        breakdown: list[dict] = []
        deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[], breakdown=breakdown)

        plex.delete_owned_collection.assert_called_once_with(row)
        assert plex.create_smart_collection.call_args.args == (movies, row.title, [1001, 1002], RATING)
        assert breakdown[0]["rating_key"] == 7001

    def test_a_row_whose_every_pick_vanished_is_left_as_it_is(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        row = _existing(profile, smart=True, keys=(1003,))
        _with_existing(plex, row, movies)
        plex.fetch_items.side_effect = lambda keys: ([], list(keys))

        lines = _log_lines(
            lambda: deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[]), "WARNING"
        )

        plex.set_smart_items.assert_not_called()
        plex.set_items.assert_not_called()
        plex.create_smart_collection.assert_not_called()
        plex.delete_owned_collection.assert_not_called()
        assert any(
            profile.username in line and "Gems" in line and "Movies" in line and "empty" in line for line in lines
        )


class TestTheAuditSaysWhatChanged:
    def test_a_sort_only_change_is_in_the_diff_the_breakdown_and_the_log(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        row = _existing(profile, smart=True, sort="originallyAvailableAt:desc")
        _with_existing(plex, row, movies)
        breakdown: list[dict] = []

        seen: list = []
        lines = _log_lines(
            lambda: seen.append(
                deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[], breakdown=breakdown)[0]
            )
        )

        change = "release date -> Plex rating"
        assert seen[0].sort_change == change
        assert breakdown[0]["sort_change"] == change
        assert any(change in line for line in lines), lines

    def test_a_dry_run_names_the_sort_change(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _with_existing(plex, _existing(profile, smart=True, sort="random"), movies)

        lines = _log_lines(
            lambda: deliver_rows(plex, profile, picks(), engine_config, _spec(), dry_run=True, order_work=[])
        )

        assert any("shuffle -> Plex rating" in line for line in lines), lines

    def test_an_unchanged_sort_reports_no_change(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _with_existing(plex, _existing(profile, smart=True, keys=(1001, 1003)), movies)

        diff, _ = deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[])

        assert diff.sort_change == ""

    def test_a_switch_reports_what_the_old_row_held_and_names_the_replaced_row(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        old = _existing(profile, smart=False, keys=(1001, 1003))
        _with_existing(plex, old, movies)
        breakdown: list[dict] = []

        lines = _log_lines(
            lambda: deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[], breakdown=breakdown)
        )

        assert breakdown[0]["removed"] == ["Movie 3"]
        assert any("555" in line and "so Plex sorts it" in line for line in lines), lines


class TestAClaimedCollectionIsNeverRebuilt:
    def test_a_claimed_twin_of_the_wanted_kind_is_never_swapped_in(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        hand = _existing(profile, smart=False)
        twin = _existing(profile, smart=True)
        twin.ratingKey = 777
        plex.find_owned_collections.side_effect = lambda section, label: [hand, twin] if section is movies else []

        delivery_args = (plex, profile, picks(), engine_config, _spec())
        deliver_rows(*delivery_args, order_work=[], delivered_keys={"1": 555}, other_rows_keys={"1": frozenset({777})})

        plex.set_smart_items.assert_not_called()
        assert all(c.args[0] is not twin for c in plex.delete_owned_collection.call_args_list)

    def test_a_collection_another_row_holds_is_not_switched_or_deleted(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        other_row = _existing(profile, smart=False)
        _with_existing(plex, other_row, movies)

        diff, _ = deliver_rows(
            plex, profile, picks(), engine_config, _spec(), order_work=[], other_rows_keys={"1": frozenset({555})}
        )

        plex.delete_owned_collection.assert_not_called()
        # Nor duplicated: Plex tags collections by title, so a second one would share this one's items.
        plex.create_smart_collection.assert_not_called()
        assert diff.created is False


class TestAPlexErrorNeverReachesTheLog:
    SECRET = "(500) server error; http://pms/library/collections?X-Plex-Token=abc123"

    def test_a_failed_rebuild_logs_its_type_and_status_only(self, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        plex.create_smart_collection.side_effect = RuntimeError(self.SECRET)
        plex.create_collection.side_effect = RuntimeError(self.SECRET)
        reasons: list[str] = []

        lines = _log_lines(
            lambda: delivery._rebuild_under_name(
                _row_write(plex, movies, profile), _existing(profile, smart=True), on_failure=reasons.append
            ),
            level="DEBUG",
        )

        assert reasons == ["RuntimeError, HTTP 500"]
        assert not any("abc123" in line or "X-Plex-Token" in line for line in lines), lines

    def test_a_failed_switch_does_not_log_the_message(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _with_existing(plex, _existing(profile, smart=False), movies)
        plex.create_smart_collection.side_effect = RuntimeError(self.SECRET)

        lines = _log_lines(
            lambda: deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[]), level="DEBUG"
        )

        assert any("could not rebuild" in line and "HTTP 500" in line for line in lines), lines
        assert not any("abc123" in line for line in lines), lines

    def test_a_failed_duplicate_delete_does_not_log_the_message(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        hand, smart = _existing(profile, smart=False), _existing(profile, smart=True)
        hand.ratingKey, smart.ratingKey = 555, 777
        plex.find_owned_collections.side_effect = lambda section, label: [hand, smart] if section is movies else []
        plex.delete_owned_collection.side_effect = RuntimeError(self.SECRET)

        lines = _log_lines(
            lambda: deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[]), level="DEBUG"
        )

        assert any("could not delete a duplicate" in line and "HTTP 500" in line for line in lines), lines
        assert not any("abc123" in line for line in lines), lines


class TestSortsInPlainWords:
    @pytest.mark.parametrize(
        ("current", "wanted", "words"),
        [
            ("audienceRating:desc", "originallyAvailableAt:desc", "Plex rating -> release date"),
            ("originallyAvailableAt:desc", "random", "release date -> shuffle"),
            (None, "random", "none -> shuffle"),
            ("someFutureSort:asc", "random", "someFutureSort:asc -> shuffle"),
        ],
    )
    def test_a_change_reads_as_words(self, current, wanted, words):
        assert delivery._sort_change_words(current, wanted) == words

    def test_a_changed_sort_is_logged_in_words(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        row = _existing(profile, smart=True, sort="random")
        _with_existing(plex, row, movies)

        lines = _log_lines(
            lambda: deliver_rows(plex, profile, picks(), engine_config, _spec(), order_work=[], dry_run=True)
        )

        assert any("shuffle -> Plex rating" in line for line in lines), lines
        assert not any("audienceRating" in line for line in lines), lines


class TestARowWhoseOldTitlesCannotBeRead:
    """A rebuild reads the old row's titles first. A row recorded as kept with none would be a false record."""

    @staticmethod
    def _unreadable(movies, shows, error: Exception):
        plex, profile = _plex(movies, shows), make_profile()
        old = _existing(profile, smart=False)
        old.items.side_effect = error
        _with_existing(plex, old, movies)
        return plex, profile, old

    def test_a_timeout_goes_to_the_delivery_retry_before_anything_is_written(self, engine_config, movies, shows):
        plex, profile, _old = self._unreadable(movies, shows, requests.exceptions.ReadTimeout("busy"))

        with pytest.raises(requests.exceptions.ReadTimeout):
            deliver_rows(plex, profile, picks(), engine_config, _spec())

        plex.create_smart_collection.assert_not_called()
        plex.delete_owned_collection.assert_not_called()

    def test_another_failure_still_rebuilds_the_row(self, engine_config, movies, shows):
        plex, profile, old = self._unreadable(movies, shows, RuntimeError("(404) not_found"))

        diff, _ = deliver_rows(plex, profile, picks(), engine_config, _spec())

        assert diff.created is True
        assert plex.delete_owned_collection.call_args.args[0] is old

    def test_and_raises_when_the_rebuild_fails_too(self, engine_config, movies, shows):
        plex, profile, _old = self._unreadable(movies, shows, RuntimeError("(404) not_found"))
        plex.create_smart_collection.side_effect = RuntimeError("PMS refused")
        breakdown: list[dict] = []

        with pytest.raises(RuntimeError, match="not_found"):
            deliver_rows(plex, profile, picks(), engine_config, _spec(), breakdown=breakdown)

        assert breakdown == []
        plex.delete_owned_collection.assert_not_called()


class TestAnotherRowStillWearsThisRowsName:
    def test_the_row_is_left_for_a_later_run_and_nothing_is_written(self, engine_config, movies, shows):
        plex, profile = _plex(movies, shows), make_profile()
        _with_existing(plex, _existing(profile, smart=False), movies)
        breakdown: list[dict] = []
        unwritten: dict[str, str] = {}

        lines = _log_lines(
            lambda: deliver_rows(
                plex,
                profile,
                picks(),
                engine_config,
                _spec(sorted_by="shortlist"),
                other_rows_keys={"1": frozenset({555})},
                breakdown=breakdown,
                unwritten=unwritten,
            ),
            level="WARNING",
        )

        plex.create_collection.assert_not_called()
        plex.create_smart_collection.assert_not_called()
        plex.set_items.assert_not_called()
        plex.delete_owned_collection.assert_not_called()
        plex.stored_label.assert_not_called()
        assert breakdown == []
        assert list(unwritten) == ["1"]
        assert "another of their rows still has its name there" in unwritten["1"]
        assert any("another of their rows still has that name (ratingKey 555)" in line for line in lines), lines
