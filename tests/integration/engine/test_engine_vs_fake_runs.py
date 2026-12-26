"""The engine against the fake PMS, plex.tv and TMDB: whole runs over libraries, rows, audiences and cold starts.

Rosters leave out accounts with a restriction profile, as ``context_builder.enabled_profiles`` does (see #76).
"""

from __future__ import annotations

from dataclasses import replace

import httpx

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    MediaType,
    RowSpec,
    UserProfile,
    UserType,
)
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.delivery import row_marker, strip_marker
from shortlist.engine.watching.history import ShareTokenWatchSource
from tests.fakes.fake_plex import (
    FakeCollection,
    FakePlexState,
    FakeSection,
    movie_title,
    show_title,
)
from tests.integration.engine.engine_vs_fake_support import (
    EngineConfig,
    _run,
    clients,
    collection_id_from_hub,
    engine_ctx,
    roster,
)
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


def test_engine_run_end_to_end(fakes):
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    assert plex.machine_id == state.machine_id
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
    users = roster(plextv, home_as=UserType.MANAGED)
    assert [u.username for u in users] == ["sarah", "mike", "jess"]

    report = engine_run(ctx, users)

    assert report.ok, [(u.username, u.error) for u in report.users]

    # Provenance survives the whole pipeline — candidate source -> ranking -> curator -> Pick.
    # Asserted here rather than in a unit test because every link in that chain is real: the actual
    # TmdbClient calling the actual /recommendations and /similar endpoints, then the actual ranking.
    delivered = [p for u in report.users for p in u.picks]
    assert delivered, "nothing was delivered, so provenance proves nothing"
    for pick in delivered:
        assert pick.sources, f"{pick.title} reached the row with no record of what suggested it"
        assert 0 < pick.affinity <= 1.0, f"{pick.title} has a nonsense affinity {pick.affinity}"
    seeded = [p for p in delivered if "tmdb_similar" in p.sources]
    assert seeded, "the TMDB source produced nothing, so affinity was never exercised"
    assert any(p.affinity < 1.0 for p in seeded), (
        "every TMDB pick scored a perfect 1.0 — position is being discarded again, which is the "
        "exact bug that filled a medical-drama row with fantasy"
    )
    by_slug = {u.slug: u for u in report.users}
    assert by_slug["sarah"].status == "ok"
    assert by_slug["mike"].status == "ok"
    assert by_slug["jess"].status == "cold_start"  # no watch history seeded for jess

    # Every user's rows, found by title-cased label. A user gets one collection per library they
    # have picks in — never one collection holding both types, which no share filter can hide.
    owned = plex.owned_collections()
    assert {slug: row.label for slug, row in owned.items()} == {
        "sarah": "Shortlist_sarah",
        "mike": "Shortlist_mike",
        "jess": "Shortlist_jess",
    }
    rows_by_library = {
        slug: sorted(state.collections[key].section_id for key in row.rating_keys) for slug, row in owned.items()
    }
    assert rows_by_library == {
        "sarah": [state.section_id, state.show_section_id],  # watched both -> a row in each
        "mike": [state.show_section_id],  # watched only TV -> only a TV row
        # Cold start draws from EVERY library, so a thin-history TV watcher gets shows rather
        # than a row of films they never asked for.
        "jess": [state.section_id, state.show_section_id],
    }
    for slug, row in owned.items():
        for rating_key in row.rating_keys:
            collection = state.collections[rating_key]
            assert collection.item_keys, slug
            assert collection.mode == 0  # hidden from library browsing
            # Plex splits Home by OWNER vs everyone-else, not by Home-membership: `promotedToOwnHome`
            # "applies to the server owner", `promotedToSharedHome` "applies to all shared users,
            # including managed users" — https://support.plex.tv/articles/manage-recommendations/.
            # Nobody here is the owner, so shared AND managed both get shared-home.
            assert collection.promoted_shared_home and not collection.promoted_own_home, (
                f"{slug}: shared and managed users get shared home only"
            )
            # Every item matches the library the collection lives in, so a `label!=` exclude can
            # actually match it. A mixed-type collection is unfilterable and leaks to everyone.
            assert state.filterable(collection), f"{slug}: row in section {collection.section_id} is unfilterable"

    # Filters merged on the fake plex.tv: every user excludes the OTHER two users' stored labels.
    remote = {u.id: u for u in plextv.list_users()}
    # ONE `label!=` clause holding exactly the other two labels. Their order inside the clause is
    # whichever order they were merged in — each first row is merged as its person finishes — and Plex
    # does not care about it.
    expected = {
        201: {"Shortlist_jess", "Shortlist_mike"},
        202: {"Shortlist_jess", "Shortlist_sarah"},
        203: {"Shortlist_mike", "Shortlist_sarah"},
    }
    for account_id, labels in expected.items():
        for field_name in ("filterMovies", "filterTelevision"):
            clause = remote[account_id].filters[field_name]
            assert clause.startswith("label!=") and "&" not in clause and "|" not in clause, clause
            assert set(clause.removeprefix("label!=").split(",")) == labels, clause
    first_run_filters = {account_id: dict(remote[account_id].filters) for account_id in expected}

    # Snapshots captured the PRE-merge filters (all empty at seed time).
    for account_id in (201, 202, 203):
        snapshot = ctx.snapshots.get(account_id)
        assert snapshot is not None
        assert snapshot.filters["filterMovies"] == ""

    # The owner's Home carries only the owner's own rows, and nobody in this roster is the owner.
    # `promotedToOwnHome` "applies to the server owner"; shared AND managed users are both covered by
    # `promotedToSharedHome` (https://support.plex.tv/articles/manage-recommendations/), so a managed user's
    # row belongs on THEIR Home. Anything else here is a leak of someone's row onto the owner's Home.
    other_ids = {key for row in owned.values() for key in row.rating_keys}
    r = httpx.get(f"{pms_url}/hubs", headers={"X-Plex-Token": state.owner_token, "Accept": "application/json"})
    owner_hub_ids = {collection_id_from_hub(h) for h in r.json()["MediaContainer"]["Hub"]}
    assert not (other_ids & owner_hub_ids), "nobody else's row may appear on the owner's Home"

    # Jess /hubs (switch -> resources -> server token) shows its own row and NONE of the others'
    # — including sarah's TV row, which lives in a different library than her movie row.
    jess_token = plextv.home_user_server_token(203)
    assert jess_token == "server-203"
    jess_hub_ids = {collection_id_from_hub(h) for h in plex.user_hubs(jess_token)}
    assert set(owned["jess"].rating_keys) <= jess_hub_ids
    foreign = set(owned["sarah"].rating_keys) | set(owned["mike"].rating_keys)
    assert not (foreign & jess_hub_ids), "another user's row is visible to jess"

    # Second run is a steady-state no-op: same rows, zero filter writes, update path exercised
    # (sortUpdate + moveItem run against the existing collections instead of createCollection).
    report2 = engine_run(ctx, users)
    assert report2.ok
    assert all(not u.privacy_synced for u in report2.users)
    assert len(state.collections) == len(other_ids)  # no duplicate rows created on a re-run
    for account_id, filters in first_run_filters.items():
        assert dict(state.users[account_id].filters) == filters, "a re-run rewrote a filter that was already right"


