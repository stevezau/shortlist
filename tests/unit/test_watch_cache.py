"""The watched-title cache: read incrementally, but never trust it to be complete on its own.

The watched set drives every recommendation and the dashboard's hit rate, and it was read COMPLETE —
per user, per library, 500 titles a page — on the nightly sync and again inside every run. Caching it
makes the common night cheap. The danger is the opposite of a slow sync: a cache that quietly holds
the WRONG set, which no user-visible symptom would announce.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from loguru import logger

from shortlist.engine.clients.plex_pms import WatchedRead
from shortlist.engine.models import MediaType, WatchedItem
from shortlist.server.db.models import User, WatchedTitle, WatchSyncState
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.watch_cache import CURSOR_OVERLAP, OnServer, WatchCache
from tests.db_helpers import disposing_engine

SECTION = "1"


@pytest.fixture
def sessions(tmp_path: Path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        yield make_session_factory(engine)


@pytest.fixture
def user_id(sessions):
    with sessions() as session:
        user = User(username="sarah", slug="sarah", plex_account_id=1, user_type="shared", enabled=True)
        session.add(user)
        session.commit()
        return user.id


def profile():
    return SimpleNamespace(username="sarah", slug="sarah")


_SAME_AS_TMDB = object()


def watched(title: str, *, tmdb_id: int, days_ago: float = 1, rating_key=_SAME_AS_TMDB) -> WatchedItem:
    """A watched title. `rating_key=None` really means none — the default mirrors tmdb_id."""
    return WatchedItem(
        title=title,
        media_type=MediaType.MOVIE,
        watched_at=datetime.now(UTC) - timedelta(days=days_ago),
        tmdb_id=tmdb_id,
        rating_key=tmdb_id if rating_key is _SAME_AS_TMDB else rating_key,
    )


def sync(
    cache,
    sessions,
    user_id,
    items,
    *,
    force_full=False,
    reconcile=False,
    capture=None,
    section=SECTION,
    covers_window=True,
    library="",
    on_server=None,
):
    """Run one section sync against a reader that returns `items` verbatim, whatever it was asked for.

    Use `sync_pms` unless the point of the test IS the mismatch: a real incremental read returns
    everything at or after `since`, including the deliberate overlap, so a reader that answers with
    only the newest titles is claiming every other title in the window was un-watched.

    `covers_window` is the reader's claim that it returned everything it was asked for — the only
    thing that lets the cache delete on absence. It is the claim for BOTH read shapes: for an
    incremental read, everything at or after `since`; for a complete one, the whole library. Pass
    False to model a truncated walk of either.
    """

    def read(since):
        if capture is not None:
            capture.append(since)
        return WatchedRead(items=list(items), covers_window=covers_window)

    with sessions() as session:
        outcome = cache.sync_section(
            session,
            profile(),
            user_id,
            section,
            MediaType.MOVIE,
            read,
            library=library,
            force_full=force_full,
            reconcile=reconcile,
            on_server=on_server,
        )
        session.commit()
    return outcome


def sync_pms(
    cache,
    sessions,
    user_id,
    library,
    *,
    force_full=False,
    reconcile=False,
    capture=None,
    section=SECTION,
    name="",
    on_server=None,
):
    """Run one section sync against a reader modelling a HEALTHY PMS: `library` is what the server
    holds NOW, the walk returns everything in it viewed at or after `since`, and it claims to have
    covered the window.

    Un-watching is therefore expressed the way it really happens — the title is simply absent from
    the library on the next call — rather than by hand-picking what the reader returns.

    This models the IDEAL reader. Whether the real `PlexClient.watched_titles` can actually deliver
    that coverage — and correctly refuses to claim it when it cannot — is the contract between the
    client and this cache, and is covered against real HTTP in
    `test_clients_watched.py::TestWatchedWindowCoverage`.
    """

    def read(since):
        if capture is not None:
            capture.append(since)
        return WatchedRead(
            items=[item for item in library if since is None or item.watched_at >= since],
            covers_window=True,
        )

    with sessions() as session:
        outcome = cache.sync_section(
            session,
            profile(),
            user_id,
            section,
            MediaType.MOVIE,
            read,
            library=name,
            force_full=force_full,
            reconcile=reconcile,
            on_server=on_server,
        )
        session.commit()
    return outcome


class TestFullVsIncremental:
    def test_the_first_read_is_always_full(self, sessions, user_id):
        cache = WatchCache(sessions)
        asked: list[datetime | None] = []

        outcome = sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1)], capture=asked)

        assert outcome.full is True
        assert asked == [None], "there is nothing to be incremental against on a first read"

    def test_the_next_read_asks_only_for_what_changed(self, sessions, user_id):
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=2)])

        asked: list[datetime | None] = []
        sync(cache, sessions, user_id, [], capture=asked)

        assert asked[0] is not None, "the second read re-read everything"

    def test_the_cursor_sits_behind_the_newest_watch(self, sessions, user_id):
        """A page walk takes time and Plex stamps `lastViewedAt` from its own clock. Resuming from
        exactly the newest timestamp skips anything written during the walk."""
        cache = WatchCache(sessions)
        newest = watched("Heat", tmdb_id=1, days_ago=1)

        sync(cache, sessions, user_id, [newest])

        with sessions() as session:
            state = session.query(WatchSyncState).one()
            cursor = state.cursor_viewed_at.replace(tzinfo=UTC)
        assert cursor == newest.watched_at - CURSOR_OVERLAP

    def test_a_full_read_falls_due_again_on_schedule(self, sessions, user_id):
        """An incremental read cannot see an un-watch or a deletion, so a complete one has to happen
        regardless of how well the cursor is working."""
        cache = WatchCache(sessions, full_every=timedelta(days=7))
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1)])

        with sessions() as session:
            assert cache.needs_full(session, user_id, SECTION) is False
            state = session.query(WatchSyncState).one()
            state.last_full_at = datetime.now(UTC) - timedelta(days=8)
            session.commit()
        with sessions() as session:
            assert cache.needs_full(session, user_id, SECTION) is True


class TestCorrectness:
    def test_a_reconcile_pass_drops_a_title_that_was_un_watched(self, sessions, user_id):
        """The whole reason the periodic reconcile exists — nothing else can notice this."""
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2)])

        sync(
            cache,
            sessions,
            user_id,
            [watched("Heat", tmdb_id=1)],
            force_full=True,
            reconcile=True,
            on_server=server_with(1, 2, 3, 4),
        )

        with sessions() as session:
            assert [row.title for row in session.query(WatchedTitle).all()] == ["Heat"]

    def test_a_complete_read_alone_does_NOT_drop_anything(self, sessions, user_id):
        """Every sync reads the whole library now (issue #108). Only the periodic pass may DELETE.

        Keeping those separate is what stopped the read getting 42x more frequent from making the
        destructive path 42x more frequent with it — `covers_window` is derived from the same
        response it validates, so a server that under-reports consistently proves itself complete.
        """
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2)])

        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1)], force_full=True)

        with sessions() as session:
            assert {row.title for row in session.query(WatchedTitle).all()} == {"Heat", "Dune"}

    def test_a_read_that_loses_most_of_a_section_is_confirmed_before_anything_is_deleted(self, sessions, user_id):
        """`covers_window` is derived from the response it validates, so a server that under-reports
        `totalSize` proves itself complete — and `totalSize="0"` is the extreme of that, erasing the
        section while reporting success. Reproduced in review against the real client.

        A second read is asked for before dropping most of a library. Here it disagrees, so nothing
        goes. One extra request, only on the rare pass that would delete half a library.
        """
        cache = WatchCache(sessions)
        full = [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2), watched("Alien", tmdb_id=3)]
        sync(cache, sessions, user_id, full)

        answers = [[], full]  # the truncated answer first, the truth on the confirming read
        with sessions() as session:
            cache.sync_section(
                session,
                profile(),
                user_id,
                SECTION,
                MediaType.MOVIE,
                lambda since: WatchedRead(items=list(answers.pop(0)), covers_window=True),
                force_full=True,
                reconcile=True,
                on_server=server_with(1, 2, 3),
            )
            session.commit()

        with sessions() as session:
            assert {r.title for r in session.query(WatchedTitle).all()} == {"Heat", "Dune", "Alien"}
        assert answers == [], "the confirming read was never made"

    def test_a_section_that_really_did_empty_is_swept_once_a_second_read_agrees(self, sessions, user_id):
        """The guard must not become a reason stale titles live for ever. Two reads agreeing that a
        library is empty is the answer being consistent, not a blip — and `watching_account`'s undo
        no longer depends on this, it deletes its own rows."""
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2)])

        sync(cache, sessions, user_id, [], force_full=True, reconcile=True, on_server=server_with(1, 2, 3, 4))

        with sessions() as session:
            assert session.query(WatchedTitle).count() == 0

    def test_transferred_rows_do_not_make_the_shrink_guard_fire(self, sessions, user_id):
        """The guard compares the read against the DELETABLE rows, not against every cached row.

        The replace only ever touches `source_viewed_at IS NULL`, so counting transferred rows on the
        other side of the comparison put the two on different populations. On a watching account
        carrying a transfer that inflated the count permanently: the guard fired on every reconcile
        for ever, bought a second full page-walk each time, and told the operator that titles had
        vanished when nothing had.
        """
        from datetime import UTC, datetime

        cache = WatchCache(sessions)
        ordinary = [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2)]
        sync(cache, sessions, user_id, ordinary)
        with sessions() as session:
            for n in range(8):
                session.add(
                    WatchedTitle(
                        user_id=user_id,
                        section_key=SECTION,
                        rating_key=900 + n,
                        tmdb_id=900 + n,
                        media_type="movie",
                        title=f"Transferred {n}",
                        viewed_at=datetime.now(UTC),
                        source_viewed_at=datetime.now(UTC),
                    )
                )
            session.commit()

        reads = []

        def read(since):
            reads.append(since)
            return WatchedRead(items=ordinary, covers_window=True)

        with sessions() as session:
            cache.sync_section(
                session, profile(), user_id, SECTION, MediaType.MOVIE, read, force_full=True, reconcile=True
            )
            session.commit()

        assert len(reads) == 1, "the guard fired on an account that had merely been transferred to"
        with sessions() as session:
            assert session.query(WatchedTitle).count() == 10, "nothing was gone, so nothing should go"

    def test_a_confirming_read_that_RAISES_keeps_the_cached_titles(self, sessions, user_id):
        """The likeliest real outcome of the second read: a full library re-read failing against a
        PMS that just answered short. That is evidence against the first answer, not for it."""
        cache = WatchCache(sessions)
        full = [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2), watched("Alien", tmdb_id=3)]
        sync(cache, sessions, user_id, full)

        calls = []

        def read(since):
            calls.append(since)
            if len(calls) > 1:
                raise TimeoutError("PMS went away")
            return WatchedRead(items=[], covers_window=True)

        with sessions() as session:
            cache.sync_section(
                session,
                profile(),
                user_id,
                SECTION,
                MediaType.MOVIE,
                read,
                force_full=True,
                reconcile=True,
                on_server=server_with(1, 2, 3),
            )
            session.commit()

        assert len(calls) == 2
        with sessions() as session:
            assert session.query(WatchedTitle).count() == 3

    def test_a_confirming_read_with_no_coverage_claim_keeps_the_cached_titles(self, sessions, user_id):
        """A bare list carries no coverage claim, so it cannot corroborate a mass deletion — and it
        is what every test double and any non-`WatchedRead` reader hands back."""
        cache = WatchCache(sessions)
        full = [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2), watched("Alien", tmdb_id=3)]
        sync(cache, sessions, user_id, full)

        answers = [WatchedRead(items=[], covers_window=True), []]

        with sessions() as session:
            cache.sync_section(
                session,
                profile(),
                user_id,
                SECTION,
                MediaType.MOVIE,
                lambda since: answers.pop(0),
                force_full=True,
                reconcile=True,
            )
            session.commit()

        with sessions() as session:
            assert session.query(WatchedTitle).count() == 3

    def test_a_section_halving_exactly_is_below_the_bar(self, sessions, user_id):
        """The boundary. `len(items) * 2 < cached` — 2 of 4 is not MORE than half gone, so it needs
        no second read. Pinned because this is the one place an off-by-one would live."""
        cache = WatchCache(sessions)
        full = [watched(t, tmdb_id=i) for i, t in enumerate(["Heat", "Dune", "Alien", "Solaris"], start=1)]
        sync(cache, sessions, user_id, full)

        reads = []

        def read(since):
            reads.append(since)
            return WatchedRead(items=full[:2], covers_window=True)

        with sessions() as session:
            cache.sync_section(
                session,
                profile(),
                user_id,
                SECTION,
                MediaType.MOVIE,
                read,
                force_full=True,
                reconcile=True,
                on_server=server_with(1, 2, 3, 4),
            )
            session.commit()

        assert len(reads) == 1, "an exact halving triggered a confirming read"
        with sessions() as session:
            assert {r.title for r in session.query(WatchedTitle).all()} == {"Heat", "Dune"}

    def test_a_small_shrink_needs_no_confirmation(self, sessions, user_id):
        """One or two un-watches is the ordinary case and must not cost a second request every time."""
        cache = WatchCache(sessions)
        full = [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2), watched("Alien", tmdb_id=3)]
        sync(cache, sessions, user_id, full)

        reads = []

        def read(since):
            reads.append(since)
            return WatchedRead(items=full[:2], covers_window=True)

        with sessions() as session:
            cache.sync_section(
                session,
                profile(),
                user_id,
                SECTION,
                MediaType.MOVIE,
                read,
                force_full=True,
                reconcile=True,
                on_server=server_with(1, 2, 3, 4),
            )
            session.commit()

        assert len(reads) == 1, "a routine un-watch triggered a confirming read"
        with sessions() as session:
            assert {r.title for r in session.query(WatchedTitle).all()} == {"Heat", "Dune"}

    def test_an_incremental_read_keeps_what_it_did_not_ask_about(self, sessions, user_id):
        """The opposite failure: an incremental top-up must not be mistaken for the whole truth. It
        merges into what is already cached; only titles inside the window it actually covered are
        ever removed."""
        cache = WatchCache(sessions)
        library = [watched("Heat", tmdb_id=1, days_ago=30), watched("Dune", tmdb_id=2, days_ago=2)]
        sync_pms(cache, sessions, user_id, library)

        library.append(watched("Arrival", tmdb_id=3, days_ago=1))
        asked: list[datetime | None] = []
        sync_pms(cache, sessions, user_id, library, capture=asked)

        assert asked[0] is not None and asked[0] > library[0].watched_at, "Heat sits outside the window"
        with sessions() as session:
            assert {row.title for row in session.query(WatchedTitle).all()} == {"Heat", "Dune", "Arrival"}

    def test_re_seeing_a_title_updates_it_rather_than_duplicating_it(self, sessions, user_id):
        """The cursor overlaps deliberately, so every incremental read re-sees a few recent titles."""
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=2)])

        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=1)])

        with sessions() as session:
            rows = session.query(WatchedTitle).all()
            assert len(rows) == 1
            assert rows[0].viewed_at.replace(tzinfo=UTC) > datetime.now(UTC) - timedelta(days=1, minutes=1)

    def test_seeding_then_topping_up_matches_one_complete_read(self, sessions, user_id):
        """The property that makes the whole optimisation legitimate: however the set was assembled,
        it must equal what a single complete read would have given."""
        everything = [watched(f"T{i}", tmdb_id=i, days_ago=30 - i) for i in range(10)]

        cache = WatchCache(sessions)
        sync_pms(cache, sessions, user_id, everything[:6])
        sync_pms(cache, sessions, user_id, everything)
        with sessions() as session:
            incremental = {item.tmdb_id for item in cache.watched_set(session, user_id)}

        with sessions() as session:
            session.query(WatchedTitle).delete()
            session.query(WatchSyncState).delete()
            session.commit()
        sync_pms(cache, sessions, user_id, everything, force_full=True)
        with sessions() as session:
            complete = {item.tmdb_id for item in cache.watched_set(session, user_id)}

        assert incremental == complete

    def test_a_failed_read_leaves_the_cursor_where_it_was(self, sessions, user_id):
        """Advancing past a read that raised would silently skip whatever it missed, for ever."""
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=5)])
        with sessions() as session:
            before = session.query(WatchSyncState).one().cursor_viewed_at

        def boom(_since):
            raise RuntimeError("PMS is down")

        with sessions() as session, pytest.raises(RuntimeError):
            cache.sync_section(session, profile(), user_id, SECTION, MediaType.MOVIE, boom)

        with sessions() as session:
            assert session.query(WatchSyncState).one().cursor_viewed_at == before

    def test_a_title_with_no_rating_key_is_still_cached(self, sessions, user_id):
        """Dropping it would mean the cache silently holds less than the direct read did."""
        cache = WatchCache(sessions)

        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=77, rating_key=None)])

        with sessions() as session:
            items = cache.watched_set(session, user_id)
            assert [item.tmdb_id for item in items] == [77]
            # The fallback key is ours, not Plex's — it must not be handed back as a rating key.
            assert items[0].rating_key is None

    def test_an_empty_library_does_not_get_read_in_full_for_ever(self, sessions, user_id):
        cache = WatchCache(sessions)
        assert sync(cache, sessions, user_id, []).full is True

        assert sync(cache, sessions, user_id, []).full is False

    def test_a_section_that_cannot_be_topped_up_is_forced_back_to_a_full_read(self, sessions, user_id):
        """The escape hatch. If the PMS refuses the incremental `lastViewedAt>=` filter, every
        incremental read raises, the cursor never advances, and the cache goes stale for ever —
        silently re-recommending titles people have already seen. A full read sends no filter, so
        forcing one is the way out."""
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1)])
        with sessions() as session:
            assert cache.needs_full(session, user_id, SECTION) is False

            cache.force_full_next_time(session, user_id, SECTION)
            session.commit()

        with sessions() as session:
            assert cache.needs_full(session, user_id, SECTION) is True
        asked: list[datetime | None] = []
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1)], capture=asked)
        assert asked == [None], "the recovery read must send no filter at all"


class TestUnwatching:
    """People un-watch things — a mis-click, the kid's play on the wrong profile, a reset for a
    rewatch. Removal happens at three scopes and none of them subsumes the next, so each is pinned
    here separately."""

    def test_an_incremental_read_drops_a_title_un_watched_inside_its_window(self, sessions, user_id):
        """The read covers its window completely, so a cached title it did not return is not watched."""
        cache = WatchCache(sessions)
        library = [watched("Heat", tmdb_id=1, days_ago=2), watched("Dune", tmdb_id=2, days_ago=2)]
        sync_pms(cache, sessions, user_id, library)

        library.pop()  # Dune un-watched: no lastViewedAt any more, so the walk cannot return it
        sync_pms(cache, sessions, user_id, library, on_server=server_with(1, 2, 3, 4))

        with sessions() as session:
            assert [row.title for row in session.query(WatchedTitle).all()] == ["Heat"]

    def test_an_un_watch_older_than_the_cursor_waits_for_the_full_read(self, sessions, user_id):
        """The limit of any incremental scheme, pinned so nobody later mistakes it for a bug: nothing
        in a response covering the last day points at a title watched a month ago."""
        cache = WatchCache(sessions)
        library = [watched("Heat", tmdb_id=1, days_ago=30), watched("Dune", tmdb_id=2, days_ago=1)]
        sync_pms(cache, sessions, user_id, library)

        library.pop(0)
        sync_pms(cache, sessions, user_id, library, on_server=server_with(1, 2, 3, 4))

        with sessions() as session:
            assert {row.title for row in session.query(WatchedTitle).all()} == {"Heat", "Dune"}

        sync_pms(cache, sessions, user_id, library, force_full=True, reconcile=True, on_server=server_with(1, 2, 3, 4))

        with sessions() as session:
            assert [row.title for row in session.query(WatchedTitle).all()] == ["Dune"]

    def test_a_title_with_no_watch_timestamp_is_never_dropped_by_the_window(self, sessions, user_id):
        """A title Plex reports with no `lastViewedAt` is stamped 1970 and SKIPPED by the incremental
        walk — so it is absent from every incremental response without having been un-watched. 1970
        sits outside every window, which is the only thing stopping it being deleted on sight."""
        cache = WatchCache(sessions)
        no_stamp = WatchedItem(
            title="Solaris",
            media_type=MediaType.MOVIE,
            watched_at=datetime(1970, 1, 1, tzinfo=UTC),
            tmdb_id=9,
            rating_key=9,
        )
        sync(cache, sessions, user_id, [no_stamp, watched("Heat", tmdb_id=1, days_ago=1)])

        # The reader is right to omit it: the walk skips a no-timestamp title rather than returning it.
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=1)])

        with sessions() as session:
            assert {row.title for row in session.query(WatchedTitle).all()} == {"Solaris", "Heat"}

    def test_a_title_outside_the_window_survives_a_read_that_returns_nothing(self, sessions, user_id):
        """The delete must be scoped to the window, not to 'everything the read didn't mention'."""
        cache = WatchCache(sessions)
        sync(
            cache,
            sessions,
            user_id,
            [watched("Heat", tmdb_id=1, days_ago=90), watched("Dune", tmdb_id=2, days_ago=1)],
        )

        sync(cache, sessions, user_id, [], on_server=server_with(1, 2, 3, 4))

        with sessions() as session:
            titles = {row.title for row in session.query(WatchedTitle).all()}
        assert titles == {"Heat"}, "the old title was outside the window and must survive"

    def test_a_read_that_cannot_prove_it_covered_the_window_deletes_nothing(self, sessions, user_id):
        """The guard that keeps a truncated read from reading as a mass un-watch.

        A walk that stopped early looks identical from here: titles are simply absent. On a PMS that
        omits `totalSize` and caps the container below our page size, an ordinary quiet night would
        otherwise delete every cached title in the window. Unproven coverage tops up and removes
        nothing — a stale row, never a deleted one.
        """
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=2), watched("Dune", tmdb_id=2, days_ago=2)])

        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=1)], covers_window=False)

        with sessions() as session:
            assert {row.title for row in session.query(WatchedTitle).all()} == {"Heat", "Dune"}

    def test_a_reader_that_makes_no_coverage_claim_deletes_nothing(self, sessions, user_id):
        """A reader returning a bare list — a test double, or any future source that isn't the PMS
        client — has claimed nothing about how much of the window it read. Silently treating that as
        full coverage is how this delete path would get re-enabled by accident."""
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=2), watched("Dune", tmdb_id=2, days_ago=2)])

        with sessions() as session:
            cache.sync_section(
                session,
                profile(),
                user_id,
                SECTION,
                MediaType.MOVIE,
                lambda since: [watched("Heat", tmdb_id=1, days_ago=1)],
            )
            session.commit()

        with sessions() as session:
            assert {row.title for row in session.query(WatchedTitle).all()} == {"Heat", "Dune"}

    def test_one_section_un_watch_does_not_touch_another(self, sessions, user_id):
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=1)], section="1")
        sync(cache, sessions, user_id, [watched("Dune", tmdb_id=2, days_ago=1)], section="2")

        sync(cache, sessions, user_id, [], section="1", on_server=server_with(1, 2, 3, 4))

        with sessions() as session:
            assert [row.title for row in session.query(WatchedTitle).all()] == ["Dune"]


