"""The engine against the fake PMS, plex.tv and TMDB: clearing up orphaned, stranded and pre-upgrade rows.

Rosters leave out accounts with a restriction profile, as ``context_builder.enabled_profiles`` does (see #76).
"""

from __future__ import annotations

import copy

from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    RowSpec,
    UserProfile,
    UserType,
)
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.delivery import row_marker
from tests.fakes.fake_plex import (
    FakeCollection,
)
from tests.integration.engine.engine_vs_fake_support import (
    EngineConfig,
    clients,
    collection_id_from_hub,
    engine_ctx,
    roster,
)
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


def test_engine_run_deletes_a_genuine_unlabelled_orphan_end_to_end(fakes):
    """Plants a real interrupted-run orphan on the fake PMS and sweeps it through the REAL pipeline.

    The decision logic in `sweep_broken_rows` is well covered against MagicMocks, and
    `confirm_unlabelled` is covered against the fake server — but nothing joined the two: no test
    planted a genuine orphan and ran the pipeline over it. That gap matters here more than anywhere
    else in the engine, because this is its one irreversible write, and because the shape it depends
    on is a real-PMS quirk a mock cannot reproduce: the collections LISTING carries no `<Label>`
    children (recorded in `pms_collections_listing.json`), so in the sweep `collection.labels` is populated
    only by plexapi silently re-reading each collection. This is the only place that re-read, the
    `confirm_unlabelled` second read, the wall-clock gap between the two, and the aggregate guard all
    run together against the shape Plex actually serves.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)

    # What a run that died between `create()` and the label write leaves behind: our invisible title
    # marker, and no label at all. With no label, NO `label!=` share filter can hide it, so every
    # account on the server sees it — which is why this is the one thing the sweep deletes.
    orphan_key = 9200
    movies_section = state.default_section("movie")
    orphan_title = "✨ Movies Picked for You" + row_marker(202)
    state.collections[orphan_key] = FakeCollection(
        rating_key=orphan_key,
        title=orphan_title,
        section_id=movies_section.key,
        labels=[],
    )

    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(
            row_size=12,
            min_history=5,
            candidates_pre_rank=40,
            max_seeds=12,
            rows=[RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=12)],
            rows_defined=True,
        ),
    )
    users = roster(plextv)

    report = engine_run(ctx, users)

    assert report.ok, [(u.username, u.error) for u in report.users]
    assert orphan_key not in state.collections, "the leaking orphan survived a full run"
    assert any(orphan_title in titles for titles in report.swept_rows.values()), (
        "the orphan was removed but the run did not report it"
    )


def test_a_run_heals_the_leaking_rows_a_previous_version_left_behind(fakes):
    """The upgrade path, reproduced from the live failure (a large production server, 2026-07-12).

    The shipped version delivered every pick into the movie library regardless of type, so a TV
    watcher's row was a movie-library collection full of shows. Plex fixes a collection's subtype
    at creation and never revises it, so such a row is matched by neither `filterMovies` nor
    `filterTelevision` — its `label!=` exclude does nothing and EVERY user can see it. A check of the
    filters passes the whole time, because the excludes really are on the filters.

    Upgrading must therefore not merely stop creating these rows: it must destroy the ones
    already on the server. Patching the contents in place is not enough — the subtype is sticky.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    users = roster(plextv)

    # The broken state the old code produced: show-subtype collections sitting in the MOVIE
    # library, promoted onto everyone's Home, with the excludes correctly in place on plex.tv.
    #
    # Both users are seeded because the two healing paths are DIFFERENT code:
    #   mike  — watches only TV, so he has no movie picks: his mistyped row must be PRUNED.
    #   sarah — watches both, so she HAS movie picks: delivery finds her mistyped movie row and
    #           must delete and RECREATE it. Merely swapping its contents leaves the sticky show
    #           subtype behind and the row goes on leaking — which is the whole trap.
    broken = {}
    for rating_key, username, items in ((99001, "mike", [301, 302, 303]), (99002, "sarah", [304, 305, 306])):
        collection = FakeCollection(
            rating_key=rating_key,
            title="✨ Picked for You",
            section_id=state.section_id,  # movie library...
            subtype="show",  # ...holding shows. Unhidable.
            labels=[f"Shortlist_{username}"],
            item_keys=items,
            mode=0,
            promoted_own_home=True,
            promoted_shared_home=True,
        )
        state.collections[rating_key] = collection
        broken[username] = collection

    for user in state.users.values():
        excludes = ",".join(sorted(f"Shortlist_{u.username.lower()}" for u in state.users.values() if u is not user))
        user.filters["filterMovies"] = f"label!={excludes}"
        user.filters["filterTelevision"] = f"label!={excludes}"

    # Sanity: these really are leaks today — jess sees both rows despite excluding both labels.
    for collection in broken.values():
        assert not state.filterable(collection)
    before = {collection_id_from_hub(h) for h in plex.user_hubs("server-203")}
    assert {c.rating_key for c in broken.values()} <= before, "the fixture does not reproduce the leak it claims to"

    report = engine_run(ctx, users)
    assert report.ok, [(u.username, u.error) for u in report.users]

    for username, collection in broken.items():
        assert collection.rating_key not in state.collections, f"{username}'s leaking row survived the upgrade run"
    for collection in state.collections.values():
        assert state.filterable(collection), f"{collection.title!r} is still unhidable after the run"
    # sarah still has her movie row — it was rebuilt, not merely removed.
    assert state.section_id in {state.collections[k].section_id for k in plex.owned_collections()["sarah"].rating_keys}

    # And now nobody sees anyone else's row.
    owned = plex.owned_collections()
    for account_id, slug in ((201, "sarah"), (202, "mike"), (203, "jess")):
        visible = {collection_id_from_hub(h) for h in plex.user_hubs(f"server-{account_id}")}
        foreign = {key for other, row in owned.items() if other != slug for key in row.rating_keys}
        assert not (foreign & visible), f"{slug} can still see another user's row"


