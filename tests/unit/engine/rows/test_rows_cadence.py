"""When a row rebuilds: the refresh cadence, the idle hold and what a reuse night may redeliver (``rows.cadence``)."""

from datetime import UTC, datetime, timedelta
from typing import ClassVar

from shortlist.engine.models import EngineConfig, MediaType, Pick, RowSpec
from shortlist.engine.rows.cadence import held_for_idle, is_refresh_night, reusable_prior
from shortlist.engine.rows.settings import effective_idle_hold_days
from tests.unit.engine.rows.rows_support import make_pick


class TestReusablePrior:
    """Which carried-forward picks may be redelivered on a reuse night — the privacy-adjacent filter
    that keeps a stale/departed/now-watched title from being reused."""

    def test_keeps_valid_priors_in_order(self):
        prior = [make_pick(10, 1), make_pick(11, 2), make_pick(12, 3)]
        sec_idx = {10: 100, 11: 110, 12: 120}
        out = reusable_prior(prior, MediaType.MOVIE, sec_idx, watched=set(), pct=0.0)
        assert [p.tmdb_id for p in out] == [10, 11, 12]

    def test_drops_wrong_media_type(self):
        prior = [make_pick(10, 1, MediaType.SHOW), make_pick(11, 2, MediaType.MOVIE)]
        out = reusable_prior(prior, MediaType.MOVIE, {10: 100, 11: 110}, watched=set(), pct=0.0)
        assert [p.tmdb_id for p in out] == [11]  # the show is filtered out for a movie library

    def test_drops_a_title_that_left_the_library(self):
        prior = [make_pick(10, 1), make_pick(11, 2)]
        out = reusable_prior(prior, MediaType.MOVIE, {10: 100}, watched=set(), pct=0.0)
        assert [p.tmdb_id for p in out] == [10]  # 11 is no longer in the section index

    def test_drops_a_since_watched_title_only_when_pct_is_zero(self):
        prior = [make_pick(10, 1), make_pick(11, 2)]
        sec_idx = {10: 100, 11: 110}
        watched = {(11, MediaType.MOVIE)}
        # 0% row: a now-finished title is no longer eligible, so it's dropped.
        assert [p.tmdb_id for p in reusable_prior(prior, MediaType.MOVIE, sec_idx, watched, 0.0)] == [10]
        # A >0 row keeps it — the delivery-time watched cap trims the surplus instead.
        assert [p.tmdb_id for p in reusable_prior(prior, MediaType.MOVIE, sec_idx, watched, 0.3)] == [10, 11]

    def test_a_rewatch_row_keeps_its_finished_picks_at_the_default_zero_pct(self):
        """A rewatch row's picks are finished titles BY DESIGN, so the 0%-row filter discarded all of
        them — and since `watched_pct` defaults to 0.0, that was the normal case.

        The row then never took a carry-forward branch at all: its freshness setting was inoperative,
        the anti-immediate-repeat guard never ran, and it re-wrote to Plex on nights nothing changed.
        """
        prior = [make_pick(10, 1), make_pick(11, 2)]
        sec_idx = {10: 100, 11: 110}
        watched = {(10, MediaType.MOVIE), (11, MediaType.MOVIE)}  # every pick already finished

        assert reusable_prior(prior, MediaType.MOVIE, sec_idx, watched, 0.0) == [], "the old behaviour"
        kept = reusable_prior(prior, MediaType.MOVIE, sec_idx, watched, 0.0, keep_watched=True)
        assert [p.tmdb_id for p in kept] == [10, 11]

    def test_a_rewatch_row_still_drops_a_title_that_left_the_library(self):
        """`keep_watched` exempts ONE rule. A title Plex no longer has cannot be redelivered whatever
        the row is for."""
        prior = [make_pick(10, 1), make_pick(11, 2)]
        kept = reusable_prior(
            prior, MediaType.MOVIE, {10: 100}, {(10, MediaType.MOVIE), (11, MediaType.MOVIE)}, 0.0, keep_watched=True
        )
        assert [p.tmdb_id for p in kept] == [10]


