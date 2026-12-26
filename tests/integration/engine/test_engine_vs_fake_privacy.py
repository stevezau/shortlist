"""The engine against the fake PMS, plex.tv and TMDB: share filters, restrictions and who can see whose row.

Rosters leave out accounts with a restriction profile, as ``context_builder.enabled_profiles`` does (see #76).
"""

from __future__ import annotations

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.engine.models import (
    RowSpec,
    UserProfile,
    UserType,
)
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.plex.privacy import allowed_shortlist_labels, shortlist_labels_in, unhidden_rows_on_home
from shortlist.engine.watching.history import ShareTokenWatchSource
from tests.integration.engine.engine_vs_fake_support import (
    EngineConfig,
    clients,
    collection_id_from_hub,
    engine_ctx,
    roster,
)
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


def test_a_row_created_before_a_mid_delivery_failure_is_still_excluded_on_every_other_share(fakes):
    """A half-finished delivery must never leave a row that nobody's filter hides.

    A user gets one row per library, so delivery can half-succeed: the movie row is created and
    labelled, then the PMS times out building the TV row. The label of the row that DID get
    created has to reach every other user's share filter this run — otherwise it sits on the
    server, labelled, and excluded by nobody, which is precisely the leak this whole change is
    about. It is unpromoted, so it is not on anyone's Home; it is still in the library view that
    `label!=` governs.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )

    # sarah watches both types, so she gets a row in each library. Blow up on the SECOND create.
    real_create = plex.create_collection
    creates = {"n": 0}

    def flaky_create(section, title, items):
        creates["n"] += 1
        if creates["n"] == 2:
            raise RuntimeError("PMS timed out")
        return real_create(section, title, items)

    plex.create_collection = flaky_create

    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)
    report = engine_run(ctx, [sarah, mike])

    by_slug = {u.slug: u for u in report.users}
    assert by_slug["sarah"].status == "error", "this test is meaningless unless sarah's delivery fails"

    # One row of sarah's exists on the server, labelled...
    sarah_rows = plex.owned_collections()["sarah"].rating_keys
    assert len(sarah_rows) == 1

    # ...and mike's share filter excludes it, even though the run that made it failed.
    mike_filters = state.users[202].filters
    assert "Shortlist_sarah" in mike_filters["filterMovies"], "a live row that nobody's filter hides"
    assert "Shortlist_sarah" in mike_filters["filterTelevision"]

    # It is NOT promoted: a failed run does not put a half-built row on anyone's Home.
    assert not state.collections[sarah_rows[0]].promoted_shared_home


def test_every_account_that_shares_the_server_gets_the_excludes_not_just_the_managed_ones(fakes):
    """The leak that was live on a real server: 45 of its 48 accounts could see three other
    people's private rows.

    Shortlist had only ever written share filters for the three users it MANAGED. Everyone else —
    every account the owner shares the server with but never enabled in Shortlist — had empty
    filters, so all three rows showed up on their Home screen. A row is visible to anyone whose
    filter does not exclude it; Plex does not care whether we call its owner "enabled".

    This also covers the documented rollout path (processing one user at a time, 5 -> 15 -> 40
    users): a run that processes ONE user must still hide that user's new row from everyone.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )

    # Only sarah is processed. mike and jess share the server but are not in this run.
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    report = engine_run(ctx, [sarah])

    assert report.ok
    sarah_rows = plex.owned_collections()["sarah"].rating_keys
    assert sarah_rows, "sarah should have rows for this test to mean anything"

    # Every OTHER account on the server excludes her label — in both filter fields.
    for account_id in (202, 203):
        filters = state.users[account_id].filters
        assert "Shortlist_sarah" in filters["filterMovies"], f"account {account_id} can see sarah's row"
        assert "Shortlist_sarah" in filters["filterTelevision"], f"account {account_id} can see sarah's row"

    # And sarah is never excluded from her own row.
    assert "Shortlist_sarah" not in state.users[201].filters["filterMovies"]

    # Proof through their eyes: nobody but sarah can see sarah's rows.
    for account_id in (202, 203):
        visible = {collection_id_from_hub(h) for h in plex.user_hubs(f"server-{account_id}")}
        assert not (set(sarah_rows) & visible), f"account {account_id} sees sarah's row on their Home"