class TestDeadLibraries:
    """A library removed from the server is swept by nothing else: the periodic full read only ever
    replaces sections it successfully READ."""

    def test_a_library_no_longer_on_the_server_is_forgotten(self, sessions, user_id):
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1)], section="1")
        sync(cache, sessions, user_id, [watched("Dune", tmdb_id=2)], section="2")

        with sessions() as session:
            dropped = cache.forget_dead_sections(session, user_id, {"1"}, {MediaType.MOVIE: server_with(1, 2)})
            session.commit()

        assert dropped == 1
        with sessions() as session:
            assert [row.title for row in session.query(WatchedTitle).all()] == ["Heat"]
            assert [state.section_key for state in session.query(WatchSyncState).all()] == ["1"]

    def test_the_cursor_goes_with_the_titles(self, sessions, user_id):
        """Dropping rows but keeping the cursor would leave `needs_full` answering False against an
        empty cache, so a library that came back would stay thin until its next scheduled full read."""
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Dune", tmdb_id=2)], section="2")
        with sessions() as session:
            assert cache.needs_full(session, user_id, "2") is False

            cache.forget_dead_sections(session, user_id, {"1"}, {MediaType.MOVIE: server_with(2)})
            session.commit()

        with sessions() as session:
            assert cache.needs_full(session, user_id, "2") is True

    def test_an_empty_library_list_is_treated_as_a_blip_not_an_empty_server(self, sessions, user_id):
        """Acting on it would wipe every cached watch for everyone on one bad PMS response."""
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1)])

        with sessions() as session:
            assert cache.forget_dead_sections(session, user_id, set(), {MediaType.MOVIE: server_with(1)}) == 0
            session.commit()

        with sessions() as session:
            assert session.query(WatchedTitle).count() == 1