def _add_4k_movie_library(state: FakePlexState) -> FakeSection:
    """Mirror the movie catalog into a second movie library: "4K Movies", key 3.

    Same titles, same TMDB ids, DIFFERENT ratingKeys — which is the entire point. A Plex collection
    can only hold items from its own library, so a row built in "4K Movies" out of the "Movies"
    library's ratingKeys is not a cosmetic mistake: it is a collection of items that library does
    not contain.
    """
    section = state.add_section(key=3, kind="movie", title="4K Movies")
    for movie in state.default_section("movie").items.values():
        section.items[movie.rating_key + 400] = replace(movie, rating_key=movie.rating_key + 400)
    return section


def test_a_row_builds_in_every_movie_library_with_that_librarys_own_rating_keys(fakes):
    """ "Movies" + "4K Movies": the very common layout that hid two live bugs.

    An unpinned row targets EVERY library of its type, so a user with movie picks gets a collection
    in both movie libraries. Two things have to hold, and neither can be observed on a server with
    one library per type:

    * Each collection holds its OWN library's ratingKeys for the same picks — the other library's
      keys name items this library does not have.
    * BOTH collections are promoted. `promote()` is the only call that guarantees a collection is
      hidden from the library's normal browse view (`modeUpdate(mode="hide")`; the hide at creation is
      best-effort, and only for new rows), so a row promoted in only the lowest-keyed library sits
      browse-visible to every user in whatever other library it landed in — a leak that the `label!=`
      excludes, which govern browse, do nothing about while the mode is still "library default".
    """
    state, pms_url, _tmdb_app = fakes
    movies_4k = _add_4k_movie_library(state)
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    users = roster(plextv)

    report = engine_run(ctx, users)
    assert report.ok, [(u.username, u.error) for u in report.users]

    # sarah watches films, so she has a row in EVERY movie library — plus her TV row.
    owned = plex.owned_collections()
    rows_by_library: dict[int, FakeCollection] = {}
    for rating_key in owned["sarah"].rating_keys:
        collection = state.collections[rating_key]
        assert collection.section_id not in rows_by_library, "two rows for one user in one library"
        rows_by_library[collection.section_id] = collection
    assert sorted(rows_by_library) == [state.section_id, state.show_section_id, movies_4k.key]

    movies_row = rows_by_library[state.section_id]
    movies_4k_row = rows_by_library[movies_4k.key]

    # Each collection holds only items its own library actually has...
    for section_id, row in ((state.section_id, movies_row), (movies_4k.key, movies_4k_row)):
        assert row.item_keys, f"section {section_id}: the row is empty"
        assert set(row.item_keys) <= set(state.items_in(section_id)), (
            f"section {section_id}: the row holds ratingKeys from another library"
        )
    # ...and they are DIFFERENT keys for the SAME films: the picks were remapped per library, not
    # copied. Identical key sets would mean one library's keys were written into both collections.
    assert not set(movies_row.item_keys) & set(movies_4k_row.item_keys)
    assert {state.item(k).title for k in movies_row.item_keys} == {state.item(k).title for k in movies_4k_row.item_keys}

    # BOTH are promoted: hidden from library browse (mode 0) and on shared Home.
    for section_id, row in rows_by_library.items():
        assert row.mode == 0, f"the row in section {section_id} is still visible in library browse"
        assert row.promoted_shared_home and not row.promoted_own_home, (
            f"the row in section {section_id} was not promoted"
        )
        assert state.filterable(row)

    # And the excludes hide every one of them from everyone else — through jess's own eyes.
    for account_id in (202, 203):
        assert "Shortlist_sarah" in state.users[account_id].filters["filterMovies"]
        visible = {collection_id_from_hub(h) for h in plex.user_hubs(f"server-{account_id}")}
        assert not (set(owned["sarah"].rating_keys) & visible), f"account {account_id} sees sarah's row"