def test_a_user_who_is_no_longer_shared_with_does_not_block_everyone_elses_rows(fakes):
    """A stale user row must not stop the whole server working.

    `POST /users/sync` never deletes users, so un-sharing the server with someone leaves a ghost
    in Shortlist's table. If the privacy sync errors on an account plex.tv no longer lists, that one
    dead row makes every OTHER user's row go unpromoted — every night, forever.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
        known_slugs={201: "sarah", 999888: "ghost"},
    )
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    ghost = UserProfile(username="ghost", plex_account_id=999888, user_type=UserType.SHARED)

    report = engine_run(ctx, [sarah, ghost])

    assert report.ok, [(u.username, u.error) for u in report.users]
    sarah_rows = plex.owned_collections()["sarah"].rating_keys
    assert sarah_rows
    assert all(state.collections[key].promoted_shared_home for key in sarah_rows), (
        "one stale user row stopped every other user's rows from being promoted"
    )


def test_a_user_who_renamed_themselves_is_not_hidden_from_their_own_row(fakes):
    """Identity is the account id, not the name.

    Shortlist's slug — and therefore the label on a user's row — is fixed the first time it sees an
    account. Plex usernames are not: people change them. If "is this row mine?" were answered from
    the CURRENT name, a renamed user who isn't in tonight's run would have their own row's label
    merged into their own filter, and `merge_label_excludes` never removes — so their row would
    vanish from their Home permanently.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
        known_slugs={201: "sarah", 202: "mike"},
    )

    # Build mike's row while he is still called "mike".
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)
    assert engine_run(ctx, [mike]).ok
    mike_rows = plex.owned_collections()["mike"].rating_keys
    assert mike_rows

    # He renames himself on Plex, and tonight's run is only for sarah.
    state.users[202].username = "mike_the_second"
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    assert engine_run(ctx, [sarah]).ok

    # His own label was never merged into his own filter — he can still see his row.
    assert "Shortlist_mike" not in state.users[202].filters["filterMovies"]
    visible = {collection_id_from_hub(h) for h in plex.user_hubs("server-202")}
    assert set(mike_rows) <= visible, "a rename hid a user from their own row"


def test_a_managed_user_with_a_parental_profile_is_left_out_of_the_filters(fakes):
    """The full-stack cell for issue #20: the profile has to survive `/api/home/users` → `list_users()`
    → `sync_user_restrictions` and actually change the outcome.

    The seeded state holds a profiled account too; this one also gives the home user a profile and asserts
    that account's filters are not written.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)

    kid = next(u for u in state.users.values() if u.home)
    kid.restricted = True
    kid.restriction_profile = "little_kid"
    before = dict(next(u for u in plextv.list_users() if u.id == kid.id).filters)

    ctx = engine_ctx(
        state,
        plex,
        PlexTvClient(state.owner_token, plex.machine_id, min_write_interval=0.0),
        EngineConfig(
            row_size=8,
            min_history=5,
            candidates_pre_rank=40,
            max_seeds=12,
            rows=[RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=8)],
            rows_defined=True,
        ),
    )
    users = roster(plextv)

    report = engine_run(ctx, users)

    fresh = PlexTvClient(state.owner_token, plex.machine_id, min_write_interval=0.0)
    after = {u.id: u for u in fresh.list_users()}
    assert after[kid.id].restriction_profile == "little_kid", "the profile did not survive the join"
    assert after[kid.id].filters == before, "a profiled account must be left out of the filter writes"
    # And everyone else still got theirs — one profiled account cannot stop the server (#14).
    others = [u for u in after.values() if u.id != kid.id and not u.restricted]
    assert any("label!=" in u.filters.get("filterMovies", "") for u in others)
    assert not report.promotion_blockers


def test_a_profiled_account_that_can_see_other_peoples_rows_is_measured_and_reported(fakes):
    """Issue #76 end to end: Plex refuses a hide-list for a profiled account, so the run has to look
    AS them and report what they can actually see.

    The measurement needs `ctx.pms_for_user`: `_record_unhideable` returns early without it, so this context
    supplies it as the server does.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    history = ShareTokenWatchSource(plex, plextv, owner_token=state.owner_token)

    kid = state.users[204]  # `older_kid` — the profile that DOES see collections on a real server
    assert kid.restriction_profile == "older_kid"

    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(
            row_size=8,
            min_history=5,
            candidates_pre_rank=40,
            max_seeds=12,
            rows=[RowSpec(slug="picked", name_template="✨ {library_name} Picked for You", size=8)],
            rows_defined=True,
        ),
        history_source=history,
    )
    # What the server always supplies: the PMS as ONE user sees it. Mirrors
    # `ContextBuilder._pms_for_user`, including its jess fallback for a managed account that was
    # never separately shared — which is precisely the archetype here.
    ctx.pms_for_user = lambda profile: (
        PlexClient(pms_url, token) if (token := history.server_token_for(profile)) else None
    )

    report = engine_run(ctx, roster(plextv, home_as=UserType.MANAGED))

    # It looked — and that fact is recorded separately from the findings, so a run that never got
    # here cannot publish an empty result and clear a live alert.
    assert report.unhideable_measured is True
    assert kid.id in report.unhideable_rows, "the profiled account's exposure was not reported"
    assert report.unhideable_rows[kid.id]["found"], "reported the account but named no rows"
    # Not a blocker: one account nothing can hide must not stop everyone else being served.
    assert report.ok
    assert not report.promotion_blockers