def test_a_stranded_row_is_removed_even_from_a_user_who_produces_no_picks(fakes):
    """The user least likely to produce picks is the one most likely to be holding a leak.

    On the upgrade night, a TV-only watcher is exactly who has a show-collection stranded in the
    movie library. If their recommendations also come up empty (TMDB quota, an outage, a library
    they've watched dry), an engine that skips delivery for "no picks" never removes that row —
    and it is visible to every user on the server for as long as it exists. The cleanup sweep has
    to run for every user on every run, picks or no picks.
    """
    state, pms_url, tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)

    stranded = FakeCollection(
        rating_key=99003,
        title="✨ Picked for You",
        section_id=state.section_id,  # movie library...
        subtype="show",  # ...full of shows: no share filter can touch it
        labels=["Shortlist_mike"],
        item_keys=[301, 302, 303],
        mode=0,
        promoted_own_home=True,
        promoted_shared_home=True,
    )
    state.collections[stranded.rating_key] = stranded
    state.users[201].filters["filterMovies"] = "label!=Shortlist_mike"
    state.users[201].filters["filterTelevision"] = "label!=Shortlist_mike"
    assert stranded.rating_key in {collection_id_from_hub(h) for h in plex.user_hubs("server-201")}

    # mike watches only TV, so a TV outage leaves him with nothing to recommend at all.
    tmdb_app.state.tv_status = "empty"

    report = engine_run(ctx, [mike])

    assert report.users[0].picks == [], "this test is meaningless unless mike produces no picks"
    assert stranded.rating_key not in state.collections, "a leaking row survived a run that produced no picks"
    assert report.users[0].diff.deleted == ["✨ Picked for You"]  # and the audit trail says so
    assert stranded.rating_key not in {collection_id_from_hub(h) for h in plex.user_hubs("server-201")}


def test_a_stranded_row_is_removed_even_when_tmdb_errors_out(fakes):
    """The failure mode that actually happens: TMDB 429s, and the whole user RAISES.

    The polite outage (200 with no results) leaves the user with an empty pick list. A 429 or a
    5xx does not — it propagates out of TmdbClient and aborts that user's run. If the cleanup of
    an unhidable row sits downstream of the recommendation work, a rate limit is enough to keep a
    row visible to every user on the server for another night. So the sweep runs FIRST, before
    anything that can fail, and this test pins that ordering.
    """
    state, pms_url, tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)

    stranded = FakeCollection(
        rating_key=99004,
        title="✨ Picked for You",
        section_id=state.section_id,  # movie library...
        subtype="show",  # ...full of shows: unhidable
        labels=["Shortlist_mike"],
        item_keys=[301, 302, 303],
        mode=0,
        promoted_own_home=True,
        promoted_shared_home=True,
    )
    state.collections[stranded.rating_key] = stranded
    state.users[201].filters["filterMovies"] = "label!=Shortlist_mike"
    state.users[201].filters["filterTelevision"] = "label!=Shortlist_mike"
    assert stranded.rating_key in {collection_id_from_hub(h) for h in plex.user_hubs("server-201")}

    tmdb_app.state.tv_status = 429  # mike watches only TV, so every one of his lookups blows up

    report = engine_run(ctx, [mike])

    assert report.users[0].status == "error", "this test is meaningless unless mike's run fails"
    assert "429" in report.users[0].error
    assert stranded.rating_key not in state.collections, "a leaking row survived because TMDB was rate-limited"
    assert report.users[0].diff.deleted == ["✨ Picked for You"]  # audited even though the run failed
    assert stranded.rating_key not in {collection_id_from_hub(h) for h in plex.user_hubs("server-201")}