def test_two_per_person_rows_share_one_label_and_are_both_hidden(fakes):
    """Multiple per-person rows: each is its own collection (told apart by title) but they all
    carry the user's single label, so one `label!=` exclude on everyone else hides the whole set —
    and every row is promoted and filterable. This is the core of the collections feature."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(
            row_size=12,
            min_history=5,
            candidates_pre_rank=40,
            max_seeds=12,
            rows=[
                RowSpec(slug="picked", name_template="", size=12),
                RowSpec(slug="gems", name_template="Hidden Gems", size=8),
            ],
        ),
    )
    users = roster(plextv)

    report = engine_run(ctx, users)
    assert report.ok, [(u.username, u.error) for u in report.users]

    owned = plex.owned_collections()
    assert owned["sarah"].label == "Shortlist_sarah"  # one label for all of a user's rows
    sarah_titles = {strip_marker(state.collections[k].title) for k in owned["sarah"].rating_keys}
    # Sarah watched movies AND shows, so each of her two rows lands in both libraries. The default
    # 'picked' row renders {library_name} per library, so its title differs (Movies vs TV Shows).
    assert sarah_titles == {"✨ Movies Picked for You", "✨ TV Shows Picked for You", "Hidden Gems"}
    assert len(owned["sarah"].rating_keys) == 4  # 2 rows x 2 libraries
    for rating_key in owned["sarah"].rating_keys:
        collection = state.collections[rating_key]
        assert collection.item_keys
        # Friends' rows show on Friends' Home, not the owner's Home
        assert collection.promoted_shared_home and not collection.promoted_own_home
        assert state.filterable(collection)

    # One exclude of the single label hides all of sarah's rows from mike (and vice-versa).
    remote = {u.id: u for u in plextv.list_users()}
    assert "Shortlist_sarah" in remote[202].filters["filterMovies"]
    assert "Shortlist_mike" in remote[201].filters["filterMovies"]


def test_the_owners_own_row_is_built_from_their_history_and_hidden_from_everyone_else(fakes):
    """The server owner as a row-owning user (issue #1 — plex.tv's user list never returns them).

    Two things have to hold at once, and only one of them is about the owner's own account:
      * their row is built from THEIR watch history — which PMS files under a local account id, not
        the plex.tv id every other user is found by;
      * every other account excludes the owner's label, exactly like any other user's row. The owner
        is the one account Plex cannot restrict, so nothing is written to their own filter — that
        skip must not be mistaken for "this row needs no hiding".
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    owner = UserProfile(
        username=state.owner_username,
        plex_account_id=state.owner_account_id,
        user_type=UserType.OWNER,
    )
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)

    report = engine_run(ctx, [owner, sarah])

    assert report.ok, [(u.username, u.error) for u in report.users]
    by_slug = {u.slug: u for u in report.users}
    # Their seeded history was found: a cold start here would mean we asked PMS for the wrong id and
    # got an empty list back, which looks like a working row but is really the popular-titles row.
    assert by_slug["steve"].status == "ok"

    owned = plex.owned_collections()
    assert owned["steve"].label == "Shortlist_steve"
    for rating_key in owned["steve"].rating_keys:
        collection = state.collections[rating_key]
        assert collection.item_keys
        assert collection.promoted_own_home  # it does reach the owner's own Home
        assert not collection.promoted_shared_home, "the owner's row must not reach friends' Home"
        assert state.filterable(collection)

    response = httpx.get(f"{pms_url}/hubs", headers={"X-Plex-Token": state.owner_token, "Accept": "application/json"})
    owner_hub_ids = {collection_id_from_hub(h) for h in response.json()["MediaContainer"]["Hub"]}
    assert set(owned["steve"].rating_keys) <= owner_hub_ids, "the owner's own rows should appear on their Home"
    assert not set(owned["sarah"].rating_keys) & owner_hub_ids, "sarah's row may not appear on the owner's Home"

    # The load-bearing half: everyone else's share filter hides it, in BOTH media types.
    remote = {u.id: u for u in plextv.list_users()}
    assert state.owner_account_id not in remote  # plex.tv genuinely never lists the owner
    for account_id in (201, 202, 203):
        for field_name in ("filterMovies", "filterTelevision"):
            assert "Shortlist_steve" in remote[account_id].filters[field_name], (
                f"account {account_id} can see the owner's row in {field_name}"
            )
    # And nothing was written to the OWNER's own share (rule 5 — Plex cannot restrict them). The
    # fake 404s a filter write for an account it does not know, and the owner is not one of its
    # users, so an attempt to restrict them would have failed the run rather than passing quietly.
    assert state.owner_account_id not in state.users
    assert report.error is None


