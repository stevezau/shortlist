"""The engine against the fake PMS, plex.tv and TMDB: renames, titles, descriptions and which collection a row keeps.

Rosters leave out accounts with a restriction profile, as ``context_builder.enabled_profiles`` does (see #76).
"""

from __future__ import annotations

from dataclasses import replace

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    RowOverride,
    RowSpec,
    RunReport,
    UserProfile,
    UserType,
    WrittenDetails,
)
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.delivery import row_marker, strip_marker
from tests.fakes.fake_plex import (
    FakeCollection,
    collection_tag,
    tag_name,
)
from tests.integration.engine.engine_vs_fake_support import EngineConfig, clients, engine_ctx, roster
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


def _renaming_ctx(state, pms_url, rows, ledger=None) -> EngineContext:
    plex, plextv = clients(state, pms_url)
    return engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=8, min_history=5, candidates_pre_rank=40, max_seeds=12, rows=rows, rows_defined=True),
        delivered_keys=ledger or {},
    )


def _rows_of(state, account_id: int, section_id: int) -> dict[int, FakeCollection]:
    marker = row_marker(account_id)
    return {k: c for k, c in state.collections.items() if c.section_id == section_id and c.title.endswith(marker)}


def _assert_breakdown_names_what_plex_holds(report: RunReport, state, account_id: int) -> None:
    marker = row_marker(account_id)
    for user_report in report.users:
        for entry in user_report.breakdown:
            collection = state.collections.get(entry.get("rating_key"))
            assert collection is not None, f"{entry['row_title']} names ratingKey {entry.get('rating_key')}, not a row"
            assert collection.title == entry["row_title"] + marker, "the run reports a name Plex does not have"


def test_a_row_renamed_onto_a_deleted_collections_name_keeps_its_collection_and_gets_the_name(fakes):
    """A real PMS keeps a deleted collection's name as a tag and refuses every rename onto it
    (pms_collection_title_tags.json). On a large production server that froze four `{top_seed}` rows on their old seed's
    name night after night, while the run reported the new one. The row must come out renamed, as the
    same collection, with nothing left behind."""
    state, pms_url, _tmdb_app = fakes
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    marker = row_marker(sarah.plex_account_id)
    before = [RowSpec(slug="gems", name_template="Hidden Gems", size=8, media="movie")]
    ctx = _renaming_ctx(state, pms_url, before)
    assert engine_run(ctx, [sarah]).ok
    (row_key,) = _rows_of(state, sarah.plex_account_id, state.section_id)
    # A collection that once carried the new name, deleted the way the old rebuild deleted rows.
    section = ctx.plex.sections()[0]
    gone = ctx.plex.create_collection(section, "Buried Treasure" + marker, [ctx.plex._server.fetchItem(101)])
    gone.delete()
    collections_before = set(state.collections)

    after = [RowSpec(slug="gems", name_template="Buried Treasure", size=8, media="movie")]
    ledger = {(sarah.slug, "gems", str(state.section_id)): row_key}
    report = engine_run(_renaming_ctx(state, pms_url, after, ledger), [sarah])

    assert report.ok
    assert state.collections[row_key].title == "Buried Treasure" + marker
    assert set(state.collections) == collections_before, "the row was recreated, or a helper was left behind"
    assert state.collections[row_key].item_keys, "the renamed row lost its titles"
    _assert_breakdown_names_what_plex_holds(report, state, sarah.plex_account_id)


def test_a_row_renamed_onto_its_twin_rows_name_in_another_library_is_rebuilt_under_that_name(fakes):
    """The one name Plex will not let a row take over by renaming: a LIVE collection of the same person
    in another library already has it (issue #121 lets two rows share a name across libraries). Only
    a create can use it, so the row is rebuilt once under the right name, and the twin is untouched."""
    state, pms_url, _tmdb_app = fakes
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    marker = row_marker(sarah.plex_account_id)
    before = [
        RowSpec(slug="gems", name_template="Hidden Gems", size=8, media="movie"),
        RowSpec(slug="gems_tv", name_template="Buried Treasure", size=8, media="show"),
    ]
    ctx = _renaming_ctx(state, pms_url, before)
    assert engine_run(ctx, [sarah]).ok
    (movie_key,) = _rows_of(state, sarah.plex_account_id, state.section_id)
    (show_key,) = _rows_of(state, sarah.plex_account_id, state.show_section_id)
    show_items = list(state.collections[show_key].item_keys)

    after = [RowSpec(slug="gems", name_template="Buried Treasure", size=8, media="movie"), before[1]]
    ledger = {
        (sarah.slug, "gems", str(state.section_id)): movie_key,
        (sarah.slug, "gems_tv", str(state.show_section_id)): show_key,
    }
    report = engine_run(_renaming_ctx(state, pms_url, after, ledger), [sarah])

    assert report.ok
    movie_rows = _rows_of(state, sarah.plex_account_id, state.section_id)
    assert list(movie_rows) != [movie_key] and len(movie_rows) == 1, "expected exactly one rebuilt Movies row"
    (rebuilt,) = movie_rows.values()
    assert rebuilt.title == "Buried Treasure" + marker
    assert rebuilt.item_keys, "the rebuilt row holds no titles"
    assert f"shortlist_{sarah.slug}" in [label.lower() for label in rebuilt.labels], "the rebuilt row is unlabelled"
    assert state.collections[show_key].title == "Buried Treasure" + marker, "the twin was renamed"
    assert state.collections[show_key].item_keys == show_items, "the twin's titles changed"
    _assert_breakdown_names_what_plex_holds(report, state, sarah.plex_account_id)