def test_a_run_that_never_reaches_the_privacy_phase_is_not_recorded_as_having_measured(fakes):
    """The other half of the guard, at the level that actually sets it."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(rows=[RowSpec(slug="picked", name_template="x", size=8)], rows_defined=True),
    )
    # Fail the PMS read the SWEEP makes, not the one `run()` makes before it — the sweep fails
    # CLOSED and returns a report rather than raising, and that returned report is exactly the shape
    # that used to publish an empty finding and clear a live alert.
    real_sections = ctx.plex.sections
    calls = {"n": 0}

    def sections_failing_inside_the_sweep():
        calls["n"] += 1
        if calls["n"] > 1:
            raise RuntimeError("PMS unreachable")
        return real_sections()

    ctx.plex.sections = sections_failing_inside_the_sweep

    report = engine_run(ctx, [])

    assert report.error and "sweep failed" in report.error
    assert report.unhideable_measured is False


def test_an_account_left_alone_keeps_its_own_filter_and_everyone_else_still_hides_from_it(fakes):
    """ "Don't change this person's Plex sharing settings" (discussion #92), end to end.

    The reporter's shape: a managed account whose own "allow only" label list is what keeps Shortlist
    out of its view, and whose owner wants our excludes out of the Restrictions tab. Three things have
    to be true afterwards, and only the first is the feature:

    1. Nothing of ours is left in that account's filters, and its own conditions are byte-identical.
    2. It is still excluded on EVERY OTHER account — leaving one account alone must not make its
       owner's row visible to the rest of the server.
    3. The run still promotes. One account nobody wants managed cannot be a promotion blocker.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )

    # Account 203 already carries an allow-only list of its owner's AND an exclude of ours from an
    # earlier run — exactly the state the setting has to clean up.
    state.users[203].filters["filterMovies"] = "label=Kids%20Safe|label!=Shortlist_sarah"
    state.users[203].filters["filterTelevision"] = "label=Kids%20Safe"
    ctx.unmanaged_account_ids = {203}

    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)
    report = engine_run(ctx, [sarah, mike])

    assert report.ok
    # 1. Their own filter is theirs again — the allow list survives byte for byte.
    assert state.users[203].filters["filterMovies"] == "label=Kids%20Safe"
    assert state.users[203].filters["filterTelevision"] == "label=Kids%20Safe"

    # 2. Everyone else still hides the left-alone account nothing changed about.
    assert "Shortlist_sarah" in state.users[202].filters["filterMovies"]
    assert "Shortlist_mike" in state.users[201].filters["filterMovies"]

    # 3. The run promoted rather than treating an unmanaged account as a blocker.
    assert not report.promotion_blockers
    assert plex.owned_collections()["sarah"].rating_keys

    # And the widening write is auditable like every other share write (rule 10).
    assert report.filter_writes[203]["fields"]["filterMovies"][1] == "label=Kids%20Safe"