def test_the_owners_history_is_never_confused_with_a_shared_users(fakes):
    """Each person's watched set is read AS them, so two people never get each other's picks.

    The owner reads with the admin token (they own the server, not shared to it), and their watched
    state is filed under a LOCAL PMS account id — not their plex.tv one. Sarah reads with the per-user
    server token plex.tv minted for her share. Route either token to the wrong account and the owner's
    row becomes someone else's picks."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    source = ShareTokenWatchSource(plex, plextv, owner_token=state.owner_token)

    owner_items = source.fetch(
        UserProfile(username=state.owner_username, plex_account_id=state.owner_account_id, user_type=UserType.OWNER),
    )
    sarah_items = source.fetch(
        UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED),
    )

    # The seeded watched sets (`seed_state`): exact, so an empty read or another person's fails.
    assert {i.title for i in owner_items} == {movie_title(n) for n in range(9, 17)} | {
        show_title(n) for n in range(13, 17)
    }
    assert {i.title for i in sarah_items} == {movie_title(n) for n in range(1, 9)} | {
        show_title(n) for n in range(1, 5)
    }


def test_a_per_person_row_only_builds_for_its_audience(fakes):
    """A per-person row restricted to a subset is built ONLY for those people; others get no such
    row (and privacy is untouched — it's just not created for them)."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    _ctx, _users, report = _run(
        state,
        plex,
        plextv,
        [
            RowSpec(slug="picked", name_template="", size=12),
            RowSpec(slug="gems", name_template="Hidden Gems", size=8, audience={201}),  # sarah only
        ],
    )
    assert report.ok, [(u.username, u.error) for u in report.users]

    owned = plex.owned_collections()
    sarah_titles = {strip_marker(state.collections[k].title) for k in owned["sarah"].rating_keys}
    mike_titles = {strip_marker(state.collections[k].title) for k in owned["mike"].rating_keys}
    assert "Hidden Gems" in sarah_titles  # sarah is in the audience
    assert "Hidden Gems" not in mike_titles  # mike is not -> no such row was built for him
    # mike watched only shows, so his default row lands in TV Shows -> the library-named title.
    assert "✨ TV Shows Picked for You" in mike_titles  # the everyone row is still his