def test_a_leaking_row_is_swept_even_when_its_owner_is_not_in_the_run(fakes):
    """Whether a row can be hidden has nothing to do with whether its owner runs tonight.

    Disabling or pausing a user does not delete their collection — it only stops us rebuilding
    it. So a sweep scoped to the run's user list would let one click of "pause" (or `paused_all`,
    which makes the user list empty) turn a live leak into a permanent one, silently, with every
    run reporting green. The sweep is driven by the SERVER, not by tonight's roster.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )

    stranded = FakeCollection(
        rating_key=99005,
        title="✨ Picked for You",
        section_id=state.section_id,  # movie library...
        subtype="show",  # ...full of shows: unhidable
        labels=["Shortlist_mike"],
        item_keys=[301, 302, 303],
        mode=0,
        promoted_own_home=True,
        promoted_shared_home=True,
    )
    state.collections[stranded.rating_key] = stranded
    state.users[201].filters["filterMovies"] = "label!=Shortlist_mike"
    state.users[201].filters["filterTelevision"] = "label!=Shortlist_mike"
    assert stranded.rating_key in {collection_id_from_hub(h) for h in plex.user_hubs("server-201")}

    # mike is paused/disabled tonight: he is not in the user list at all.
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    report = engine_run(ctx, [sarah])

    assert report.ok
    assert stranded.rating_key not in state.collections, "a paused user's leaking row survived the run"
    assert report.swept_rows == {"mike": ["✨ Picked for You"]}  # audited under the slug that owned it
    assert stranded.rating_key not in {collection_id_from_hub(h) for h in plex.user_hubs("server-201")}


def test_the_sweep_runs_even_when_every_user_is_paused(fakes):
    """`paused_all` makes the user list empty. A leak must still be cleaned up."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(),
    )
    stranded = FakeCollection(
        rating_key=99006,
        title="✨ Picked for You",
        section_id=state.section_id,
        subtype="show",
        labels=["Shortlist_mike"],
        item_keys=[301, 302],
        promoted_shared_home=True,
    )
    state.collections[stranded.rating_key] = stranded

    report = engine_run(ctx, [])  # nobody to process

    assert report.ok
    assert report.swept_rows == {"mike": ["✨ Picked for You"]}
    assert stranded.rating_key not in state.collections