def test_two_libraries_renamed_onto_one_name_in_one_run_never_use_the_helper(fakes):
    """plexapi's `editTitle` leaves the object's title as it was, and
    the run's collection cache keeps that object. So after the Movies row took the new name, the TV row's
    refused rename looked the name up in the cache, saw the Movies row under its OLD title, found no holder
    and freed the name with a helper — which took over the live Movies row's tag and renamed it away. The
    holder must be read fresh, so the TV row is rebuilt as the Movies row's twin and nothing else moves."""
    state, pms_url, _tmdb_app = fakes
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    marker = row_marker(sarah.plex_account_id)
    before = [
        RowSpec(slug="gems", name_template="Hidden Gems", size=8, media="movie"),
        RowSpec(slug="gems_tv", name_template="Buried Treasure", size=8, media="show"),
    ]
    assert engine_run(_renaming_ctx(state, pms_url, before), [sarah]).ok
    (movie_key,) = _rows_of(state, sarah.plex_account_id, state.section_id)
    (show_key,) = _rows_of(state, sarah.plex_account_id, state.show_section_id)

    after = [
        RowSpec(slug="gems", name_template="Same Name", size=8, media="movie"),
        RowSpec(slug="gems_tv", name_template="Same Name", size=8, media="show"),
    ]
    ledger = {
        (sarah.slug, "gems", str(state.section_id)): movie_key,
        (sarah.slug, "gems_tv", str(state.show_section_id)): show_key,
    }
    report = engine_run(_renaming_ctx(state, pms_url, after, ledger), [sarah])

    assert report.ok
    movie_row = state.collections[movie_key]
    assert movie_row.title == "Same Name" + marker
    assert collection_tag(movie_row) == tag_name("Same Name" + marker), "a helper renamed the live Movies row's tag"
    (tv_row,) = _rows_of(state, sarah.plex_account_id, state.show_section_id).values()
    assert tv_row.title == "Same Name" + marker
    assert not [c for c in state.collections.values() if "freed name" in c.title.lower()]
    _assert_breakdown_names_what_plex_holds(report, state, sarah.plex_account_id)


def test_a_rows_description_and_sort_title_reach_plex_and_clearing_them_hands_back_only_ours(fakes):
    """Issue #120 through plexapi's real request shapes, with the fake following what a real PMS was
    measured doing (tests/fixtures/pms_collection_field_edits.json).

    Run 1 sets both fields; the ledger records what was written. Between runs a person edits one
    collection's summary in Plex. Run 2 clears both fields: every value Shortlist wrote is handed back,
    and the hand-edited summary is not.
    """
    state, pms_url, _tmdb_app = fakes
    spec = RowSpec(
        slug="picked",
        name_template="✨ {library_name} Picked for You",
        size=12,
        description="Picked for {user}",
        sort_title_prefix="!010_",
    )

    def run(row: RowSpec, delivered_details: dict) -> RunReport:
        plex = PlexClient(pms_url, state.owner_token)  # a client per run, as the server builds one
        plextv = PlexTvClient(state.owner_token, plex.machine_id, min_write_interval=0.0)
        ctx = engine_ctx(
            state,
            plex,
            plextv,
            EngineConfig(
                row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12, rows=[row], rows_defined=True
            ),
            delivered_details=delivered_details,
        )
        report = engine_run(ctx, [UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)])
        assert report.ok
        return report

    first = run(spec, {})

    rows = [state.collections[entry["rating_key"]] for entry in first.users[0].breakdown]
    assert len(rows) >= 2, "sarah needs a row in both libraries for the hand-edit to have a control"
    for row in rows:
        assert (row.summary, row.summary_locked) == ("Picked for sarah", True)
        assert (row.title_sort, row.title_sort_locked) == ("!010_" + strip_marker(row.title), True)
        assert row.labels, "a field edit must never cost the row its label"
    ledger = {
        ("sarah", entry["row_slug"], entry["library_key"]): WrittenDetails(
            entry["summary_written"], entry["title_sort_written"]
        )
        for entry in first.users[0].breakdown
    }
    hand_edited, *untouched = rows
    hand_edited.summary = "Written by hand in Plex"

    second = run(replace(spec, description="", sort_title_prefix=""), ledger)

    assert (hand_edited.summary, hand_edited.summary_locked) == ("Written by hand in Plex", True)
    for row in untouched:
        assert (row.summary, row.summary_locked) == ("", False)
    for row in rows:
        # Blank + unlock, with no title sent: Plex rebuilds it from the full title, emoji kept.
        assert (row.title_sort, row.title_sort_locked) == (row.title, False)
    assert all(entry["summary_written"] is None for entry in second.users[0].breakdown)
    assert all(entry["title_sort_written"] is None for entry in second.users[0].breakdown)