def test_a_bad_night_upstream_does_not_destroy_an_established_row(fakes):
    """One library going quiet must not delete the row in it.

    TMDB turns a 404 into an empty result rather than an error, so a single removed/unknown TV id
    can leave a user with zero show candidates for a night. Their TV row still holds its items and
    its `shortlist_<slug>` label, so every other user's `label!=` exclude still hides it — it is
    stale, not leaking. Deleting it would mean an upstream hiccup silently destroys a working row
    (and Plex would hand the rebuilt one a new id, so it would vanish and reappear on Home).
    """
    state, pms_url, tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    tmdb = TmdbClient("test-key")
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
        tmdb=tmdb,
    )
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)

    assert engine_run(ctx, [sarah]).ok
    tv_rows = [
        key
        for key in plex.owned_collections()["sarah"].rating_keys
        if state.collections[key].section_id == state.show_section_id
    ]
    assert tv_rows, "sarah should have a TV row to lose"

    # TMDB goes quiet for TV only — driven at the HTTP boundary, so a regression in our own
    # TmdbClient can't make this test pass by accident.
    tmdb_app.state.tv_status = "empty"

    report = engine_run(ctx, [sarah])

    assert report.ok
    assert all(p.media_type is MediaType.MOVIE for p in report.users[0].picks), "no show picks this run"
    survived = plex.owned_collections()["sarah"].rating_keys
    assert set(tv_rows) <= set(survived), "an established TV row was destroyed by one quiet night"
    for key in survived:
        assert state.filterable(state.collections[key])