def test_leaving_an_account_alone_is_a_no_op_on_the_second_run(fakes):
    """Steady state writes nothing. Without this the nightly run would re-write the same filter for
    ever, and every run's audit would claim a change that never happened."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    state.users[203].filters["filterMovies"] = "label=Kids%20Safe|label!=Shortlist_sarah"
    ctx.unmanaged_account_ids = {203}
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)

    engine_run(ctx, [sarah])
    second = engine_run(ctx, [sarah])

    assert 203 not in second.filter_writes
    assert state.users[203].filters["filterMovies"] == "label=Kids%20Safe"


def test_leaving_an_account_alone_does_not_make_that_persons_own_row_public(fakes):
    """The leak direction, and the one that would be worst to get wrong.

    "Leave this account's sharing alone" is about what THEY can see. It must not touch what everyone
    else can see of THEM: their own row still has to be excluded on every other account's filter.
    The two are separate by construction — excludes are derived from the rows that exist on the PMS,
    not from who Shortlist manages — but nothing pinned it, and a "skip this user entirely" reading
    of the setting is the obvious wrong implementation.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    # mike is left alone AND still gets a row of his own.
    ctx.unmanaged_account_ids = {202}

    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)
    report = engine_run(ctx, [sarah, mike])

    assert report.ok
    assert plex.owned_collections()["mike"].rating_keys, "mike should still get his row"

    # Everyone else hides mike's row, exactly as if he were managed.
    for account_id in (201, 203):
        filters = state.users[account_id].filters
        assert "Shortlist_mike" in filters["filterMovies"], f"account {account_id} can see mike's row"
        assert "Shortlist_mike" in filters["filterTelevision"], f"account {account_id} can see mike's row"

    # Mike's own filter stays empty of ours — he is the one account we do not write to.
    assert shortlist_labels_in(state.users[202].filters["filterMovies"], "Shortlist") == set()

    # And proof through their eyes: mike's row is not on anyone else's Home.
    mike_rows = set(plex.owned_collections()["mike"].rating_keys)
    for account_id in (201, 203):
        visible = {collection_id_from_hub(h) for h in plex.user_hubs(f"server-{account_id}")}
        assert not (mike_rows & visible), f"account {account_id} sees mike's row on their Home"


def test_an_account_that_is_both_switched_off_and_left_alone_keeps_the_shared_row_hidden(fakes):
    """The fourth cell of the `enabled` / `manage_sharing` matrix — the only one where they interact.

    Switching someone off normally hides even the PUBLIC shared rows from them
    (`hide_shared_from_disabled`); leaving them alone means we do not write their filter at all. So
    for a user with both switches off, "left alone" wins and the disabled-user hiding never applies.
    That is the intended precedence — "don't touch this account" is the stronger statement — but it
    is the cell where the docs' unconditional "off still writes their filters" stops being true, so
    it is pinned rather than left to be rediscovered.

    What must NOT change is the restricted shared row: its exclude is the only thing keeping the row
    away from someone outside its audience, so it survives both switches.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
    )
    # 203 is switched off in Shortlist AND left alone, and already carries both kinds of exclude.
    state.users[203].filters["filterMovies"] = "label!=shortlist__shared_date_night,Shortlist_sarah|label=Kids"
    ctx.disabled_account_ids = {203}
    ctx.unmanaged_account_ids = {203}

    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    report = engine_run(ctx, [sarah])

    assert report.ok
    after = state.users[203].filters["filterMovies"]
    # The per-person exclude goes (that is the setting doing its job)...
    assert "Shortlist_sarah" not in after
    # ...the restricted shared row's does NOT, and their own condition is untouched.
    assert "shortlist__shared_date_night" in after
    assert "label=Kids" in after


def test_a_filter_plex_stores_but_ignores_is_caught_and_reported(fakes, monkeypatch):
    """Discussion #88's shape, which nothing could see before.

    Six Plex Home accounts, restriction profile None on every one, each seeing all six per-person
    rows. Everything Shortlist checked said the server was healthy: the filters were written, plex.tv
    stored them, and the read-back before promotion confirmed the exclusions were present. The one
    check that looks through a real account's eyes was gated on the account having a restriction
    profile — so the accounts we successfully write filters FOR had no verification at all, and the
    first person to notice was a user, not the owner.

    Modelled by making the fake PMS store the filter and not act on it (`sees` -> always True),
    which is precisely the difference between "stored" and "enforced".
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)

    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
        token_for_user=lambda profile: f"server-{profile.plex_account_id}",
    )

    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)
    # First run builds the rows and writes everyone's filters, with Plex behaving normally.
    engine_run(ctx, [sarah, mike])
    assert plex.owned_collections()["sarah"].rating_keys

    # Now Plex starts storing the exclusions without applying them. Nothing else changes: the filter
    # strings stay exactly where they were, so every existing check still reports a healthy server.
    monkeypatch.setattr(type(state), "sees", lambda _self, _user, _collection: True)
    report = engine_run(ctx, [sarah, mike])

    # Both account KINDS must be represented: the check samples one per type, and the managed
    # (Plex Home) arm is the exact shape #88 reported. Asserting only "something was reported" would
    # stay green if jess/managed path broke entirely.
    assert sorted(f["username"] for f in report.filters_not_enforced.values()) == ["jess", "sarah"]
    assert report.filters_enforcement_measured is True, "a filter that is stored but ignored has to be reported"
    exposed = next(iter(report.filters_not_enforced.values()))["found"]
    assert exposed, "the finding names the rows the account can actually see"
    # And it stays a REPORT: the removed write gate is not coming back, so the run still completes
    # and still promotes.
    assert report.ok
    assert not report.promotion_blockers