class TestUserRatingSurvivesTheCache:
    """The rating has to make it PMS -> cache -> engine, or the feature silently does nothing.

    Everything else about issue #69 is tested on in-memory items. This is the one seam where a
    correct engine and a correct client can still add up to nothing: the cache is what the run
    actually reads from, and a column that is written but never read back (or read but never
    written) fails invisibly — every rating would simply look absent, which is indistinguishable
    from the 99.7% of titles nobody rated.
    """

    def _rated(self, title: str, *, tmdb_id: int, rating: float | None) -> WatchedItem:
        item = watched(title, tmdb_id=tmdb_id)
        return WatchedItem(**{**item.__dict__, "user_rating": rating})

    def test_a_rating_written_by_a_sync_is_read_back_by_the_engine(self, sessions, user_id):
        cache = WatchCache(sessions)

        sync_pms(cache, sessions, user_id, [self._rated("Hated It", tmdb_id=1, rating=2.0)])

        with sessions() as session:
            (item,) = cache.watched_set(session, user_id)
        assert item.user_rating == 2.0
        assert item.is_human_rating is True

    def test_an_unrated_title_reads_back_as_unrated_rather_than_zero(self, sessions, user_id):
        """0.0 is a rating someone can give, so the round trip must preserve None as None."""
        cache = WatchCache(sessions)

        sync_pms(cache, sessions, user_id, [self._rated("Never Rated", tmdb_id=1, rating=None)])

        with sessions() as session:
            (item,) = cache.watched_set(session, user_id)
        assert item.user_rating is None

    def test_changing_a_rating_updates_the_cached_row(self, sessions, user_id):
        """An upsert, not an insert — otherwise the first rating a person ever gives is permanent."""
        cache = WatchCache(sessions)
        sync_pms(cache, sessions, user_id, [self._rated("Changed My Mind", tmdb_id=1, rating=2.0)])

        sync_pms(
            cache,
            sessions,
            user_id,
            [self._rated("Changed My Mind", tmdb_id=1, rating=10.0)],
            force_full=True,
        )

        with sessions() as session:
            (item,) = cache.watched_set(session, user_id)
        assert item.user_rating == 10.0

    def test_withdrawing_a_rating_clears_it(self, sessions, user_id):
        """The case a guarded write would break. Someone thumbs-downs a title, then removes the
        rating in Plex — if the cache only wrote non-None values, the withdrawn judgement would keep
        shaping their row for ever and nothing on any screen would explain why."""
        cache = WatchCache(sessions)
        sync_pms(cache, sessions, user_id, [self._rated("Took It Back", tmdb_id=1, rating=2.0)])

        sync_pms(cache, sessions, user_id, [self._rated("Took It Back", tmdb_id=1, rating=None)], force_full=True)

        with sessions() as session:
            (item,) = cache.watched_set(session, user_id)
        assert item.user_rating is None, "an un-rating must clear the column, not be skipped"


