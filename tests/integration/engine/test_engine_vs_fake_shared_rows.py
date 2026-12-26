"""The engine against the fake PMS, plex.tv and TMDB: shared rows: built from aggregate history, and who sees them.

Rosters leave out accounts with a restriction profile, as ``context_builder.enabled_profiles`` does (see #76).
"""

from __future__ import annotations

import re
from dataclasses import replace

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import (
    RowSpec,
    RunReport,
    UserProfile,
    UserType,
    WrittenDetails,
)
from shortlist.engine.pipeline import run as engine_run
from tests.integration.engine.engine_vs_fake_support import EngineConfig, _run, _watch, clients, engine_ctx, roster
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


def _shared_rows(plex: PlexClient, label: str) -> list:
    return [row for row in plex.owned_collections().values() if row.label.lower() == label.lower()]


def test_shared_row_is_public_built_from_aggregate_and_never_excluded(fakes):
    """A shared 'popular on this server' row: one public collection built from aggregate history,
    promoted to everyone, excluded from NOBODY's share filter, and framed aggregately (never
    'because you watched'). The per-person rows keep their private label and excludes as before."""
    state, pms_url, _tmdb_app = fakes
    _watch(state, 202, 301)  # mike now shares show 301 with sarah -> it clears the 2-watcher floor
    plex, plextv = clients(state, pms_url)
    _ctx, _users, report = _run(
        state,
        plex,
        plextv,
        [
            RowSpec(slug="picked", name_template="", size=12),
            RowSpec(slug="popular", name_template="Popular on this server", size=6, shared=True),
        ],
    )
    assert report.ok, [(u.username, u.error) for u in report.users]

    shared = _shared_rows(plex, "shortlist__shared_popular")
    assert shared, "the shared row was not delivered"
    for rating_key in shared[0].rating_keys:
        collection = state.collections[rating_key]
        assert collection.item_keys
        assert collection.promoted_shared_home  # public on Home for everyone
        assert state.filterable(collection)

    # The shared label is excluded from NOBODY — it is public by design.
    for account in plextv.list_users():
        assert "shared" not in account.filters.get("filterMovies", "").lower()
        assert "shared" not in account.filters.get("filterTelevision", "").lower()
    # The per-person rows are still hidden from each other.
    remote = {u.id: u for u in plextv.list_users()}
    assert "Shortlist_sarah" in remote[202].filters["filterMovies"]

    # Aggregate framing — never per-person, and no seed leaks through.
    shared_report = next(r for r in report.users if r.slug == "shared_popular")
    assert shared_report.picks
    # Aggregate framing, and now the actual number: a shared row is the server's most-watched titles,
    # so "N people watched it" is both the reason it is here and the thing that ranked it. The old
    # fixed "Popular on this server" sat on picks that came from a TMDB similar-titles search and was
    # untrue of every one of them.
    assert all(re.fullmatch(r"\d+ people watched it", pick.reason) for pick in shared_report.picks), [
        pick.reason for pick in shared_report.picks
    ]
    # The regression guard the suite lacked: the trace came from the SEARCH, so removing the search
    # silently emptied it and the row's Trace button vanished — no test noticed, because they all
    # asserted what the trace page renders when GIVEN one.
    assert shared_report.trace.get("history"), "a shared row must still record why it picked what it did"
    assert shared_report.trace["history"]["total"] > 0
    assert all(pick.seed_title is None for pick in shared_report.picks), (
        "a shared row must never surface one person's title as its seed"
    )


def test_a_shared_rows_description_is_set_and_then_handed_back(fakes):
    """Issue #120 on the shared-row path, which has its own delivery call and its own persist.

    The ledger is keyed by the report's own slug — exactly what `_persist_shared_row_report` stores — so
    if the engine ever looked a shared row's record up under a different owner, run 2 would find nothing
    to hand back and the description would stay on Plex for good.
    """
    state, pms_url, _tmdb_app = fakes
    _watch(state, 202, 301)  # mike shares show 301 with sarah -> it clears the 2-watcher floor
    shared = RowSpec(
        slug="popular", name_template="Popular on this server", size=6, shared=True, description="Loved by {user}"
    )

    def run(row: RowSpec, delivered_details: dict) -> RunReport:
        plex, plextv = clients(state, pms_url)
        ctx = engine_ctx(
            state,
            plex,
            plextv,
            EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12, rows=[row]),
            delivered_details=delivered_details,
        )
        users = roster(plextv)
        report = engine_run(ctx, users)
        assert report.ok, [(u.username, u.error) for u in report.users]
        return report

    first = run(shared, {})

    shared_report = next(r for r in first.users if r.slug == "shared_popular")
    rows = [state.collections[entry["rating_key"]] for entry in shared_report.breakdown]
    assert rows, "the shared row was not delivered"
    assert all((row.summary, row.summary_locked) == ("Loved by Everyone", True) for row in rows)
    ledger = {
        (shared_report.slug, entry["row_slug"], entry["library_key"]): WrittenDetails(
            entry["summary_written"], entry["title_sort_written"]
        )
        for entry in shared_report.breakdown
    }

    run(replace(shared, description=""), ledger)

    assert all((row.summary, row.summary_locked) == ("", False) for row in rows)