def _privacy_ctx(state, pms_url):
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
        token_for_user=lambda profile: f"server-{profile.plex_account_id}",
    )
    return ctx, plex


def test_an_account_with_its_own_plex_restriction_still_sees_no_one_elses_row(fakes):
    """#116, end to end. The owner set ONE restriction on Sarah in Plex (a rating exclude). The old
    merge appended our excludes with `|`, which a real PMS reads as OR — she saw every row, the owner's
    rating exclude stopped applying, and every check said healthy because plex.tv stored it perfectly.
    """
    state, pms_url, _tmdb_app = fakes
    for fieldname in ("filterMovies", "filterTelevision"):
        state.users[201].filters[fieldname] = "contentRating!=R"
    ctx, plex = _privacy_ctx(state, pms_url)
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)

    report = engine_run(ctx, [sarah, mike])

    owned = plex.owned_collections()
    assert owned["mike"].rating_keys, "mike needs a row for this to prove anything"
    assert unhidden_rows_on_home(plex.user_hubs("server-201"), owned, "sarah") == []
    assert state.users[201].filters["filterMovies"].startswith("contentRating!=R&label!=")
    assert report.restrictions_restored == {}, "a first merge restores nothing — nothing was voided yet"


def test_an_account_the_old_merge_broke_is_repaired_and_reported_once(fakes):
    """Every affected server holds this today, and the old merge never touched it again: nothing was
    MISSING from the filter, only unenforced. The repair moves our excludes to where Plex applies them,
    which also brings the owner's own restriction back — so the run says so, once."""
    state, pms_url, _tmdb_app = fakes
    ctx, plex = _privacy_ctx(state, pms_url)
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)
    engine_run(ctx, [sarah, mike])
    ours = state.users[201].filters["filterMovies"]
    for fieldname in ("filterMovies", "filterTelevision"):
        state.users[201].filters[fieldname] = f"contentRating!=R|{ours}"
    owned = plex.owned_collections()
    assert unhidden_rows_on_home(plex.user_hubs("server-201"), owned, "sarah"), "the damage must leak first"

    repaired = engine_run(ctx, [sarah, mike])

    assert state.users[201].filters["filterMovies"] == f"contentRating!=R&{ours}"
    assert unhidden_rows_on_home(plex.user_hubs("server-201"), plex.owned_collections(), "sarah") == []
    assert repaired.restrictions_restored == {201: "sarah"}
    assert engine_run(ctx, [sarah, mike]).restrictions_restored == {}