def test_a_cold_user_set_to_skip_loses_the_row_they_already_have(fakes):
    """Issue #66, against a real (fake) server: "skip" has to mean GONE, not "not refreshed".

    The dangerous case is not the new user with no row — it is the one who WAS warm. Their row was
    built from taste they no longer clear the bar for (a quiet month, a history-source outage), and
    an engine that merely declines to rebuild leaves it on their Home for ever, going stale, with
    nothing that ever cleans it up. Two real runs, because the row has to be genuinely delivered by
    the real delivery path before the removal means anything.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    rows = [RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=12)]

    def context(**overrides) -> EngineContext:
        return engine_ctx(
            state,
            plex,
            plextv,
            EngineConfig(
                row_size=12,
                candidates_pre_rank=40,
                max_seeds=12,
                rows=rows,
                rows_defined=True,
                **overrides,
            ),
        )

    sarah = next(
        UserProfile(username=u.username, plex_account_id=u.id, user_type=UserType.SHARED)
        for u in plextv.list_users()
        if u.username == "sarah"
    )

    warm = engine_run(context(min_history=5), [sarah])
    assert warm.users[0].picks, "the row was never built, so its removal proves nothing"
    delivered_keys = set(plex.owned_collections()["sarah"].rating_keys)
    assert delivered_keys

    # Same server, same row — but nobody clears the threshold now, and the row says skip.
    cold = engine_run(context(min_history=999, cold_start="skip"), [sarah])

    assert cold.users[0].status == "cold_start"  # not "skipped": the Users page reads this flag
    assert cold.users[0].picks == []
    assert "sarah" not in plex.owned_collections(), "the stale row survived a run that skipped it"
    assert not (delivered_keys & set(state.collections)), "the collection is still on the server"
    # Every library, not just one: the row is removed wherever it landed, and the audit trail names
    # each copy. A per-library title (`{library_name}`) makes them distinct rows to Plex.
    assert sorted(cold.users[0].diff.deleted) == ["✨ Movies Picked for You", "✨ TV Shows Picked for You"]


def test_a_cold_user_set_to_skip_still_gets_the_popular_row_from_a_row_that_wants_it(fakes):
    """Per-row beats global, on a real server: one row skips, its sibling still delivers popular
    titles. Global-only could not express this, which is half the point of the issue."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(
            row_size=6,
            min_history=999,  # everybody is cold
            candidates_pre_rank=40,
            max_seeds=12,
            cold_start="skip",  # ...and the server-wide answer is "build nothing"
            rows=[
                RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=6),
                # ...which THIS row overrides.
                RowSpec(slug="popular", name_template="🔥 Popular Right Now", size=6, cold_start="popular"),
            ],
            rows_defined=True,
        ),
    )
    sarah = next(
        UserProfile(username=u.username, plex_account_id=u.id, user_type=UserType.SHARED)
        for u in plextv.list_users()
        if u.username == "sarah"
    )

    report = engine_run(ctx, [sarah])

    assert {p.collection_slug for p in report.users[0].picks} == {"popular"}
    titles = {strip_marker(state.collections[k].title) for k in plex.owned_collections()["sarah"].rating_keys}
    assert titles == {"🔥 Popular Right Now"}


def test_each_users_row_contains_only_their_own_picks(fakes):
    """ "Picked for You" has to mean picked for YOU.

    A Plex collection is a TAG on items, keyed by TITLE within a library — not an independent bag.
    So two rows with the same title in one library are ONE membership, and every user's row shows
    the union of everyone's picks. On a live server this made every row identical: a film picked
    for one user alone turned up in another user's row, carrying a single collection tag (a large production server,
    2026-07-13). The privacy still held — each collection object is hidden by its own label — but
    the recommendations were not personal at all.

    Every user's row must therefore carry a title no other row in that library uses.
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

    report = engine_run(ctx, users)
    assert report.ok, [(u.username, u.error) for u in report.users]

    owned = plex.owned_collections()
    for user_report in report.users:
        expected = {p.title for p in user_report.picks}
        got: set[str] = set()
        for rating_key in owned[user_report.slug].rating_keys:
            collection = state.collections[rating_key]
            got |= {state.item(k).title for k in state.members(collection) if state.item(k)}

        assert got == expected, (
            f"{user_report.slug}'s row does not hold their picks. Extra (somebody else's): {sorted(got - expected)}"
        )


def test_delivery_records_the_rating_key_of_the_collection_it_built(fakes):
    """The delivery ledger's whole input, against a real PMS rather than a mock.

    Every on-demand reconcile has to answer "which object on the server is this row, for this person,
    in this library?". A title cannot: a `{top_seed}` row renders differently every run. The engine
    therefore reports the collection's ratingKey per (row, library) in the breakdown, and the server
    persists it — so this asserts the key is real and points at the collection the run actually wrote,
    not merely that the field is populated.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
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
    users = roster(plextv, home_as=UserType.MANAGED)

    report = engine_run(ctx, users)

    account_by_slug = {u.slug: u.plex_account_id for u in users}
    checked = 0
    for user_report in report.users:
        marker = row_marker(account_by_slug[user_report.slug])
        for entry in user_report.breakdown:
            key = entry.get("rating_key")
            assert key, f"{entry['row_title']} in {entry['library_title']} carries no ratingKey"
            # The key must name the collection the run actually WROTE — a stale or invented one would
            # send a later reconcile at the wrong object, or at nothing at all.
            collection = state.collections.get(key)
            assert collection is not None, f"ratingKey {key} is not a collection on this server"
            assert collection.title == entry["row_title"] + marker
            checked += 1
    assert checked, "nothing was delivered, so there is no ledger input to check"