def test_a_solo_watched_title_never_reaches_a_shared_row(fakes):
    """The aggregate-privacy floor: with no title watched by >= 2 distinct people, no shared row is
    written at all — so one person's viewing can never shape (or appear in) a public row. The
    seeded fixture has zero sarah/mike overlap, so min_watchers=2 (the enforced minimum) skips it."""
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    # min_watchers=1 is even floored to 2 in the engine, so a lone watcher still can't get through.
    _ctx, _users, report = _run(
        state,
        plex,
        plextv,
        [RowSpec(slug="popular", name_template="Popular", size=6, shared=True, min_watchers=1)],
    )
    assert not _shared_rows(plex, "shortlist__shared_popular")

    # …and it SAYS why. A silent "skipped" is what made a beta user file the working behaviour as a
    # bug (issue #3), so the reason has to travel with the report, not just the server log.
    skipped = next(u for u in report.users if u.slug == "shared_popular")
    assert skipped.status == "skipped"
    assert skipped.error is None, "a skip is not a failure — the UI counts every error as a failed user"
    assert "2 or more of the 3 people" in skipped.reason


def test_a_run_scoped_to_one_person_leaves_shared_rows_alone(fakes):
    """ "Run now" for one person hands the engine a SUBSET of the roster. A shared row must not be
    built from it — three selected people's overlap is not "popular on this server", and the row is
    published to everyone — and the engine must not judge the row against that subset either, or it
    reports "only 1 person is in this row's audience, it can never build" about a healthy row.
    """
    state, pms_url, _tmdb_app = fakes
    plex, plextv = clients(state, pms_url)
    _watch(state, 202, 301)  # sarah + mike overlap, so the row WOULD build on a full run
    spec = RowSpec(slug="popular", name_template="Popular", size=6, shared=True)
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12, rows=[spec], users_scoped=True),
    )

    report = engine_run(ctx, [UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)])

    assert not _shared_rows(plex, "shortlist__shared_popular"), "a subset of the roster built a public row"
    # Not reported at all — the same silence as a row that's out of scope for a per-row run. A
    # "skipped, it can never build" line here would be a lie about a row that builds fine.
    assert not [u for u in report.users if u.slug == "shared_popular"]


def test_a_shared_row_that_can_never_build_says_so_instead_of_just_skipping(fakes):
    """The exact configuration from issue #3: one enabled user and a shared row. The 2-watcher floor
    is then arithmetically unreachable, so the row is skipped every single run — and the report has
    to say that it CAN'T work, not merely that it didn't.

    `users_scoped` stays False here on purpose: this is a FULL run of a one-person server, where
    "only 1 person is in this row's audience" is the literal truth. The scoped-run counterpart is
    the test above."""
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
            rows=[RowSpec(slug="popular", name_template="Popular", size=6, shared=True)],
        ),
    )
    only_user = [UserProfile(username="sarah", plex_account_id=201, user_type=UserType.SHARED)]

    report = engine_run(ctx, only_user)

    shared = next(u for u in report.users if u.slug == "shared_popular")
    assert shared.status == "skipped"
    assert "at least 2 people with overlapping viewing" in shared.reason
    assert "can never build" in shared.reason
    # "in this row's audience and active in runs", never "enabled" — the audience is already
    # narrowed by enabled AND paused, so "only 1 is enabled" would contradict the Users page.
    assert "in this row's audience and active in runs" in shared.reason
    assert "enabled users" not in shared.reason
    # And the one enabled person is told why THEY got nothing: their only row is a shared row.
    sarah = next(u for u in report.users if u.slug == "sarah")
    assert sarah.status == "skipped"
    assert "no per-person rows" in sarah.reason.lower()
    assert "shared" in sarah.reason.lower()


def test_shared_row_restricted_to_a_subset_is_hidden_from_the_rest(fakes):
    """A shared row with a chosen audience is hidden from everyone else — the same hide-from-
    outsiders machinery a private row uses, generalized to an arbitrary audience (Phase D)."""
    state, pms_url, _tmdb_app = fakes
    _watch(state, 202, 301)  # sarah + mike both watched 301 -> the staff aggregate has content
    plex, plextv = clients(state, pms_url)
    _ctx, _users, report = _run(
        state,
        plex,
        plextv,
        [RowSpec(slug="staff", name_template="Staff Picks", size=6, shared=True, audience={201, 202})],
    )
    assert report.ok, [(u.username, u.error) for u in report.users]
    assert _shared_rows(plex, "shortlist__shared_staff")

    remote = {u.id: u for u in plextv.list_users()}
    # In the audience (sarah 201, mike 202) -> not excluded.
    assert "shared" not in remote[201].filters.get("filterTelevision", "").lower()
    assert "shared" not in remote[202].filters.get("filterTelevision", "").lower()
    # Outside it (jess 203) -> the shared label IS excluded, hiding the row from them.
    assert "Shortlist__shared_staff" in remote[203].filters["filterTelevision"]
