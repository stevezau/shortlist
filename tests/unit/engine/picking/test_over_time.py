"""Over-time controls on an AI row (#138): refresh share, no-repeat cooldown, keep-out rows."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shortlist.engine.models import Candidate, MediaType, OverTime, TitleKey
from shortlist.engine.picking.over_time import apply_exclusions, excluded_titles

TODAY = date(2026, 10, 4)


class FakeHistory:
    def __init__(self, first_shown: set[TitleKey] | None = None, latest: dict[str, set[TitleKey]] | None = None):
        self.first_shown = first_shown or set()
        self.latest_by_row = latest or {}
        self.first_shown_calls: list[tuple[str, str, date]] = []
        self.latest_calls: list[tuple[str, str]] = []

    def first_shown_since(self, user_slug: str, row_slug: str, since: date) -> set[TitleKey]:
        self.first_shown_calls.append((user_slug, row_slug, since))
        return self.first_shown

    def latest(self, user_slug: str, row_slug: str) -> set[TitleKey]:
        self.latest_calls.append((user_slug, row_slug))
        return self.latest_by_row.get(row_slug, set())


def _candidate(tmdb_id: int, media: MediaType = MediaType.MOVIE) -> Candidate:
    return Candidate(tmdb_id=tmdb_id, title=f"T{tmdb_id}", media_type=media)


def _excluded(over_time: OverTime, **overrides) -> set[TitleKey]:
    args = {
        "user_slug": "sarah",
        "row_slug": "twists",
        "today": TODAY,
        "history": None,
        "built_this_run": {},
    }
    return excluded_titles(over_time, **{**args, **overrides})


class TestOverTime:
    def test_unset_is_inactive_with_the_pre_existing_keep_fraction(self):
        assert OverTime().active is False
        assert OverTime().fingerprint() == ""
        assert OverTime().keep_fraction() == 2 / 3

    def test_refresh_share_sets_the_keep_fraction(self):
        assert OverTime(refresh_share=0.5).keep_fraction() == 0.5
        assert OverTime(refresh_share=1.0).keep_fraction() == 0.0

    def test_fingerprint_is_ordered_and_sorts_avoid(self):
        assert OverTime(0.5, 30, ("b", "a")).fingerprint() == "share=0.5;cooldown=30;avoid=a,b"

    def test_refresh_share_outside_zero_to_one_is_clamped(self):
        assert OverTime(refresh_share=1.5).keep_fraction() == 0.0
        assert OverTime(refresh_share=-0.2).keep_fraction() == 1.0

    def test_each_control_alone_is_active(self):
        assert OverTime(refresh_share=0.0).active
        assert OverTime(repeat_cooldown_days=0).active
        assert OverTime(avoid_rows=("x",)).active


class TestExcludedTitles:
    def test_cooldown_reads_history_since_today_minus_days(self):
        history = FakeHistory(first_shown={(1, MediaType.MOVIE)})
        result = _excluded(OverTime(repeat_cooldown_days=30), history=history)

        assert result == {(1, MediaType.MOVIE)}
        assert history.first_shown_calls == [("sarah", "twists", TODAY - timedelta(days=30))]

    def test_avoid_rows_prefers_this_runs_picks_over_history(self):
        history = FakeHistory(latest={"other": {(9, MediaType.MOVIE)}})
        built = {("sarah", "other"): {(2, MediaType.MOVIE)}}
        result = _excluded(OverTime(avoid_rows=("other",)), history=history, built_this_run=built)

        assert result == {(2, MediaType.MOVIE)}
        assert history.latest_calls == []

    def test_avoid_rows_falls_back_to_the_latest_real_run(self):
        history = FakeHistory(latest={"other": {(9, MediaType.SHOW)}})
        result = _excluded(OverTime(avoid_rows=("other",)), history=history)

        assert result == {(9, MediaType.SHOW)}
        assert history.latest_calls == [("sarah", "other")]

    def test_avoid_rows_naming_this_row_is_ignored(self):
        history = FakeHistory(latest={"twists": {(1, MediaType.MOVIE)}})
        built = {("sarah", "twists"): {(2, MediaType.MOVIE)}}

        assert _excluded(OverTime(avoid_rows=("twists",)), history=history, built_this_run=built) == set()
        assert history.latest_calls == []

    def test_another_persons_picks_are_not_read(self):
        built = {("mike", "other"): {(2, MediaType.MOVIE)}}

        assert _excluded(OverTime(avoid_rows=("other",)), built_this_run=built) == set()

    def test_no_history_leaves_only_this_runs_titles(self):
        built = {("sarah", "other"): {(2, MediaType.MOVIE)}}
        result = _excluded(OverTime(repeat_cooldown_days=30, avoid_rows=("other",)), built_this_run=built)

        assert result == {(2, MediaType.MOVIE)}

    def test_titles_in_the_cooldown_window_are_dropped_and_the_rest_stay(self):
        history = FakeHistory(first_shown={(1, MediaType.MOVIE), (2, MediaType.MOVIE)})
        excluded = _excluded(OverTime(repeat_cooldown_days=7), history=history)
        result = apply_exclusions([_candidate(1), _candidate(2), _candidate(3)], excluded)

        assert [c.tmdb_id for c in result.kept] == [3]
        assert result.dropped == 2

    def test_no_cooldown_means_the_history_is_not_asked(self):
        history = FakeHistory(first_shown={(1, MediaType.MOVIE)})

        assert _excluded(OverTime(), history=history) == set()
        assert history.first_shown_calls == []


class TestApplyExclusions:
    def test_drops_matching_keys_and_counts_them(self):
        candidates = [_candidate(1), _candidate(2), _candidate(3)]
        result = apply_exclusions(candidates, {(2, MediaType.MOVIE)})

        assert [c.tmdb_id for c in result.kept] == [1, 3]
        assert result.dropped == 1
        assert result.skipped is False

    def test_the_same_id_in_another_media_type_is_not_dropped(self):
        candidates = [_candidate(1, MediaType.SHOW)]

        assert apply_exclusions(candidates, {(1, MediaType.MOVIE)}).kept == candidates

    def test_exclusions_skipped_when_they_would_empty_the_row(self):
        candidates = [_candidate(1), _candidate(2)]
        result = apply_exclusions(candidates, {(1, MediaType.MOVIE), (2, MediaType.MOVIE)})

        assert result.skipped is True
        assert result.kept is candidates
        assert result.dropped == 0

    def test_nothing_excluded_returns_the_same_list(self):
        candidates = [_candidate(1)]
        result = apply_exclusions(candidates, set())

        assert result.kept is candidates
        assert result.skipped is False

    def test_an_empty_candidate_list_is_not_reported_as_skipped(self):
        assert apply_exclusions([], {(1, MediaType.MOVIE)}).skipped is False

    @given(
        ids=st.lists(st.integers(0, 20), unique=True),
        excluded_ids=st.sets(st.integers(0, 20)),
    )
    def test_exactly_the_excluded_titles_are_dropped_unless_that_would_empty_the_list(self, ids, excluded_ids):
        result = apply_exclusions([_candidate(i) for i in ids], {(i, MediaType.MOVIE) for i in excluded_ids})

        wanted = [i for i in ids if i not in excluded_ids]
        everything_excluded = bool(ids) and not wanted
        assert result.skipped is everything_excluded
        assert [c.tmdb_id for c in result.kept] == (ids if everything_excluded else wanted)
        assert result.dropped == (0 if everything_excluded else len(ids) - len(wanted))


def test_as_many_excluded_titles_come_back_as_a_row_needs():
    candidates = [_candidate(t) for t in (1, 2, 3, 4)]
    excluded = {_candidate(t).key for t in (1, 2, 4)}

    short = apply_exclusions(candidates, excluded, at_least=3)
    enough = apply_exclusions(candidates, excluded, at_least=1)

    assert ([c.tmdb_id for c in short.kept], short.skipped) == ([3, 1, 2], True)
    assert ([c.tmdb_id for c in enough.kept], enough.skipped) == ([3], False)


@pytest.mark.parametrize(
    ("room", "kept", "skipped"),
    [
        pytest.param(0, [1, 2, 3, 6], True, id="none-allowed-so-only-unwatched-ones-return"),
        pytest.param(1, [1, 2, 3, 6], True, id="the-one-place-is-taken-by-a-title-already-in"),
        pytest.param(2, [1, 2, 3, 5], True, id="a-place-is-left-so-the-best-one-returns"),
        pytest.param(4, [1, 2, 3, 5], True, id="room-to-spare-brings-back-only-what-is-needed"),
    ],
)
def test_finished_titles_count_and_come_back_only_up_to_their_room(room, kept, skipped):
    # 1 and 2 are unwatched, 3 is finished; 5 (finished) and 6 (unwatched) were shown recently.
    candidates = [_candidate(t) for t in (1, 2, 3, 5, 6)]
    excluded = {_candidate(t).key for t in (5, 6)}
    finished = {_candidate(t).key for t in (3, 5)}

    result = apply_exclusions(candidates, excluded, at_least=4, finished=finished, finished_room=room)

    assert ([c.tmdb_id for c in result.kept], result.skipped) == (kept, skipped)


def test_finished_titles_that_may_all_be_shown_bring_nothing_back():
    candidates = [_candidate(t) for t in (1, 2, 3, 4)]
    finished = {_candidate(t).key for t in (1, 2, 3)}

    result = apply_exclusions(candidates, {_candidate(4).key}, at_least=3, finished=finished, finished_room=3)

    assert ([c.tmdb_id for c in result.kept], result.skipped) == ([1, 2, 3], False)


class TestFillOnly:
    """A row without a theme is filled back to its size by excluded titles, and no further."""

    def _apply(self, excluded: set[int], *, at_least: int = 3, carried: tuple[int, ...] = ()):
        return apply_exclusions(
            [_candidate(i) for i in (1, 2, 3, 4)],
            {(i, MediaType.MOVIE) for i in excluded},
            at_least=at_least,
            carried=[(i, MediaType.MOVIE) for i in carried],
            fill_only=True,
        )

    def test_some_come_back_without_counting_as_ignored(self):
        result = self._apply({1, 2, 3})

        assert [c.tmdb_id for c in result.kept] == [4, 1, 2]
        assert (result.skipped, result.ignored) == (True, False)

    def test_with_nothing_allowed_only_enough_come_back_and_it_counts_as_ignored(self):
        result = self._apply({1, 2, 3, 4})

        assert [c.tmdb_id for c in result.kept] == [1, 2, 3]
        assert result.ignored is True

    def test_nothing_comes_back_when_what_the_row_carries_already_fills_it(self):
        result = self._apply({1, 2, 3, 4}, carried=(7, 8, 9))

        assert result.kept == []
        assert (result.skipped, result.ignored) == (False, False)

    def test_without_it_nothing_allowed_ignores_them_all(self):
        result = apply_exclusions([_candidate(1)], {(1, MediaType.MOVIE)}, at_least=1)

        assert result.ignored is True