def test_a_scoped_run_never_rebuilds_another_row_as_itself(fakes):
    """Rows have their own crons, so EVERY scheduled run is scoped to a subset — and delivery is
    allowed to treat a title mismatch as an in-place rename when a user has only one row.

    Deriving "only one row" from the rows this run BUILDS rather than the rows the user HAS made row
    A's 3am cron claim to be the user's sole row, grab row B's collection (they share one label; only
    the title tells them apart) and rebuild it as row A. Row B was destroyed nightly, and the run
    reported it as a normal delivery.

    Found by running a scoped build against a real PMS, where the second row's collection vanished.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    rows = [
        RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=8),
        RowSpec(slug="gems", name_template="Hidden Gems", size=8),
    ]

    def ctx_for(build_only):
        return engine_ctx(
            state,
            plex,
            plextv,
            EngineConfig(
                row_size=8,
                min_history=5,
                candidates_pre_rank=40,
                max_seeds=12,
                rows=rows,
                rows_defined=True,
                build_only=build_only,
            ),
        )

    users = roster(plextv)

    # Row A's own cron fires first — the ordinary state of a server with per-row schedules, where a
    # newly added row has not been built yet.
    assert engine_run(ctx_for(frozenset({"picked"})), users).ok
    label = f"shortlist_{users[0].slug}"
    before = {c.ratingKey for s in plex.sections() for c in plex.find_owned_collections(s, label)}
    assert before, "row A built nothing, so there is nothing for row B to clobber"

    # Now row B's cron fires. In each library it finds exactly ONE collection under this user's label
    # — row A's — which is the shape that used to license the in-place-rename guess.
    assert engine_run(ctx_for(frozenset({"gems"})), users).ok

    after = {c.ratingKey for s in plex.sections() for c in plex.find_owned_collections(s, label)}
    assert before <= after, f"row B's scoped run destroyed row A's collection(s): {sorted(before - after)}"
    assert len(after) > len(before), "row B should have built its own collection alongside row A's"


def test_a_muted_unrenderable_row_is_not_taken_over_by_another_row(fakes):
    """The other door into the same incident, and the one the first fix left open.

    A muted row is skipped for delivery, and `remove_row` can only remove one whose title is
    unrenderable — a `{top_seed}` template has no title without picks — when the delivery ledger holds
    a ratingKey for it. Without one (delivered before the ledger existed, or an entry two rows both
    claim, which is dropped as ambiguous) its collection is still on the server. Counting only un-muted
    rows therefore said "this user has one row" while two collections sat under the label, and the live
    row's build renamed the muted orphan into itself.

    Two rows would then claim one ratingKey in the ledger, and deleting the muted row later would take
    the live one with it.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    seeded = RowSpec(slug="because", name_template="Because you watched {top_seed}", size=8)
    gems = RowSpec(slug="gems", name_template="Hidden Gems", size=8)

    def ctx_for(rows):
        return engine_ctx(
            state,
            plex,
            plextv,
            EngineConfig(
                row_size=8,
                min_history=5,
                candidates_pre_rank=40,
                max_seeds=12,
                rows=rows,
                rows_defined=True,
            ),
        )

    def users_now(overrides=None):
        return roster(plextv, row_overrides=overrides or {})

    # Build the {top_seed} row, then mute it — its collection stays, because its title cannot be
    # rendered to match.
    assert engine_run(ctx_for([seeded]), users_now()).ok
    label = f"shortlist_{users_now()[0].slug}"
    before = {c.ratingKey for s in plex.sections() for c in plex.find_owned_collections(s, label)}
    assert before, "the {top_seed} row built nothing, so there is nothing to be taken over"

    muted = {"because": RowOverride(muted=True)}
    assert engine_run(ctx_for([seeded, gems]), users_now(muted)).ok

    after = {c.ratingKey for s in plex.sections() for c in plex.find_owned_collections(s, label)}
    assert before <= after, f"the live row took over the muted row's collection: {sorted(before - after)}"
    assert len(after) > len(before), "'Hidden Gems' should have built its own collection"