class TestRefreshCadence:
    """The cadence is the stored number now: 0 = never rebuild, 1 = nightly, N = every N days.

    It used to be a 0..1 "freshness" fraction a curve stretched onto 1..14 days, which is why these
    tests once had to assert the curve itself (0.5 -> 8) before they could assert the behaviour.
    """

    def test_zero_never_refreshes(self):
        # A frozen row: once built it is never a refresh night, on any day.
        assert not any(is_refresh_night("row", "sarah", day, 0) for day in range(1, 60))

    def test_one_refreshes_every_night(self):
        assert all(is_refresh_night("row", "sarah", day, 1) for day in range(1, 30))

    def test_run_day_zero_always_refreshes(self):
        # Direct engine calls / tests pass no day (0) — behave like the pre-cadence engine.
        assert is_refresh_night("row", "sarah", 0, 8)

    def test_cadence_fires_once_per_period_and_is_stable(self):
        period = 8
        # Real run days start at 1 (day 0 is the tests/direct "always refresh" sentinel).
        hits = [d for d in range(1, period * 3 + 1) if is_refresh_night("row", "sarah", d, period)]
        # Exactly one refresh night per period window, and the schedule is reproducible (stable crc).
        assert hits == [6, 14, 22], "the phase is crc32 of the row and owner, so a restart cannot move it"

    def test_a_cadence_slower_than_a_fortnight_is_now_expressible(self):
        """The old fraction bottomed out at ~14 days, so a monthly row could not be asked for."""
        hits = [d for d in range(1, 91) if is_refresh_night("row", "sarah", d, 30)]
        assert len(hits) == 3, "a 30-day cadence should fire three times in 90 days"

    def test_phase_differs_across_rows_so_the_server_does_not_all_refresh_at_once(self):
        period = 8
        # Different (row, owner) keys land on different phase days within the period (crc-spread), so
        # the whole roster never re-curates on the same night. Search from day 1 (0 always refreshes).
        phases = {
            next(d for d in range(1, period + 1) if is_refresh_night(f"row{n}", f"user{n}", d, period))
            for n in range(8)
        }
        assert len(phases) > 1


class TestIdleHold:
    """The idle hold: a row whose owner has watched nothing since it was last built waits, rather
    than spending its refresh night re-picking (and re-writing to Plex) against an unchanged taste.

    A HOLD, not a freeze — `hold_days` is the ceiling, past which the row rebuilds whatever the
    person has been doing. A row nobody watches is the one that most needs to look different when
    they next open Plex, so "inactive" must never mean "frozen for ever" (issue #109).
    """

    BUILT: ClassVar[datetime] = datetime(2026, 9, 1, 3, 30, tzinfo=UTC)

    def _prior(self, built_at: datetime | None = BUILT) -> list[Pick]:
        return [
            Pick(
                tmdb_id=n, rating_key=0, title=f"t{n}", rank=n, reason="", media_type=MediaType.MOVIE, built_at=built_at
            )
            for n in (1, 2, 3)
        ]

    def test_holds_when_nothing_was_watched_since_the_row_was_built(self):
        assert held_for_idle(
            self._prior(),
            last_watch=self.BUILT - timedelta(days=3),
            run_at=self.BUILT + timedelta(days=8),
            hold_days=28,
        )

    def test_does_not_hold_when_they_watched_something_since(self):
        assert not held_for_idle(
            self._prior(),
            last_watch=self.BUILT + timedelta(hours=2),
            run_at=self.BUILT + timedelta(days=8),
            hold_days=28,
        )

    def test_holds_for_someone_with_no_watch_history_at_all(self):
        assert held_for_idle(self._prior(), last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=28)

    def test_the_ceiling_day_itself_rebuilds(self):
        """`>=` on CALENDAR days, so "hold for up to 28 days" means the row is never older than 28.

        Counted the way `is_refresh_night` counts, so the day the ceiling lands on is a rebuild
        whatever time of day either run started.
        """
        assert held_for_idle(self._prior(), last_watch=None, run_at=self.BUILT + timedelta(days=27), hold_days=28)
        assert not held_for_idle(self._prior(), last_watch=None, run_at=self.BUILT + timedelta(days=28), hold_days=28)

    def test_zero_is_off(self):
        """The default. An install that never touches the setting behaves exactly as it does today."""
        assert not held_for_idle(self._prior(), last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=0)

    def test_a_row_with_no_prior_picks_is_never_held(self):
        """First build: there is nothing to hold, and holding would deliver an empty row."""
        assert not held_for_idle([], last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=28)

    def test_an_unstamped_prior_is_never_held(self):
        """Picks written before `built_at` existed read as "unknown", which must fall back to the
        normal cadence — the same convention `recipe` uses. Holding on unknown would freeze every
        row on every server for the ceiling's length at upgrade."""
        assert not held_for_idle(
            self._prior(built_at=None), last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=28
        )

    def test_a_run_with_no_timestamp_is_never_held(self):
        """Direct engine calls and tests pass no run time, exactly as they pass no `run_day` — and
        `is_refresh_night` treats that as "always refresh". This has to agree with it."""
        assert not held_for_idle(self._prior(), last_watch=None, run_at=None, hold_days=28)

    def test_the_newest_stamp_in_the_row_decides(self):
        """A row whose picks disagree (a half-written run, or picks padded on a carry-forward night)
        is as old as its NEWEST stamp — taking the oldest would rebuild a row that was just built."""
        mixed = self._prior(built_at=self.BUILT - timedelta(days=40)) + self._prior(built_at=self.BUILT)
        assert held_for_idle(mixed, last_watch=None, run_at=self.BUILT + timedelta(days=8), hold_days=28)

    def test_the_ceiling_counts_CALENDAR_days_like_the_cadence_does(self):
        """`is_refresh_night` counts `date.toordinal()`; measuring an exact 24-hour multiple here
        would make the two halves of one decision disagree about what a day is. A run that starts
        two minutes earlier in UTC than the one that stamped the row would not expire the ceiling
        that night — and a local-time cron springing forward does exactly that to every row on the
        server at once, once a year."""
        assert not held_for_idle(
            self._prior(),
            last_watch=None,
            run_at=self.BUILT + timedelta(days=28) - timedelta(minutes=2),
            hold_days=28,
        )

    def test_a_ceiling_at_or_below_the_cadence_can_never_fire(self):
        """The interaction that makes a hold silently do nothing, pinned so nobody has to rediscover
        it from a 400-night simulation.

        A row is rebuilt on its due night, so at its NEXT due night its age is exactly its cadence.
        The ceiling releases at `>=`, so a hold only ever bites when it is strictly greater than the
        cadence. `hold == cadence` is the trap — both controls offer 14/30 as presets, so a monthly
        row with a monthly hold is a plausible thing to configure and a complete no-op.
        """
        for cadence in (8, 14, 30):
            aged = self._prior()  # built `cadence` days before tonight, i.e. due again tonight
            assert not held_for_idle(
                aged, last_watch=None, run_at=self.BUILT + timedelta(days=cadence), hold_days=cadence
            ), f"a {cadence}-day hold on a {cadence}-day row cannot hold"
            assert held_for_idle(
                aged, last_watch=None, run_at=self.BUILT + timedelta(days=cadence), hold_days=cadence + 1
            ), f"one day more than the cadence is the smallest hold that does anything at {cadence}"

    def test_a_naive_stamp_from_sqlite_is_read_as_utc(self):
        """SQLite hands a `DateTime(timezone=True)` column back NAIVE, so this is what a real server
        passes in — and naive-vs-aware arithmetic raises `TypeError`, which would fail the whole
        user's run, not just the hold. The DB stores UTC, so that is what a naive stamp means.
        """
        naive = self.BUILT.replace(tzinfo=None)
        assert held_for_idle(
            self._prior(built_at=naive),
            last_watch=self.BUILT - timedelta(days=3),
            run_at=self.BUILT + timedelta(days=8),
            hold_days=28,
        )

    def test_a_naive_last_watch_is_read_as_utc_too(self):
        assert not held_for_idle(
            self._prior(),
            last_watch=(self.BUILT + timedelta(hours=2)).replace(tzinfo=None),
            run_at=self.BUILT + timedelta(days=8),
            hold_days=28,
        )