def test_a_row_that_loses_most_of_its_titles_stays_the_same_plex_collection(fakes):
    """Issue #119, against the real request shapes: a big turnover used to delete the row and create a
    new one, and every tool that keys on a collection's ratingKey (agregarr's custom summary and sort
    title) lost its settings. The row must come out of the run as the SAME collection, holding the
    new titles."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    assert engine_run(ctx, [sarah]).ok
    movie_row = next(
        state.collections[key]
        for key in plex.owned_collections()["sarah"].rating_keys
        if state.collections[key].section_id == state.section_id
    )
    delivered = list(movie_row.item_keys)
    # Swap the row's membership for titles it does not want, as if a refresh had rotated most of it.
    stale = [key for key in state.movies if key not in delivered][:6]
    assert len(stale) == 6, "the fake library needs spare movies to rotate in"
    movie_row.item_keys = stale
    before = set(state.collections)

    assert engine_run(ctx, [sarah]).ok

    assert state.collections.get(movie_row.rating_key) is movie_row, "the row was deleted and recreated"
    assert set(state.collections) == before, "a new collection was created for a row that already existed"
    assert set(movie_row.item_keys) == set(delivered), "the row does not hold the titles it was given"


def test_a_new_row_is_already_hidden_from_library_browse_before_it_is_promoted(fakes, monkeypatch):
    """Over the real request shapes: the early hide must actually land, not just be attempted. Every
    other test promotes, and promote() hides again, so a hide that silently failed would pass them all."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    modes_at_promotion: dict[int, int] = {}
    promote = PlexClient.promote

    def spy(self, collection, **kwargs):
        modes_at_promotion[int(collection.ratingKey)] = state.collections[int(collection.ratingKey)].mode
        return promote(self, collection, **kwargs)

    monkeypatch.setattr(PlexClient, "promote", spy)

    assert engine_run(ctx, [UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)]).ok

    assert modes_at_promotion, "nothing was promoted, so the test proved nothing"
    assert set(modes_at_promotion.values()) == {0}, f"rows reached promotion still browsable: {modes_at_promotion}"