class TestLibraryNameIsCached:
    """The library's DISPLAY name is cached beside its key, because nothing else can supply it later.

    The watched page groups a title's library copies into one row and names the libraries on it
    (issue #111), and that page is deliberately a pure DB read — it never talks to Plex. So if the
    sync doesn't record the name, no later read can recover it.
    """

    def _names(self, sessions, user_id) -> list[str]:
        with sessions() as session:
            return [row.library for row in session.query(WatchedTitle).filter(WatchedTitle.user_id == user_id)]

    def test_the_name_the_sync_was_given_lands_on_the_row(self, sessions, user_id):
        cache = WatchCache(sessions)

        sync_pms(cache, sessions, user_id, [watched("Dune", tmdb_id=1)], name="4K Movies")

        assert self._names(sessions, user_id) == ["4K Movies"]

    def test_renaming_the_library_in_plex_updates_the_cached_name(self, sessions, user_id):
        """The name is Plex's to change, and a stale one would mislabel every row from that library."""
        cache = WatchCache(sessions)
        sync_pms(cache, sessions, user_id, [watched("Dune", tmdb_id=1)], name="4K Movies")

        sync_pms(cache, sessions, user_id, [watched("Dune", tmdb_id=1)], name="Movies (4K)", force_full=True)

        assert self._names(sessions, user_id) == ["Movies (4K)"]

    def test_a_sync_that_does_not_know_the_name_leaves_the_recorded_one_alone(self, sessions, user_id):
        """Writing "" unconditionally would let any caller without a name blank one already on record,
        and the page would lose the library line until the next sync put it back."""
        cache = WatchCache(sessions)
        sync_pms(cache, sessions, user_id, [watched("Dune", tmdb_id=1)], name="4K Movies")

        sync_pms(cache, sessions, user_id, [watched("Dune", tmdb_id=1)], force_full=True)

        assert self._names(sessions, user_id) == ["4K Movies"]

    def test_an_incremental_read_renames_only_the_rows_it_returned(self, sessions, user_id):
        """The other half of the rename matrix, stated rather than implied away.

        `_upsert` only rewrites rows the read RETURNED, and an incremental read stops at the cursor —
        so a title watched before it keeps the old library name while a recent one gets the new one,
        and the same library briefly appears under two names in the filter. It has a one-sync ceiling
        in production, because every real sync reads FULL (issue #108: `watch_sync.refresh_watched`
        and `prefill_history` both pass `force_full=True`), which is the case the test above covers.
        Pinned so nobody reads that test as a promise this path does not make.
        """
        cache = WatchCache(sessions)
        old_watch = watched("Watched Last Month", tmdb_id=1, days_ago=30)
        recent = watched("Watched Yesterday", tmdb_id=2, days_ago=1)
        sync_pms(cache, sessions, user_id, [old_watch, recent], name="4K Movies")

        sync_pms(cache, sessions, user_id, [old_watch, recent], name="Movies (4K)")

        with sessions() as session:
            names = {
                row.title: row.library for row in session.query(WatchedTitle).filter(WatchedTitle.user_id == user_id)
            }
        assert names == {"Watched Last Month": "4K Movies", "Watched Yesterday": "Movies (4K)"}

    def test_a_row_cached_before_the_name_existed_gets_one_on_the_next_sync(self, sessions, user_id):
        """The upgrade path: 0087 backfills nothing, because the name lives on the PMS."""
        cache = WatchCache(sessions)
        sync_pms(cache, sessions, user_id, [watched("Dune", tmdb_id=1)])
        assert self._names(sessions, user_id) == [""]

        sync_pms(cache, sessions, user_id, [watched("Dune", tmdb_id=1)], name="Movies", force_full=True)

        assert self._names(sessions, user_id) == ["Movies"]