def test_a_multi_row_user_gets_a_rename_in_place_that_counting_could_never_do(fakes):
    """The reason identity beats counting, rather than merely being safer than it.

    A row whose rendered title moves — a changed template, a renamed library, a nickname edit — must be
    RETITLED, not orphaned and rebuilt. `sole_row` could only ever authorise that for a user with
    exactly ONE row, because with two it had no way to tell which one moved. So every multi-row user
    accumulated a stale duplicate on every rename: still labelled (so hidden from others), still
    promoted onto their own Home by `_promote_one`'s no-spec branch, and swept by nothing.

    The ledger names the exact object, so the rename works however many rows the user has.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)

    def ctx_for(rows, delivered_keys=None):
        return engine_ctx(
            state,
            plex,
            plextv,
            EngineConfig(row_size=8, min_history=5, candidates_pre_rank=40, max_seeds=12, rows=rows, rows_defined=True),
            delivered_keys=delivered_keys or {},
        )

    users = roster(plextv)
    before_rows = [
        RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=8),
        RowSpec(slug="gems", name_template="Hidden Gems", size=8),
    ]
    assert engine_run(ctx_for(before_rows), users).ok

    slug = users[0].slug
    label = f"shortlist_{slug}"
    # The ledger as the server writes it: one entry per (row, user, LIBRARY). A row delivers into
    # every library of its media type, so a per-row-only entry would leave the others orphaned.
    ledger = {
        (slug, "gems", str(section.key)): c.ratingKey
        for section in plex.sections()
        for c in plex.find_owned_collections(section, label)
        if c.title.startswith("Hidden Gems")
    }
    assert ledger, "the gems row built nothing, so there is nothing to rename"
    gems_keys = set(ledger.values())

    # Rename "Hidden Gems" -> "Buried Treasure". Two rows, so counting cannot authorise a rename.
    after_rows = [before_rows[0], RowSpec(slug="gems", name_template="Buried Treasure", size=8)]
    assert engine_run(ctx_for(after_rows, ledger), users).ok

    now = {c.ratingKey: c.title for s in plex.sections() for c in plex.find_owned_collections(s, label)}
    assert gems_keys <= set(now), "the ledger names these objects — they must be retitled, not orphaned"
    for key in gems_keys:
        assert now[key].startswith("Buried Treasure"), f"expected a rename in place, got {now[key]!r}"
    assert not any(t.startswith("Hidden Gems") for t in now.values()), "a stale duplicate was left behind"


def test_a_ledger_key_naming_another_row_cannot_hijack_it_mid_run(fakes):
    """Identity matching trusts the ledger, so a key naming the WRONG live collection would retitle it
    and replace its membership — the takeover bug again, through the ledger this time.

    Plex ratingKeys are reused rowids: the sweep can free row A's id at the top of a run, row B create
    and be handed it, and row A then match B's brand-new collection. The run's own breakdown records
    what has already been written, so a key already delivered to this run is withheld.

    Simulated here by pointing `gems`' ledger entries at `picked`'s collections — the same end state,
    without needing to provoke id reuse.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    rows = [
        RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=8),
        RowSpec(slug="gems", name_template="Hidden Gems", size=8),
    ]

    def ctx_for(these_rows, delivered_keys=None):
        return engine_ctx(
            state,
            plex,
            plextv,
            EngineConfig(
                row_size=8, min_history=5, candidates_pre_rank=40, max_seeds=12, rows=these_rows, rows_defined=True
            ),
            delivered_keys=delivered_keys or {},
        )

    users = roster(plextv)
    assert engine_run(ctx_for(rows), users).ok

    slug = users[0].slug
    label = f"shortlist_{slug}"
    # A POISONED ledger: `gems` claims the ratingKeys that are actually `picked`'s.
    poisoned = {
        (slug, "gems", str(section.key)): c.ratingKey
        for section in plex.sections()
        for c in plex.find_owned_collections(section, label)
        if c.title.startswith("✨")
    }
    assert poisoned, "picked built nothing, so there is nothing to hijack"

    # `gems` is also RENAMED, so its own title no longer matches and it reaches the key branch —
    # without that it matches by title and the poisoned key is never consulted.
    renamed = [rows[0], RowSpec(slug="gems", name_template="Buried Treasure", size=8)]
    assert engine_run(ctx_for(renamed, poisoned), users).ok

    now = {c.ratingKey: c.title for s in plex.sections() for c in plex.find_owned_collections(s, label)}
    for key in poisoned.values():
        assert key in now, "picked's collection was destroyed"
        assert now[key].startswith("✨"), f"gems hijacked picked's collection: now titled {now[key]!r}"