def test_a_server_that_enforces_its_filters_reports_nothing(fakes):
    """The other half: on a healthy server this check must be silent, or it is noise that gets
    ignored on the one night it matters."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
        token_for_user=lambda profile: f"server-{profile.plex_account_id}",
    )
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)

    engine_run(ctx, [sarah, mike])
    report = engine_run(ctx, [sarah, mike])

    assert report.filters_enforcement_measured is True, "nothing was checked, so an empty finding proves nothing"
    assert report.filters_not_enforced == {}


def test_an_allow_list_account_gets_a_full_row_it_can_see_and_nobody_elses(fakes):
    """#115 end to end. sarah's owner restricted her to G-rated movies and TV-Y shows. Before, Shortlist
    picked from the whole library, so Plex hid most of her row — and her row itself, which carries no
    rating. Now her picks come only from what she can see, and her own row label joins her allow list,
    while mike's row stays hidden from her."""
    state, pms_url, _tmdb_app = fakes
    for key, movie in state.movies.items():
        movie.content_rating = "G" if key % 2 == 0 else "PG-13"
    for key, show in state.shows.items():
        show.content_rating = "TV-Y" if key % 2 == 0 else "TV-MA"
    state.users[201].filters["filterMovies"] = "contentRating=G"
    state.users[201].filters["filterTelevision"] = "contentRating=TV-Y"
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12),
        token_for_user=lambda profile: f"server-{profile.plex_account_id}",
    )
    sarah = UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)
    mike = UserProfile(username="mike", plex_account_id=202, user_type=UserType.SHARED)

    report = engine_run(ctx, [sarah, mike])

    assert report.ok
    owned = plex.owned_collections()
    sarah_rows = set(owned["sarah"].rating_keys)
    assert sarah_rows, "sarah should still get rows"
    for key in sarah_rows:
        members = [state.item(k) for k in state.members(state.collections[key])]
        assert members, f"row {key} is empty"
        hidden = [m.title for m in members if not state.admits_item(state.users[201], m)]
        assert not hidden, f"sarah's row {key} holds titles her restrictions hide: {hidden}"
    for fieldname in ("filterMovies", "filterTelevision"):
        assert allowed_shortlist_labels(state.users[201].filters[fieldname]) == {owned["sarah"].label}
    on_her_home = {collection_id_from_hub(h) for h in plex.user_hubs("server-201")}
    assert sarah_rows <= on_her_home, "her own rows must show despite her allow list"
    assert not (set(owned["mike"].rating_keys) & on_her_home), "mike's row must stay hidden from her"
    # mike has no restrictions: nothing about his filter or his picks changes.
    assert allowed_shortlist_labels(state.users[202].filters["filterTelevision"]) == set()

    settled = {k: dict(state.users[201].filters) for k in (201,)}
    engine_run(ctx, [sarah, mike])
    assert dict(state.users[201].filters) == settled[201], "a second night rewrote her filter"


def test_a_cold_start_allow_list_account_gets_only_titles_it_can_see(fakes):
    """The cold path builds from the library's top-rated titles and returns before the warm path's checks.
    jess has no history, and her owner restricted her to G-rated movies and TV-Y shows."""
    state, pms_url, _tmdb_app = fakes
    for key, movie in state.movies.items():
        movie.content_rating = "G" if key % 2 == 0 else "PG-13"
    for key, show in state.shows.items():
        show.content_rating = "TV-Y" if key % 2 == 0 else "TV-MA"
    state.users[203].filters["filterMovies"] = "contentRating=G"
    state.users[203].filters["filterTelevision"] = "contentRating=TV-Y"
    plex, plextv = clients(state, pms_url)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=6, min_history=5, candidates_pre_rank=40, max_seeds=12, cold_start="popular"),
        token_for_user=lambda profile: f"server-{profile.plex_account_id}",
    )
    jess = UserProfile(username="jess", plex_account_id=203, user_type=UserType.MANAGED)

    report = engine_run(ctx, [jess])

    assert report.ok
    rows = set(plex.owned_collections()["jess"].rating_keys)
    assert rows
    for key in rows:
        members = [state.item(k) for k in state.members(state.collections[key])]
        assert members, f"row {key} is empty"
        assert all(state.admits_item(state.users[203], m) for m in members), [m.title for m in members]