class TestTheEpochNeverOverwritesARealDate:
    """A show marked watched carries no `lastViewedAt` of its own and is dated from its newest
    watched EPISODE. That repair is a second network read, so it can fail on its own — and when it
    does the reader honestly degrades to 1970.

    Writing that through would rewrite a correct cached date back to "finished 20697d ago" (the
    reported symptom of #108) until some later sync happened to succeed. Worse, the date is what
    `_drop_vanished_since` uses to decide whether a row is inside its window at all.
    """

    def test_a_failed_date_repair_does_not_reset_a_date_already_cached(self, sessions, user_id):
        cache = WatchCache(sessions)
        real = datetime.now(UTC) - timedelta(days=2)
        sync(cache, sessions, user_id, [WatchedItem("Marked Series", MediaType.MOVIE, real, tmdb_id=7, rating_key=7)])

        # The same title on a night the episode read failed: the reader can only offer the epoch.
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        sync(cache, sessions, user_id, [WatchedItem("Marked Series", MediaType.MOVIE, epoch, tmdb_id=7, rating_key=7)])

        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=7).one()
            assert row.viewed_at.replace(tzinfo=UTC) != epoch, "a failed date repair reset a good date to 1970"
            assert abs((row.viewed_at.replace(tzinfo=UTC) - real).total_seconds()) < 1

    def test_a_first_sighting_still_records_the_epoch(self, sessions, user_id):
        """The guard protects an EXISTING date; it must not refuse to store the only one there is.

        A show nothing can date is genuinely unknown, and the epoch is how the rest of the system
        reads "unknown" — it weighs zero as a seed. Dropping the write would leave `viewed_at` at
        the insert-time default, i.e. today, which claims the opposite.
        """
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        cache = WatchCache(sessions)
        sync(
            cache, sessions, user_id, [WatchedItem("No Date Anywhere", MediaType.MOVIE, epoch, tmdb_id=8, rating_key=8)]
        )

        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=8).one()
            assert row.viewed_at.replace(tzinfo=UTC) == epoch

    def test_a_real_date_still_replaces_an_epoch(self, sessions, user_id):
        """The guard is one-way. Once the episode read succeeds, the row must take the real date."""
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [WatchedItem("Marked Series", MediaType.MOVIE, epoch, tmdb_id=9, rating_key=9)])

        real = datetime.now(UTC) - timedelta(hours=3)
        sync(cache, sessions, user_id, [WatchedItem("Marked Series", MediaType.MOVIE, real, tmdb_id=9, rating_key=9)])

        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=9).one()
            assert abs((row.viewed_at.replace(tzinfo=UTC) - real).total_seconds()) < 1


class TestAKeylessRowIsNotChurnedEveryPass:
    """The targeted delete exists so a quiet night writes nothing. It keys on `_cache_key`, which
    stores an item with no `ratingKey` under its NEGATED tmdb_id — so a key set built from
    `item.rating_key` alone left those rows out of it, and every pass deleted and re-inserted them.

    No data was lost (the upsert immediately put them back), which is exactly why nothing noticed.
    """

    def test_a_row_with_no_rating_key_survives_a_reconcile_intact(self, sessions, user_id):
        cache = WatchCache(sessions)
        items = [watched("Keyless", tmdb_id=42, rating_key=None), watched("Normal", tmdb_id=43)]
        sync(cache, sessions, user_id, items, force_full=True, reconcile=True)

        with sessions() as session:
            before = {r.title: r.id for r in session.query(WatchedTitle).filter_by(user_id=user_id)}
        assert set(before) == {"Keyless", "Normal"}

        sync(cache, sessions, user_id, items, force_full=True, reconcile=True)

        with sessions() as session:
            after = {r.title: r.id for r in session.query(WatchedTitle).filter_by(user_id=user_id)}
        assert after == before, "the keyless row was deleted and re-inserted rather than left alone"


def show(title: str, *, rating_key: int, viewed: int, leaf: int, watched_at: datetime) -> WatchedItem:
    return WatchedItem(
        title=title,
        media_type=MediaType.SHOW,
        watched_at=watched_at,
        tmdb_id=rating_key,
        rating_key=rating_key,
        viewed_leaf_count=viewed,
        leaf_count=leaf,
    )