class TestEffectiveIdleHoldDays:
    """Where a row's idle ceiling comes from: its own value, else the server's."""

    def _cfg(self, days: int):
        return EngineConfig(idle_hold_days=days)

    def test_inherits_the_global_when_the_row_has_none(self):
        assert effective_idle_hold_days(RowSpec(slug="r", name_template="R", size=10), self._cfg(28)) == 28

    def test_the_rows_own_value_wins(self):
        spec = RowSpec(slug="r", name_template="R", size=10, idle_hold_days=7)
        assert effective_idle_hold_days(spec, self._cfg(28)) == 7

    def test_an_explicit_zero_opts_one_row_out_of_a_server_wide_hold(self):
        """`is not None`, not truthiness — a stored 0 is "always rebuild THIS row on cadence", which
        is the only way to keep one row lively on a server that holds everything else."""
        spec = RowSpec(slug="r", name_template="R", size=10, idle_hold_days=0)
        assert effective_idle_hold_days(spec, self._cfg(28)) == 0

    def test_a_cycling_row_is_never_held(self):
        """A `seed_window > 1` row advances one seed a night BY DESIGN — that rotation is the row,
        and it is driven by the cadence, not by new watches. Holding it freezes the feature, so the
        ceiling is forced off however the owner set it (the same shape as `effective_refresh_days`
        forcing such a row to nightly)."""
        spec = RowSpec(slug="r", name_template="R", size=10, seed_window=3, idle_hold_days=28)
        assert effective_idle_hold_days(spec, self._cfg(28)) == 0

    def test_a_top_seed_row_may_still_be_held(self):
        """Unlike a cycling row. `{top_seed}` is forced to a nightly CADENCE so it keeps answering to
        the watch it names — but the seed can only move when they watch something, so a person who
        watched nothing cannot have stranded the title. Holding it is the whole point on a default
        install, where this is the row the wizard creates."""
        spec = RowSpec(slug="r", name_template="Because you watched {top_seed}", size=10)
        assert effective_idle_hold_days(spec, self._cfg(28)) == 28