def test_a_dry_run_reports_the_sweep_without_touching_the_server(fakes):
    """The preview an owner reads before authorising a destructive change must be exact — and
    must change nothing."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)

    def ctx_for(*, name: str, size: int, dry_run: bool) -> EngineContext:
        return engine_ctx(
            state,
            plex,
            plextv,
            EngineConfig(
                row_size=size,
                min_history=5,
                candidates_pre_rank=40,
                max_seeds=12,
                rows=[RowSpec(slug="picked", name_template=name, size=size)],
                rows_defined=True,
                dry_run=dry_run,
            ),
        )

    # A healthy row for the dry run to have something to retitle and refill.
    assert engine_run(ctx_for(name="✨ {library_name} Picked for You", size=12, dry_run=False), [sarah]).ok
    stranded = FakeCollection(
        rating_key=99007,
        title="✨ Picked for You",
        section_id=state.section_id,
        subtype="show",
        labels=["Shortlist_sarah"],
        item_keys=[301, 302],
        promoted_shared_home=True,
    )
    state.collections[stranded.rating_key] = stranded
    before = copy.deepcopy(state.collections)
    assert len(before) > 1, "there is no healthy row to leave alone"
    filters_before = {user.id: dict(user.filters) for user in state.users.values()}

    report = engine_run(ctx_for(name="Renamed for {library_name}", size=6, dry_run=True), [sarah])

    assert report.ok
    # Reported exactly once — a preview that double-counts tells the owner twice as many of their
    # rows would be destroyed as actually would be.
    assert report.swept_rows == {"sarah": ["✨ Picked for You"]}
    assert report.users[0].diff.deleted == ["✨ Picked for You"]
    assert state.collections == before, "a dry run changed a collection"
    assert {user.id: dict(user.filters) for user in state.users.values()} == filters_before


def test_a_sweep_that_fails_part_way_aborts_the_run_and_still_audits_what_it_deleted(fakes):
    """Fail closed, and never lose the record of a destructive write.

    The sweep deletes as it walks. If the PMS times out on the second of three deletions, the
    first one has already happened — so the run must (a) refuse to write anything further, since
    we can no longer prove the server has no unhidable rows, and (b) still report the row it did
    delete. Deleting someone's row and then losing the record of it because the next call failed
    would make "whose row did you delete at 03:31" unanswerable (plex-safety rule 10).
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5),
    )
    for rating_key, slug, section_id in ((99008, "mike", state.section_id), (99009, "sarah", state.section_id)):
        state.collections[rating_key] = FakeCollection(
            rating_key=rating_key,
            title=f"Row for {slug}",
            section_id=section_id,
            subtype="show",  # unhidable
            labels=[f"Shortlist_{slug}"],
            item_keys=[301, 302],
            promoted_shared_home=True,
        )

    # The PMS dies after the first deletion — the shape of a timeout mid-sweep.
    real_delete = plex.delete_owned_collection
    calls = {"n": 0}

    def flaky_delete(collection):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("PMS timed out")
        return real_delete(collection)

    plex.delete_owned_collection = flaky_delete
    filters_before = {user.id: dict(user.filters) for user in state.users.values()}

    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    report = engine_run(ctx, [sarah])

    assert not report.ok
    assert "PMS timed out" in report.error
    assert report.users == [], "no user may be processed once we cannot prove the server is clean"

    # The one row that WAS deleted is still audited.
    swept = [title for titles in report.swept_rows.values() for title in titles]
    assert len(swept) == 1, f"the deletion that happened was not recorded: {report.swept_rows}"
    assert len(state.collections) == 1  # one deleted, one still there

    # And nothing else was touched: no filters rewritten, no rows built.
    assert {user.id: dict(user.filters) for user in state.users.values()} == filters_before


def test_migration_night_rebuilds_every_shared_row_in_one_run(fakes):
    """Upgrade night on a server whose rows were all created before the marker existed.

    Every one of them shares a collection tag with every other row in its library, so each holds
    the union of everyone's picks. All of them have to be rebuilt — and the rebuilds happen one
    user at a time, so a rebuild for one user must not leave another user's row broken. (The fake
    assumes the destructive reading of Plex's tag model: deleting one same-titled collection strips
    those items from its siblings. If the code is right under that, it is right either way.)
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
        known_slugs={201: "sarah", 202: "mike", 203: "jess"},
    )
    users = roster(plextv)

    # The legacy state: every user's row titled the same, in the same library, sharing one tag.
    legacy = {}
    for rating_key, (slug, items) in enumerate(
        {"sarah": [101, 102], "mike": [103, 104], "jess": [105]}.items(), start=98000
    ):
        collection = FakeCollection(
            rating_key=rating_key,
            title="✨ Picked for You",  # identical for everyone: ONE tag
            section_id=state.section_id,
            subtype="movie",
            labels=[f"Shortlist_{slug}"],
            item_keys=items,
            mode=0,
            promoted_own_home=True,
            promoted_shared_home=True,
        )
        state.collections[rating_key] = collection
        legacy[slug] = collection

    # Today they all show the same thing — the union.
    assert len(state.members(legacy["sarah"])) == 5

    report = engine_run(ctx, users)
    assert report.ok, [(u.username, u.error) for u in report.users]

    # Every legacy row is gone, and its destruction is on the record (rule 10).
    for slug, collection in legacy.items():
        assert collection.rating_key not in state.collections, f"{slug}'s shared row survived"
    by_slug = {u.slug: u for u in report.users}
    for slug in ("sarah", "mike", "jess"):
        assert "✨ Picked for You" in (by_slug[slug].diff.deleted or []), f"{slug}'s destroyed row was not recorded"

    # And every rebuilt row holds only its owner's picks.
    owned = plex.owned_collections()
    for user_report in report.users:
        expected = {p.title for p in user_report.picks}
        got: set[str] = set()
        for rating_key in owned[user_report.slug].rating_keys:
            collection = state.collections[rating_key]
            got |= {state.item(k).title for k in state.members(collection) if state.item(k)}
        assert got == expected, f"{user_report.slug}: {sorted(got - expected)} belong to someone else"