class TestAMarkedWatchedShowGetsItsRealDate:
    """Plex bumps a show's `viewedLeafCount` when its episodes are MARKED and leaves the show's own
    `lastViewedAt` alone — so a partly-watched series finished today still reads as finished months
    ago (issue #108, reported after the first round of fixes).

    Not cosmetic: that date is the recency half of a seed's weight and halves every ~45 days, so a
    series marked watched today but dated two years ago never seeds. The person finishes a show and
    gets nothing like it recommended.

    Reproduced on a real server before this existed: a show went 1/8 -> 8/8 and kept its 2024-10-11
    date, while every one of its episodes carried that day's date.
    """

    def _sync(self, cache, sessions, user_id, items, repair=None):
        with sessions() as session:
            cache.sync_section(
                session,
                profile(),
                user_id,
                SECTION,
                MediaType.SHOW,
                lambda since: WatchedRead(items=list(items), covers_window=True),
                repair_dates=repair,
                force_full=True,
                reconcile=True,
            )
            session.commit()

    def test_the_count_rising_with_a_frozen_date_takes_the_episode_date(self, sessions, user_id):
        cache = WatchCache(sessions)
        old = datetime.now(UTC) - timedelta(days=700)
        self._sync(cache, sessions, user_id, [show("Marked", rating_key=5, viewed=1, leaf=8, watched_at=old)])

        real = datetime.now(UTC) - timedelta(minutes=5)
        asked: list[set[int]] = []

        def repair(keys):
            asked.append(set(keys))
            return {5: real}

        # Plex now reports 8 of 8 — and the SAME stale date.
        self._sync(cache, sessions, user_id, [show("Marked", rating_key=5, viewed=8, leaf=8, watched_at=old)], repair)

        assert asked == [{5}], f"the wrong shows were sent for dating: {asked}"
        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=5).one()
            assert abs((row.viewed_at.replace(tzinfo=UTC) - real).total_seconds()) < 1

    def test_a_show_they_actually_PLAYED_is_left_alone(self, sessions, user_id):
        """Playing updates the show's own date, so Plex is already right and there is nothing to ask."""
        cache = WatchCache(sessions)
        old = datetime.now(UTC) - timedelta(days=700)
        self._sync(cache, sessions, user_id, [show("Played", rating_key=6, viewed=1, leaf=8, watched_at=old)])

        asked: list[set[int]] = []
        moved = datetime.now(UTC) - timedelta(hours=2)
        self._sync(
            cache,
            sessions,
            user_id,
            [show("Played", rating_key=6, viewed=8, leaf=8, watched_at=moved)],
            lambda keys: asked.append(set(keys)) or {},
        )

        assert asked == [], "asked Plex to re-date a show whose date had already moved"

    def test_a_FIRST_sighting_is_never_re_dated(self, sessions, user_id):
        """The guard that matters most, and the one whose absence would be worse than the bug.

        A show seen for the first time has no previous count to have risen from. Treating that as
        "the count went up" would re-date every row on a first sync, a rebuilt cache, or a newly
        added library — telling Shortlist a person's entire back catalogue was watched today, so all
        of it seeds at full strength. A wrong OLD date makes one show seed weakly; a wrong NEW date
        poisons every recommendation they get.
        """
        cache = WatchCache(sessions)
        asked: list[set[int]] = []
        long_ago = datetime.now(UTC) - timedelta(days=900)
        self._sync(
            cache,
            sessions,
            user_id,
            [show("Brand New", rating_key=7, viewed=40, leaf=40, watched_at=long_ago)],
            lambda keys: asked.append(set(keys)) or {},
        )

        assert asked == [], "a never-before-seen show was treated as newly marked"
        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=7).one()
            assert abs((row.viewed_at.replace(tzinfo=UTC) - long_ago).total_seconds()) < 1

    def test_an_episode_date_OLDER_than_the_show_never_moves_it_backwards(self, sessions, user_id):
        """A show can hold episodes watched years ago beside a recent play. The show's own date is
        right in that case, so the episode answer is only ever an improvement, never a replacement."""
        cache = WatchCache(sessions)
        recent = datetime.now(UTC) - timedelta(days=1)
        self._sync(cache, sessions, user_id, [show("Mixed", rating_key=8, viewed=2, leaf=20, watched_at=recent)])

        ancient = datetime.now(UTC) - timedelta(days=2000)
        self._sync(
            cache,
            sessions,
            user_id,
            [show("Mixed", rating_key=8, viewed=9, leaf=20, watched_at=recent)],
            lambda keys: {8: ancient},
        )

        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=8).one()
            assert abs((row.viewed_at.replace(tzinfo=UTC) - recent).total_seconds()) < 1, "the date went backwards"

    def test_the_repaired_date_SURVIVES_the_next_quiet_sync(self, sessions, user_id):
        """The one that makes the repair worth anything. Missing it, the fix lasted a single night.

        The repair only fires while the count is RISING, and `_upsert` then persists the new count.
        So the next sync sees an unchanged count, does not repair, and Plex hands back the same stale
        show date it always will — which used to be written straight over the good one. Every night.
        Two syncs looked green; the third is where it showed.
        """
        cache = WatchCache(sessions)
        old = datetime.now(UTC) - timedelta(days=700)
        real = datetime.now(UTC) - timedelta(minutes=5)
        self._sync(cache, sessions, user_id, [show("Marked", rating_key=11, viewed=1, leaf=8, watched_at=old)])
        self._sync(
            cache,
            sessions,
            user_id,
            [show("Marked", rating_key=11, viewed=8, leaf=8, watched_at=old)],
            lambda keys: {11: real},
        )
        # A quiet night. Plex reports the same count and the same stale date, for ever.
        self._sync(cache, sessions, user_id, [show("Marked", rating_key=11, viewed=8, leaf=8, watched_at=old)])

        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=11).one()
            assert abs((row.viewed_at.replace(tzinfo=UTC) - real).total_seconds()) < 1, (
                "the stale show date overwrote the repaired one — the fix lasted exactly one sync"
            )

    def test_un_marking_still_moves_the_date_back(self, sessions, user_id):
        """The guard above must not freeze a date for ever. A FALLING count is an un-mark, and the
        date should follow it rather than keeping a repair for something no longer watched."""
        cache = WatchCache(sessions)
        old = datetime.now(UTC) - timedelta(days=700)
        real = datetime.now(UTC) - timedelta(minutes=5)
        self._sync(cache, sessions, user_id, [show("Marked", rating_key=12, viewed=1, leaf=8, watched_at=old)])
        self._sync(
            cache,
            sessions,
            user_id,
            [show("Marked", rating_key=12, viewed=8, leaf=8, watched_at=old)],
            lambda keys: {12: real},
        )
        self._sync(cache, sessions, user_id, [show("Marked", rating_key=12, viewed=2, leaf=8, watched_at=old)])

        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=12).one()
            assert abs((row.viewed_at.replace(tzinfo=UTC) - old).total_seconds()) < 1, (
                "a falling count did not re-date — the guard froze the date instead of following the un-mark"
            )

    def test_a_transferred_row_is_still_repaired(self, sessions, user_id):
        """The detector must compare Plex's clock, not the transfer's.

        A transferred row carries the ORIGINAL account's historical date in `source_viewed_at`, which
        is always older than the replica's own stamp. Reading that as "the cached date" made
        `item.watched_at > cached_date` true on every pass, so a transferred account's marked-watched
        shows were silently never repaired.
        """
        cache = WatchCache(sessions)
        old = datetime.now(UTC) - timedelta(days=700)
        self._sync(cache, sessions, user_id, [show("Transferred", rating_key=13, viewed=1, leaf=8, watched_at=old)])
        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=13).one()
            row.source_viewed_at = datetime.now(UTC) - timedelta(days=1500)  # the true, much older date
            session.commit()

        asked: list[set[int]] = []
        real = datetime.now(UTC) - timedelta(minutes=5)
        self._sync(
            cache,
            sessions,
            user_id,
            [show("Transferred", rating_key=13, viewed=8, leaf=8, watched_at=old)],
            lambda keys: asked.append(set(keys)) or {13: real},
        )

        assert asked == [{13}], "a transferred row was never offered for repair"

    def test_a_failed_date_read_costs_the_date_and_nothing_else(self, sessions, user_id):
        cache = WatchCache(sessions)
        old = datetime.now(UTC) - timedelta(days=700)
        self._sync(cache, sessions, user_id, [show("Marked", rating_key=9, viewed=1, leaf=8, watched_at=old)])

        def boom(_keys):
            raise RuntimeError("plex.tv would not mint a token")

        self._sync(cache, sessions, user_id, [show("Marked", rating_key=9, viewed=8, leaf=8, watched_at=old)], boom)

        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=9).one()
            assert row.viewed_leaf_count == 8, "a failed date read lost the count too"
            assert abs((row.viewed_at.replace(tzinfo=UTC) - old).total_seconds()) < 1