def test_a_run_leaves_a_scheduled_off_row_hidden_and_intact(fakes):
    """A row on a day off must survive a full run: hidden, but not rebuilt and not deleted.

    This is the probe that shaped "When it appears" (issue #102). A row demoted BEHIND the engine's
    back is put straight back by the next run — promotion is computed from the row's placement, not
    from what is currently on the server. So the schedule cannot be a sweep bolted on the side; it
    has to resolve into the placement itself, which is what `context_builder._build_rows` does.

    The three things asserted here are the three ways this could go wrong on a real server: the row
    comes back anyway, the row gets deleted, or the row gets rebuilt (paying up to 26s per
    membership write on a large TV library, nightly, for a row nobody can see).
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    rows = [RowSpec(slug="picked", name_template="Picked for You", size=8)]
    ctx, users, report = _run(state, plex, plextv, rows)
    assert report.ok

    target = next(u for u in users if any(r.slug == u.slug and r.status == "ok" and r.picks for r in report.users))
    label = f"Shortlist_{target.slug}"
    keys = {c.rating_key for c in state.collections.values() if any(t.lower() == label.lower() for t in c.labels)}
    assert keys, "nothing was delivered, so this proves nothing"
    token = f"server-{target.plex_account_id}"
    titles_before = {k: list(state.collections[k].item_keys) for k in keys}

    def on_home() -> set[int]:
        return {collection_id_from_hub(h) for h in plex.user_hubs(token)}

    assert keys <= on_home(), "the row should be up before its day off"

    # The day turns over: the server resolves this row's schedule to `off` and runs as normal.
    ctx.config.rows = [replace(rows[0], placement="off", placement_friends="off")]
    off_report = engine_run(ctx, users)

    assert off_report.ok
    assert not (keys & on_home()), "a scheduled-off row must not be on anyone's Home"
    for key in keys:
        assert key in state.collections, "hidden is not deleted — the row must survive its day off"
        assert state.collections[key].item_keys == titles_before[key], "a hidden row must not be rebuilt"

    # ...and the following day it comes back, still without a rebuild.
    ctx.config.rows = rows
    back_report = engine_run(ctx, users)

    assert back_report.ok
    assert keys <= on_home(), "the row must return on its next day"
    for key in keys:
        assert state.collections[key].item_keys == titles_before[key], "coming back must not rebuild it either"


def test_a_scoped_run_does_not_resurrect_a_scheduled_off_seeded_row(fakes):
    """The `{top_seed}` cell of "a run must not undo the midnight schedule" (issue #102).

    A `{top_seed}` title is different every run, so it cannot be re-rendered without picks — and a run
    that does not REBUILD a row stamps no title for it. The collection then matches no spec, and
    promotion's no-spec fallback SHOWS it. So the midnight job hides the row at 00:00 and the 03:30
    run puts it straight back on Friends' Home for the rest of its off day.

    The static-titled sibling of this test passes either way, because a static title can always be
    re-rendered — which is exactly why that test did not catch this.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    rows = [
        RowSpec(slug="picked", name_template="Picked for You", size=6),
        RowSpec(slug="seeded", name_template="Because you watched {top_seed}", size=6),
    ]
    ctx, users, report = _run(state, plex, plextv, rows)
    assert report.ok

    target = next(u for u in users if any(r.slug == u.slug and r.status == "ok" and r.picks for r in report.users))
    label = f"Shortlist_{target.slug}"
    seeded = {
        c.rating_key
        for c in state.collections.values()
        if any(t.lower() == label.lower() for t in c.labels) and c.title.startswith("Because you watched")
    }
    assert seeded, "the {top_seed} row was never delivered, so this proves nothing"
    token = f"server-{target.plex_account_id}"

    def on_home() -> set[int]:
        return {collection_id_from_hub(h) for h in plex.user_hubs(token)}

    assert seeded <= on_home()

    # The server persists what a run delivered and hands the next context that ledger back
    # (`context_builder._delivered_keys`). The fake context is built fresh, so model it here — without
    # it this test proves nothing about production, where the ledger is exactly what identifies a row
    # whose title cannot be re-rendered.
    from shortlist.engine.plex.shelf_order import live_delivered_keys

    ctx.delivered_keys = live_delivered_keys(ctx, report)
    assert any(row_slug == "seeded" for (_u, row_slug, _l) in ctx.delivered_keys), "ledger did not record it"

    # Midnight: the schedule resolves this row to `off` and takes it down.
    ctx.config.rows = [rows[0], replace(rows[1], placement="off", placement_friends="off")]
    for section in plex.sections():
        for collection in plex.find_owned_collections(section, label):
            if collection.title.startswith("Because you watched"):
                plex.demote_all(collection, reason="scheduled off")
    assert not (seeded & on_home())

    # 03:30: a run scoped to the OTHER row — so nothing re-stamps the seeded row's title.
    ctx.config.build_only = ["picked"]
    later = engine_run(ctx, users)

    assert later.ok
    assert not (seeded & on_home()), "the 03:30 run put a scheduled-off {top_seed} row back on Home"