class TestAFutureDateIsNeverKept:
    """A row cached with a watch date in the future, from before the reader stopped believing them.

    One reporter's server dated a show ~10 years ahead (issue #162). Seed recency is measured from
    the newest watch, so that one date made every real watch look a decade old and pinned the same
    seed every night. Both guards that keep a cached date over an incoming one would otherwise keep
    the bad date for ever, now that the reader hands back something older in its place.
    """

    _FUTURE = datetime.now(UTC) + timedelta(days=3750)

    def _sync(self, cache, sessions, user_id, items):
        with sessions() as session:
            cache.sync_section(
                session,
                profile(),
                user_id,
                SECTION,
                MediaType.SHOW,
                lambda since: WatchedRead(items=list(items), covers_window=True),
                force_full=True,
                reconcile=True,
            )
            session.commit()

    def _viewed_at(self, sessions, user_id, rating_key):
        with sessions() as session:
            row = session.query(WatchedTitle).filter_by(user_id=user_id, rating_key=rating_key).one()
            return row.viewed_at.replace(tzinfo=UTC)

    def test_an_unchanged_show_takes_its_real_date_over_a_cached_future_one(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._sync(cache, sessions, user_id, [show("Ahead", rating_key=5, viewed=8, leaf=8, watched_at=self._FUTURE)])

        real = datetime.now(UTC) - timedelta(days=3)
        self._sync(cache, sessions, user_id, [show("Ahead", rating_key=5, viewed=8, leaf=8, watched_at=real)])

        assert abs((self._viewed_at(sessions, user_id, 5) - real).total_seconds()) < 1

    def test_the_epoch_replaces_a_cached_future_date(self, sessions, user_id):
        """Unknown is the honest answer once nothing can date it, and it weighs zero as a seed."""
        cache = WatchCache(sessions)
        self._sync(cache, sessions, user_id, [show("Ahead", rating_key=6, viewed=8, leaf=8, watched_at=self._FUTURE)])

        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        self._sync(cache, sessions, user_id, [show("Ahead", rating_key=6, viewed=8, leaf=8, watched_at=epoch)])

        assert self._viewed_at(sessions, user_id, 6) == epoch


class TestAShowWhoseWatchedEpisodesWereDeleted:
    """Issue #173. The read now returns a show whose watched episodes were deleted, with 0 watched
    episodes and Plex's own date. The cache must keep it as exactly that: not re-date it, and hand it
    back with its real count of 0 and one watch, so the engine counts it as started."""

    def test_it_is_cached_with_its_real_count_and_date_and_read_back_as_one_watch(self, sessions, user_id):
        cache = WatchCache(sessions)
        watched_at = datetime.now(UTC) - timedelta(days=700)
        asked: list[set[int]] = []

        def sync_show(viewed: int) -> None:
            item = replace(show("Removed", rating_key=8, viewed=viewed, leaf=30, watched_at=watched_at), watch_count=1)
            with sessions() as session:
                cache.sync_section(
                    session,
                    profile(),
                    user_id,
                    SECTION,
                    MediaType.SHOW,
                    lambda since: WatchedRead(items=[item], covers_window=True),
                    repair_dates=lambda keys: asked.append(set(keys)) or {},
                    force_full=True,
                    reconcile=True,
                )
                session.commit()

        sync_show(5)  # five episodes watched
        sync_show(0)  # then those five deleted: Plex keeps the show's date, the count falls to 0

        with sessions() as session:
            [item] = cache.watched_set(session, user_id)
        assert (item.viewed_leaf_count, item.leaf_count, item.watch_count) == (0, 30, 1)
        assert abs((item.watched_at - watched_at).total_seconds()) < 1, "a falling count must not re-date it"
        assert asked == [], "a falling count is not a newly marked series"


def server_with(*tmdb_ids: int, placeholders: tuple[int, ...] = ()) -> OnServer:
    """What the server holds: these titles as real items, and these rating keys as Agregarr placeholders."""
    return OnServer(titles=frozenset(tmdb_ids), placeholders=frozenset(placeholders))


class TestADeadLibraryKeepsWatchesOfTitlesGoneFromTheServer:
    """A removed library's rows are swept, but a watch of a title that exists nowhere else as a real item
    stays: it may be an Agregarr placeholder now, and a forgotten watch has it recommended again (#226)."""

    def _two_in_a_dead_library(self, cache, sessions, user_id):
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1)], section="1")
        sync(cache, sessions, user_id, [watched("Dune", tmdb_id=2), watched("Alien", tmdb_id=3)], section="2")

    def _sweep(self, cache, sessions, user_id, on_server):
        with sessions() as session:
            dropped = cache.forget_dead_sections(session, user_id, {"1"}, on_server)
            session.commit()
        with sessions() as session:
            return dropped, {row.title for row in session.query(WatchedTitle).all()}

    def test_a_title_off_the_server_is_kept_and_one_with_a_live_copy_is_dropped(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._two_in_a_dead_library(cache, sessions, user_id)

        dropped, titles = self._sweep(cache, sessions, user_id, {MediaType.MOVIE: server_with(1, 2)})

        assert dropped == 1
        assert titles == {"Heat", "Alien"}

    def test_a_title_held_only_as_a_placeholder_is_kept(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._two_in_a_dead_library(cache, sessions, user_id)

        dropped, titles = self._sweep(cache, sessions, user_id, {MediaType.MOVIE: server_with(1, placeholders=(2,))})

        assert dropped == 0
        assert titles == {"Heat", "Dune", "Alien"}

    def test_a_transferred_row_is_kept_and_a_plex_recorded_one_is_dropped(self, sessions, user_id):
        """Copied history has no Plex record, so the normal sync cannot read it back from the live copy."""
        from datetime import UTC, datetime

        cache = WatchCache(sessions)
        self._two_in_a_dead_library(cache, sessions, user_id)
        with sessions() as session:
            session.query(WatchedTitle).filter_by(title="Dune").one().source_viewed_at = datetime.now(UTC)
            session.commit()

        dropped, titles = self._sweep(cache, sessions, user_id, {MediaType.MOVIE: server_with(1, 2, 3)})

        assert dropped == 1
        assert titles == {"Heat", "Dune"}

    def test_when_the_server_could_not_be_read_nothing_is_dropped(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._two_in_a_dead_library(cache, sessions, user_id)

        dropped, titles = self._sweep(cache, sessions, user_id, {MediaType.MOVIE: None})

        assert dropped == 0
        assert titles == {"Heat", "Dune", "Alien"}

    def test_a_media_type_with_no_answer_is_could_not_tell(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._two_in_a_dead_library(cache, sessions, user_id)

        dropped, _titles = self._sweep(cache, sessions, user_id, {MediaType.SHOW: server_with(2, 3)})

        assert dropped == 0

    def test_a_show_is_judged_against_the_shows_not_the_films(self, sessions, user_id):
        cache = WatchCache(sessions)
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1)], section="1")
        with sessions() as session:
            cache.sync_section(
                session,
                profile(),
                user_id,
                "2",
                MediaType.SHOW,
                lambda since: WatchedRead(items=[watched("Dune", tmdb_id=2)], covers_window=True),
            )
            session.commit()

        dropped, titles = self._sweep(
            cache, sessions, user_id, {MediaType.MOVIE: server_with(2), MediaType.SHOW: server_with(9)}
        )

        assert dropped == 0
        assert titles == {"Heat", "Dune"}

    def test_the_dead_librarys_cursor_still_goes(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._two_in_a_dead_library(cache, sessions, user_id)

        self._sweep(cache, sessions, user_id, {MediaType.MOVIE: server_with(1)})

        with sessions() as session:
            assert [state.section_key for state in session.query(WatchSyncState).all()] == ["1"]


class TestAWatchSurvivesTheTitleLeaving:
    """A deleted film's watch must outlive it (#226): Agregarr then adds a trailer for it, and a
    forgotten watch makes Shortlist recommend it again. Only a title still on the server as a real
    item can have been un-watched."""

    def _two_watched(self, cache, sessions, user_id):
        sync(cache, sessions, user_id, [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2)])

    def _titles(self, sessions):
        with sessions() as session:
            return {row.title for row in session.query(WatchedTitle).all()}

    def test_a_film_gone_from_the_server_keeps_its_watch(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._two_watched(cache, sessions, user_id)

        sync(
            cache,
            sessions,
            user_id,
            [watched("Heat", tmdb_id=1)],
            force_full=True,
            reconcile=True,
            on_server=server_with(1),
        )

        assert self._titles(sessions) == {"Heat", "Dune"}

    def test_a_title_there_only_as_a_placeholder_keeps_its_watch(self, sessions, user_id):
        """A title with no real copy, and a placeholder that is not this watch, is not on the server."""
        cache = WatchCache(sessions)
        self._two_watched(cache, sessions, user_id)

        sync(cache, sessions, user_id, [], force_full=True, reconcile=True, on_server=server_with())

        assert self._titles(sessions) == {"Heat", "Dune"}

    def test_an_un_watched_title_still_on_the_server_is_dropped(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._two_watched(cache, sessions, user_id)

        sync(
            cache,
            sessions,
            user_id,
            [watched("Heat", tmdb_id=1)],
            force_full=True,
            reconcile=True,
            on_server=server_with(1, 2),
        )

        assert self._titles(sessions) == {"Heat"}

    def test_a_re_added_title_under_a_new_rating_key_drops_the_old_row(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._two_watched(cache, sessions, user_id)
        re_added = watched("Dune", tmdb_id=2, rating_key=902)

        sync(
            cache,
            sessions,
            user_id,
            [watched("Heat", tmdb_id=1), re_added],
            force_full=True,
            reconcile=True,
            on_server=server_with(1, 2),
        )

        with sessions() as session:
            rows = session.query(WatchedTitle).filter(WatchedTitle.tmdb_id == 2).all()
        assert [row.rating_key for row in rows] == [902]

    def test_a_trailer_play_cached_on_a_placeholder_only_title_is_dropped(self, sessions, user_id):
        """The read drops a play of a placeholder on purpose, so a cached row under a placeholder's own
        rating key is a trailer play and is not a watch to keep."""
        cache = WatchCache(sessions)
        self._two_watched(cache, sessions, user_id)

        sync(
            cache,
            sessions,
            user_id,
            [],
            force_full=True,
            reconcile=True,
            on_server=server_with(placeholders=(1,)),
        )

        assert self._titles(sessions) == {"Dune"}

    def test_a_server_that_deletes_watched_films_costs_one_read_a_sync(self, sessions, user_id):
        """Rows the sync will keep are not deletions, so they must not trip the shrink guard into a
        second full read on every sync."""
        cache = WatchCache(sessions)
        sync(
            cache,
            sessions,
            user_id,
            [watched("Heat", tmdb_id=1), watched("Dune", tmdb_id=2), watched("Alien", tmdb_id=3)],
        )
        reads: list = []

        for _ in range(3):
            sync(
                cache,
                sessions,
                user_id,
                [watched("Heat", tmdb_id=1)],
                force_full=True,
                reconcile=True,
                capture=reads,
                on_server=server_with(1),
            )

        assert len(reads) == 3
        assert self._titles(sessions) == {"Heat", "Dune", "Alien"}

    def test_an_unreadable_index_deletes_nothing(self, sessions, user_id):
        cache = WatchCache(sessions)
        self._two_watched(cache, sessions, user_id)

        sync(cache, sessions, user_id, [], force_full=True, reconcile=True, on_server=None)

        assert self._titles(sessions) == {"Heat", "Dune"}

    def test_the_window_pass_keeps_a_gone_title_and_drops_one_still_there(self, sessions, user_id):
        cache = WatchCache(sessions)
        library = [watched("Heat", tmdb_id=1, days_ago=2), watched("Dune", tmdb_id=2, days_ago=2)]
        sync_pms(cache, sessions, user_id, library)

        sync_pms(cache, sessions, user_id, [], on_server=server_with(2))

        assert self._titles(sessions) == {"Heat"}

    def test_the_window_pass_deletes_nothing_when_the_index_is_unreadable(self, sessions, user_id):
        cache = WatchCache(sessions)
        sync_pms(cache, sessions, user_id, [watched("Heat", tmdb_id=1, days_ago=2)])

        sync_pms(cache, sessions, user_id, [], on_server=None)

        assert self._titles(sessions) == {"Heat"}

    def test_a_confirming_read_is_judged_by_what_it_would_delete(self, sessions, user_id):
        """Three of four cached watches un-watched while ten new ones arrived: the second read is
        LONGER than the cache, yet it agrees the three are gone. Judged by its length it was refused,
        which cost an extra read and logged a warning about a mass un-watch that never happened."""
        cache = WatchCache(sessions)
        cached = [watched(t, tmdb_id=i) for i, t in enumerate(["Heat", "Dune", "Alien", "Solaris"], start=1)]
        sync(cache, sessions, user_id, cached)
        now_watched = [cached[3], *[watched(f"New{n}", tmdb_id=100 + n) for n in range(10)]]
        reads: list = []
        messages: list[str] = []
        sink = logger.add(lambda m: messages.append(str(m)), level="WARNING")
        try:
            sync(
                cache,
                sessions,
                user_id,
                now_watched,
                force_full=True,
                reconcile=True,
                capture=reads,
                on_server=server_with(1, 2, 3, 4),
            )
        finally:
            logger.remove(sink)

        assert len(reads) <= 2
        assert not [m for m in messages if "keeping them" in m]
        with sessions() as session:
            titles = {r.title for r in session.query(WatchedTitle).all()}
        assert titles == {"Solaris", *[f"New{n}" for n in range(10)]}
