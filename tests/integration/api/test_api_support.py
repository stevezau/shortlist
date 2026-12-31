"""Support Mode: the gate, the tools, and the plain text a reporter pastes back.

The copy block is the actual deliverable of this feature — a maintainer debugging someone else's
server reads that text and nothing else — so it is asserted as hard as the JSON is. A tool whose
JSON is right and whose text omits the finding has failed at the only job it has.
"""

from __future__ import annotations

import json
import re
import shutil
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock

import httpx
import pytest
import respx

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.engine.models import Candidate, MediaType, Seed, UserRunReport
from shortlist.engine.picking.candidates import GatherStats, gather_candidates
from shortlist.engine.rows.cadence import is_refresh_night
from shortlist.engine.rows.pools import _record_gather, _stamp_disposition
from shortlist.server.api import support as support_api
from shortlist.server.api.support import ENABLED_UNTIL_KEY, require_support_mode
from shortlist.server.auth import require_owner
from shortlist.server.db.models import (
    Collection,
    Delivery,
    Event,
    Job,
    PickRow,
    RowDeliverySnapshot,
    Run,
    RunUser,
    Server,
    User,
    WatchedTitle,
    WatchSyncState,
)
from shortlist.server.services.settings import connection_choices
from shortlist.server.services.settings.validation import FETCHED_URL_KEYS
from shortlist.server.settings_store import ENV_SEEDS, SettingsStore
from tests.plex_doubles import plex_client
from tests.watch_fixtures import live_row


def _fake(cls: type, **methods: object) -> SimpleNamespace:
    """A stand-in client holding only `methods`, each of which must exist on the real class.

    A fake naming a method the client does not have keeps every test green while the live tool fails.
    """
    for name in methods:
        assert hasattr(cls, name), f"{cls.__name__}.{name} does not exist"
    return SimpleNamespace(**methods)


@pytest.fixture
def brisbane():
    """A fixed non-UTC local zone (UTC+10, no daylight saving), so local and UTC cannot be told apart by luck."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TZ", "Australia/Brisbane")
        time.tzset()
        yield
    time.tzset()


def _on_plex(app, slug: str = "sarah") -> None:
    """Record every pick this person has as delivered and still on Plex, which is what a real delivery
    records beside the picks. A pick without this is history: the row has moved on."""
    with app.state.sessions() as session:
        user = session.query(User).filter(User.slug == slug).one()
        groups: dict[tuple[str, str], list[PickRow]] = {}
        for pick in session.query(PickRow).filter(PickRow.user_id == user.id):
            groups.setdefault((pick.collection_slug, pick.section_key), []).append(pick)
        for (row, library), picks in groups.items():
            live_row(session, user.id, row, library)
            session.add(
                RowDeliverySnapshot(
                    source_key=f"test:{slug}:{row}:{library}",
                    collection_slug=row,
                    user_slug=slug,
                    library_key=library,
                    user_id=user.id,
                    rating_key=session.get(Delivery, (row, slug, library)).rating_key,
                    delivered_at=datetime.now(UTC),
                    picks=[
                        {"pick_id": p.id, "tmdb_id": p.tmdb_id, "media_type": p.media_type, "title": p.title}
                        for p in picks
                    ],
                )
            )
        session.commit()


def _engine_traced_run(app, mock_tmdb) -> None:
    """A finished run for sarah whose trace the ENGINE's own functions wrote, so the support tools are
    tested against the shape production stores."""
    items = [
        {"id": 10, "title": "Dune", "genre_ids": [], "vote_average": 8.0},
        {"id": 11, "title": "Dune: Part Two", "genre_ids": [], "vote_average": 8.0},
        {"id": 12, "title": "Arrival", "genre_ids": [], "vote_average": 7.0},
        {"id": 13, "title": "Sicario", "genre_ids": [], "vote_average": 7.0},
    ]
    mock_tmdb.suggestions.side_effect = lambda _tmdb_id, _media: [(item, 1.0) for item in items]
    stats = GatherStats()
    gather_candidates(mock_tmdb, [Seed(1, "Seed", MediaType.MOVIE, 1.0)], sources=["tmdb_similar"], stats=stats)
    # The AI web search records what it proposed beside the sources' returns.
    stats.trace["web"] = {"proposals": [{"title": "Dune", "tmdb_id": 10, "media": "movie"}]}
    pooled = {i["id"]: Candidate(tmdb_id=i["id"], title=i["title"], media_type=MediaType.MOVIE) for i in items}
    _stamp_disposition(
        stats,
        dropped=[(pooled[10], "already_watched"), (pooled[11], "not_in_your_libraries")],
        in_library=[pooled[12], pooled[13]],
        ranked=[pooled[12]],
    )
    report = UserRunReport(username="sarah", slug="sarah")
    _record_gather(report, stats, pool_label="movie · Movies")
    with app.state.sessions() as session:
        user = session.query(User).filter(User.slug == "sarah").one()
        run = Run(trigger="manual", status="ok")
        session.add(run)
        session.flush()
        session.add(RunUser(run_id=run.id, user_id=user.id, status="ok", trace=report.trace))
        session.commit()


def _pick(app, slug: str = "sarah", **fields) -> None:
    """One delivered pick; `_on_plex` afterwards says it is still there."""
    with app.state.sessions() as session:
        user = session.query(User).filter(User.slug == slug).one()
        values = {"tmdb_id": 1, "media_type": "movie", "rating_key": 1, "rank": 1, "collection_slug": "picked"}
        session.add(PickRow(user_id=user.id, **(values | fields)))
        session.commit()


def _enable(client) -> None:
    assert client.post("/api/support/enable").status_code == 200


def _rows_on_plex(monkeypatch, slugs) -> None:
    """The per-person rows that EXIST on the server — what `sharing` measures its verdict against.

    Every sharing test has to say this, because "which labels belong in everyone's filter" is a
    question only the PMS can answer. Measuring against the enabled-user list instead is the bug
    this guards: a user with no row yet has no label anywhere, so expecting one made every account
    read as leaking (issue #76).
    """

    from shortlist.engine.models import OwnedRow

    # In a movie library, as `owned_row_surfaces` below says: a share filter is per library type, so which
    # filter has a row to hide depends on where the row is.
    owned = {slug: OwnedRow(label=f"shortlist_{slug}", section_types={"movie"}) for slug in slugs}
    monkeypatch.setattr(
        connection_choices,
        "saved_plex_client",
        lambda _store: _fake(
            PlexClient,
            owned_collections=lambda: owned,
            # Consulted only when NO labels came back, to tell "no rows exist" from "the rows lost
            # their labels" — an empty server has no marked collections either.
            owned_row_surfaces=lambda *_a, **_k: [
                {"marked": True, "title": s, "library": "Movies", "label": f"shortlist_{s}"} for s in slugs
            ],
        ),
    )


def _set_row_cap(app, pct: float | None) -> None:
    """Point the app's own seeded `picked` row at a cap. Updating rather than inserting, because a
    fresh app already ships that row and its slug is unique."""
    with app.state.sessions() as session:
        row = session.query(Collection).filter(Collection.slug == "picked").one()
        row.watched_pct = pct
        session.commit()


def _seed_teacup(app, *, viewed: int | None, total: int | None, delivered: bool, slug: str = "sarah") -> None:
    """The reported bug, as data: a show in someone's row, with a watch record we control.

    `viewed=None` means no watched row at all — the case the log could never distinguish from
    "watched it but under the threshold", and the whole reason this tool exists.
    """
    with app.state.sessions() as session:
        user = session.query(User).filter(User.slug == slug).one()
        if viewed is not None:
            session.add(
                WatchedTitle(
                    user_id=user.id,
                    section_key="1",
                    rating_key=900,
                    tmdb_id=226637,
                    media_type="show",
                    title="Teacup",
                    year=2024,
                    watch_count=max(1, viewed),
                    viewed_at=datetime.now(UTC) - timedelta(days=2),
                    viewed_leaf_count=viewed,
                    leaf_count=total,
                )
            )
        if delivered:
            # Get-or-create: a fresh app already seeds a default `picked` row, and this helper is
            # called twice in the ordering test.
            if session.query(Collection).filter(Collection.slug == "picked").one_or_none() is None:
                session.add(Collection(slug="picked", name="Picked for You", media="both", size=15, watched_pct=None))
                session.flush()
            session.add(
                PickRow(
                    user_id=user.id,
                    tmdb_id=226637,
                    media_type="show",
                    rating_key=900,
                    rank=2,
                    collection_slug="picked",
                    section_key="1",
                    library="TV Shows",
                    title="Teacup",
                )
            )
        session.commit()
    if delivered:
        _on_plex(app, slug)


class TestTheGate:
    """Support mode is off by default and lapses on its own — the two properties that make it a
    boundary rather than a hidden page."""

    def test_tools_are_refused_until_the_owner_turns_the_mode_on(self, client):
        assert client.get("/api/support/status").json() == {
            "enabled": False,
            "expires_at": None,
            "seconds_remaining": 0,
        }
        for path in ("/api/support/health", "/api/support/title?q=x", "/api/support/rows"):
            assert client.get(path).status_code == 403, path

    def test_enabling_unlocks_the_tools_and_reports_an_expiry(self, client):
        body = client.post("/api/support/enable").json()
        assert body["enabled"] is True
        assert body["expires_at"] is not None
        # 24h, less the moment the request took.
        assert 23 * 3600 < body["seconds_remaining"] <= 24 * 3600
        assert client.get("/api/support/rows").status_code == 200

    def test_disabling_locks_them_again_immediately(self, client):
        _enable(client)
        assert client.post("/api/support/disable").json()["enabled"] is False
        assert client.get("/api/support/rows").status_code == 403

    def test_an_expired_mode_refuses_without_anyone_turning_it_off(self, client):
        """The self-reversing half of the promise. Without this the 'mode' is just a hidden page
        with extra steps — someone flips it on during a bug report and it stays on for ever."""
        _enable(client)
        with client.app.state.sessions() as session:
            stale = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
            SettingsStore(session).set(ENABLED_UNTIL_KEY, stale)
            session.commit()
        assert client.get("/api/support/rows").status_code == 403
        assert client.get("/api/support/status").json()["enabled"] is False

    def test_a_corrupt_expiry_reads_as_off_rather_than_as_open(self, client):
        """Fail closed. An unparseable value must never be treated as 'no expiry, therefore on'."""
        with client.app.state.sessions() as session:
            SettingsStore(session).set(ENABLED_UNTIL_KEY, "not-a-timestamp")
            session.commit()
        assert client.get("/api/support/status").json()["enabled"] is False
        assert client.get("/api/support/rows").status_code == 403

    def test_the_key_survives_a_legacy_purge(self, client):
        """The boot-time settings sweep must not switch the mode off mid-session.

        (`purge_legacy` only deletes `LEGACY_KEYS`, so this holds regardless of DEFAULTS — an earlier
        comment here claimed otherwise. Kept as a guard on the sweep, not as evidence about DEFAULTS.)
        """
        _enable(client)
        with client.app.state.sessions() as session:
            store = SettingsStore(session)
            store.purge_legacy()
            session.commit()
        assert client.get("/api/support/status").json()["enabled"] is True

    def test_the_mode_cannot_be_switched_on_through_the_settings_api(self, client):
        """While the expiry was an ordinary settings key, `PUT /api/settings` could write a far-future
        timestamp — switching every tool on with no `support.enable` event and no 24h lapse, which is
        both halves of what makes this a boundary rather than a hidden page. A settings restore or a
        stray Settings-page save could trip it by accident.
        """
        far_future = "2999-01-01T00:00:00+00:00"

        response = client.put("/api/settings", json={"values": {ENABLED_UNTIL_KEY: far_future}})

        # Rejected as an unknown key, or accepted-and-ignored — either is fine; what must NOT happen
        # is the mode coming on.
        assert client.get("/api/support/status").json()["enabled"] is False, response.text
        assert client.get("/api/support/rows").status_code == 403

    def test_the_expiry_is_never_exposed_in_the_settings_response(self, client):
        """It is in PRIVATE_KEYS, so it must not appear in the generic settings payload either."""
        _enable(client)

        values = client.get("/api/settings").json()

        assert ENABLED_UNTIL_KEY not in values

    def test_switching_the_mode_is_audited(self, client):
        _enable(client)
        client.post("/api/support/disable")
        with client.app.state.sessions() as session:
            scopes = [e.scope for e in session.query(Event).all()]
        assert "support.enable" in scopes and "support.disable" in scopes


class TestTitleLookup:
    """The tool the surface was built for: does Shortlist think this person watched this title?"""

    def test_an_unwatched_pick_in_a_zero_percent_row_is_not_a_fault(self, client):
        """The run log records how MANY titles a watch read returned and never WHICH, so "delivered, and
        no watch record at all" is only visible here. It is also the normal healthy pick."""
        _seed_teacup(client.app, viewed=None, total=None, delivered=True)
        _enable(client)

        body = client.get("/api/support/title", params={"q": "Teacup"}).json()

        assert body["flagged"] == []
        row = body["rows"][0]
        assert row["watched_record"] is False
        assert row["counts_as_watched"] is False
        assert row["delivered"] == [
            {
                "row": "picked",
                "rank": 2,
                "library": "TV Shows",
                "counts_as_watched": False,
                "cap_pct": 0.0,
                "cap_source": "global",
                "rewatch": False,
                "watched_since_delivery": False,
                "problem": False,
            }
        ]
        assert "PROBLEM" not in body["text"]
        assert "Plex has no record that they watched it: sarah (Teacup)" in body["text"]

    def test_a_title_already_watched_when_it_was_delivered_to_a_zero_percent_row_is_the_fault(self, client):
        _seed_teacup(client.app, viewed=8, total=8, delivered=True)
        _enable(client)

        body = client.get("/api/support/title", params={"q": "Teacup"}).json()

        assert body["flagged"] == ["sarah"]
        assert body["rows"][0]["delivered"][0]["problem"] is True
        # The text is what the reporter pastes back, so the finding must survive into it.
        assert "PROBLEM: watched before it was delivered to a 0% row: sarah (Teacup)" in body["text"]

    def test_a_title_watched_since_it_was_delivered_is_normal(self, client):
        _seed_teacup(client.app, viewed=8, total=8, delivered=True)
        with client.app.state.sessions() as session:
            session.query(WatchedTitle).update({WatchedTitle.viewed_at: datetime.now(UTC) + timedelta(hours=1)})
            session.commit()
        _enable(client)

        body = client.get("/api/support/title", params={"q": "Teacup"}).json()

        assert body["flagged"] == []
        assert body["rows"][0]["delivered"][0]["watched_since_delivery"] is True
        assert "Watched since it was delivered, so it leaves at the next run: sarah (Teacup)" in body["text"]

    def test_a_transferred_watch_is_dated_by_when_it_really_happened(self, client):
        """A copied watch is stamped with the day of the copy by Plex; `source_viewed_at` is the true date."""
        _seed_teacup(client.app, viewed=8, total=8, delivered=True)
        with client.app.state.sessions() as session:
            session.query(WatchedTitle).update(
                {
                    WatchedTitle.viewed_at: datetime.now(UTC) + timedelta(hours=1),
                    WatchedTitle.source_viewed_at: datetime.now(UTC) - timedelta(days=400),
                }
            )
            session.commit()
        _enable(client)

        assert client.get("/api/support/title", params={"q": "Teacup"}).json()["flagged"] == ["sarah"]

    def test_a_part_watched_show_answers_with_the_rule_that_actually_applied(self, client):
        """Two episodes of eight, answered per the ROW's cap — the seam between this release's halves.

        Since 1.2 there are two rules: at cap 0 a started show counts as watched, above 0 only a
        finished one does. Answering with the finished rule everywhere was the pre-1.2 answer, and it
        got the diagnosis backwards — "I'm two episodes in and it's still in my row" would read as the
        bug 1.2 just fixed, rather than the row not having rebuilt since.

        The tool still shows BOTH numbers either way, because the gap between them is the explanation.
        """
        _seed_teacup(client.app, viewed=2, total=8, delivered=True)
        _enable(client)

        _set_row_cap(client.app, 0.0)
        row = client.get("/api/support/title", params={"q": "Teacup"}).json()["rows"][0]
        assert (row["viewed_leaf_count"], row["leaf_count"]) == (2, 8)
        assert row["watched_record"] is True
        assert row["counts_as_watched"] is True, "at 0% a started show IS watched"
        assert row["problem"] is True, "started before the delivery, so a 0% row should not have taken it"

        _set_row_cap(client.app, 0.4)
        row = client.get("/api/support/title", params={"q": "Teacup"}).json()["rows"][0]
        assert row["counts_as_watched"] is False, "above 0% only a FINISHED show counts"

    def test_a_show_whose_watched_episodes_were_deleted_answers_as_the_engine_does(self, client):
        """Issue #173: the watched episodes are gone, so the record reads 0 of 30, but it exists only
        because Plex records the show as played. The engine counts it as started (one watch), so at 0%
        it is watched, and above 0% it is not finished. The tool must say the same, or it flags a
        delivery the engine would never make."""
        _seed_teacup(client.app, viewed=0, total=30, delivered=True)
        _enable(client)

        _set_row_cap(client.app, 0.0)
        row = client.get("/api/support/title", params={"q": "Teacup"}).json()["rows"][0]
        assert (row["viewed_leaf_count"], row["leaf_count"]) == (0, 30)
        assert row["counts_as_watched"] is True, "at 0% a show they watched IS watched, episodes or not"

        _set_row_cap(client.app, 0.4)
        row = client.get("/api/support/title", params={"q": "Teacup"}).json()["rows"][0]
        assert row["counts_as_watched"] is False, "above 0% it is not finished"

    def test_a_show_finished_in_one_library_and_played_earlier_in_another_is_finished(self, client):
        """Two copies of one show: finished in one library, its watched episodes deleted in the other
        (#173). The engine keeps the furthest copy, so the tool must too, whichever row comes back last."""
        _seed_teacup(client.app, viewed=8, total=8, delivered=True)
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(
                WatchedTitle(
                    user_id=user.id,
                    section_key="2",
                    rating_key=901,
                    tmdb_id=226637,
                    media_type="show",
                    title="Teacup",
                    year=2024,
                    watch_count=1,
                    viewed_leaf_count=0,
                    leaf_count=8,
                )
            )
            session.commit()
        _enable(client)
        _set_row_cap(client.app, 0.4)

        row = client.get("/api/support/title", params={"q": "Teacup"}).json()["rows"][0]

        assert row["viewed_leaf_count"] == 8
        assert row["counts_as_watched"] is True

    def test_a_rewatch_row_keeps_the_finished_rule_even_at_zero(self, client):
        """A rewatch row is built FROM watched titles, so it never takes the 0% exclusion — and the
        tool must not claim otherwise."""
        _seed_teacup(client.app, viewed=2, total=8, delivered=True)
        with client.app.state.sessions() as session:
            row = session.query(Collection).filter(Collection.slug == "picked").one()
            row.watched_pct, row.rewatch = 0.0, True
            session.commit()
        _enable(client)

        row = client.get("/api/support/title", params={"q": "Teacup"}).json()["rows"][0]

        assert row["rewatch"] is True
        assert row["counts_as_watched"] is False

    def test_the_threshold_is_the_engines_own_and_not_a_second_copy_of_it(self, client):
        """Three of eight is the engine's exact boundary (`min(80%, max(3, 15%))`). Asserting the
        boundary here is what catches this tool drifting away from the code it describes — a
        diagnostic that confidently contradicts the engine is worse than none."""
        _seed_teacup(client.app, viewed=3, total=8, delivered=False)
        _enable(client)

        assert client.get("/api/support/title", params={"q": "Teacup"}).json()["rows"][0]["counts_as_watched"] is True

    def test_a_watched_movie_is_finished_with_no_fraction_applied(self, client):
        app = client.app
        with app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(
                WatchedTitle(
                    user_id=user.id,
                    section_key="2",
                    rating_key=7,
                    tmdb_id=949,
                    media_type="movie",
                    title="Heat",
                    watch_count=1,
                )
            )
            session.commit()
        _enable(client)

        assert client.get("/api/support/title", params={"q": "Heat"}).json()["rows"][0]["counts_as_watched"] is True

    def test_an_unknown_title_says_so_instead_of_returning_an_empty_table(self, client):
        _enable(client)
        body = client.get("/api/support/title", params={"q": "Nothing Here"}).json()
        assert body["rows"] == []
        assert "No watched record and no delivery" in body["text"]

    def test_two_titles_matching_one_query_do_not_merge_into_one_verdict(self, client):
        """Two different titles must not share one verdict.

        Grouping by user alone kept only the last watched record and then judged it against an
        unrelated delivered pick. So on a franchise query — "Doctor Who", "Star Wars", "The Office" —
        a finished title could vouch for a completely different one that was delivered and never
        watched, and the page rendered the green "nothing unexpected" for the exact bug this tool
        exists to find.
        """
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            # Finished, never delivered — the innocent one.
            session.add(
                WatchedTitle(
                    user_id=user.id,
                    section_key="1",
                    rating_key=1,
                    tmdb_id=111,
                    media_type="show",
                    title="Doctor Who: Classic",
                    watch_count=7,
                    viewed_leaf_count=7,
                    leaf_count=7,
                )
            )
            # Finished before it was delivered to a 0% row — the actual problem.
            session.add(
                WatchedTitle(
                    user_id=user.id,
                    section_key="1",
                    rating_key=2,
                    tmdb_id=222,
                    media_type="show",
                    title="Doctor Who",
                    viewed_at=datetime.now(UTC) - timedelta(days=2),
                    viewed_leaf_count=6,
                    leaf_count=6,
                )
            )
            session.add(
                PickRow(
                    user_id=user.id,
                    tmdb_id=222,
                    media_type="show",
                    rating_key=2,
                    rank=1,
                    collection_slug="picked",
                    library="TV Shows",
                    title="Doctor Who",
                )
            )
            session.commit()
        _on_plex(client.app)
        _enable(client)

        body = client.get("/api/support/title", params={"q": "Doctor Who"}).json()

        assert len(body["rows"]) == 2, "one row per person PER TITLE, not per person"
        problem = next(r for r in body["rows"] if r["problem"])
        assert (problem["title"], problem["tmdb_id"]) == ("Doctor Who", 222)
        innocent = next(r for r in body["rows"] if not r["problem"])
        assert innocent["counts_as_watched"] is True
        assert body["flagged"] == ["sarah"]
        assert "PROBLEM" in body["text"]
        # The title has to be IN the block, or a two-title verdict cannot be read.
        assert "Doctor Who" in body["text"]

    def test_a_capped_search_says_so_rather_than_looking_complete(self, client, monkeypatch):
        """A silently truncated result set reads as "that's everyone", which is the wrong answer."""
        import shortlist.server.api.support as support

        monkeypatch.setattr(support, "_MATCH_CAP", 1)
        _seed_teacup(client.app, viewed=8, total=8, delivered=True)
        _enable(client)

        body = client.get("/api/support/title", params={"q": "Teacup"}).json()

        assert body["capped"] is True
        assert "only the first 1 matches" in body["text"]

    def test_the_problem_row_sorts_to_the_top(self, client):
        """The reporter screenshots or pastes the first few lines. The finding cannot be on line 40."""
        app = client.app
        _seed_teacup(app, viewed=8, total=8, delivered=False, slug="mike")
        _seed_teacup(app, viewed=8, total=8, delivered=True, slug="sarah")
        _enable(client)

        assert [r["user"] for r in client.get("/api/support/title", params={"q": "Teacup"}).json()["rows"]] == [
            "sarah",
            "mike",
        ]


class TestPerson:
    """Separating 'watches nothing' from 'a library refused their token' — indistinguishable today."""

    def test_a_library_that_was_never_read_is_called_out_by_name(self, client):
        app = client.app
        with app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            # Read successfully once; section 3 has no state row at all, so it has NEVER been read.
            session.add(WatchSyncState(user_id=user.id, section_key="2", last_full_at=datetime.now(UTC), item_count=9))
            session.add(
                WatchedTitle(user_id=user.id, section_key="3", rating_key=1, tmdb_id=5, media_type="show", title="X")
            )
            session.commit()
        _enable(client)

        body = client.get("/api/support/person/sarah").json()

        assert body["never_read"] == ["3"]
        # No Plex to list from here, so the fallback names the bare section key. And it is stated as
        # a fact, not a fault: an unshared library is never read either, and that is correct config.
        assert "NEVER READ for this person: section 3" in body["text"]
        assert "not shared with them" in body["text"]

    def test_counts_movies_and_shows_separately(self, client):
        app = client.app
        with app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            for i in range(3):
                session.add(
                    WatchedTitle(
                        user_id=user.id, section_key="2", rating_key=i, tmdb_id=i, media_type="movie", title=f"M{i}"
                    )
                )
            session.add(
                WatchedTitle(user_id=user.id, section_key="1", rating_key=99, tmdb_id=99, media_type="show", title="S")
            )
            session.commit()
        _enable(client)

        body = client.get("/api/support/person/sarah").json()
        assert (body["watched_movies"], body["watched_shows"]) == (3, 1)

    def test_a_library_with_no_rows_at_all_is_still_listed(self, client, monkeypatch):
        """A library that has NEVER been read for someone has no watched titles and no sync state, so
        deriving the list from their own rows made the one library being looked for invisible — the
        table showed only what worked and reported no problem. The section list has to come from
        PLEX.
        """

        monkeypatch.setattr(
            connection_choices,
            "saved_plex_client",
            lambda _store: _fake(
                PlexClient,
                sections=lambda: [
                    SimpleNamespace(key="1", title="TV Shows", type="show", totalSize=277),
                    SimpleNamespace(key="2", title="Movies", type="movie", totalSize=371),
                ],
            ),
        )
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            # Only section 2 was ever read. Section 1 has no trace of this person whatsoever.
            session.add(WatchSyncState(user_id=user.id, section_key="2", item_count=9))
            session.commit()
        _enable(client)

        body = client.get("/api/support/person/sarah").json()

        assert body["never_read"] == ["1"]
        assert [lib["library"] for lib in body["libraries"]] == ["TV Shows", "Movies"]
        # Named, not keyed — the reporter has to match this against what they see in Plex.
        assert "NEVER READ for this person: TV Shows" in body["text"]

    def test_an_unknown_person_is_a_404_naming_what_was_looked_up(self, client):
        _enable(client)
        r = client.get("/api/support/person/nobody")
        assert r.status_code == 404
        assert "nobody" in r.json()["detail"]


class TestRowSettings:
    """Answering 'but I set it to 0%' by showing which value actually won."""

    def test_reports_the_global_default_and_says_it_came_from_the_global(self, client):
        _set_row_cap(client.app, None)
        _enable(client)

        body = client.get("/api/support/rows").json()
        row = body["rows"][0]
        assert (row["watched_pct"], row["watched_pct_source"]) == (0.0, "global")

    def test_a_row_override_wins_and_is_labelled_as_the_override(self, client):
        """The failure this exists to catch: the owner sets the GLOBAL to 0% while the row carries
        its own 40%, and nothing in the row editor shows which one the run used."""
        _set_row_cap(client.app, 0.4)
        _enable(client)

        row = client.get("/api/support/rows").json()["rows"][0]
        assert (row["watched_pct"], row["watched_pct_source"]) == (0.4, "row")
        assert "40%" in row_text(client) and "row" in row_text(client)


def row_text(client) -> str:
    return client.get("/api/support/rows").json()["text"]


class TestCopyBlocks:
    """The wire format. Rendered server-side so it is testable and cannot drift from the UI."""

    @pytest.mark.parametrize("path", ["/api/support/health", "/api/support/rows", "/api/support/libraries"])
    def test_every_block_is_stamped_and_terminated(self, client, path):
        """Read without the screen that produced it, a block is useless unless it says which build
        and when. The end marker is what tells a reader a paste was not truncated."""
        _enable(client)
        body = client.get(path).json()["text"]
        assert body.startswith("=== Shortlist support ·")
        assert "version" in body and "generated" in body
        assert body.rstrip().endswith("=== end ===")

    @pytest.mark.parametrize(("inside", "word"), [(True, "yes"), (False, "no")])
    def test_every_block_says_whether_shortlist_runs_in_a_container(self, client, monkeypatch, inside, word):
        """`localhost` means something different inside one, and a report that does not say which
        leaves "why can't it reach Plex" unanswerable (issue #139)."""
        from shortlist.server.services.setup import plex_reachability

        monkeypatch.setattr(plex_reachability, "in_container", lambda: inside)
        _enable(client)

        body = client.get("/api/support/health").json()["text"]

        assert re.search(rf"^container\s+{word}$", body, re.MULTILINE), body

    def test_no_bundle_section_fails(self, client):
        """Counting headers is not enough — a section that RAISED still renders a header.

        `bundle` calls the handlers directly, bypassing FastAPI's dependency injection, so a
        `Query(default=...)` parameter arrives as a params object rather than its default. That cost
        the timeline section on every install while the header count stayed happy.
        """
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert "THIS SECTION FAILED" not in text, text
        # Named explicitly: this is the one that broke, and it takes a parameter.
        assert "=== Shortlist support · timeline ===" in text
        assert "times shown LOCAL" in text


class TestDegradesInsteadOfBlanking:
    """These tools are wanted precisely when something is broken."""

    def test_health_reports_a_disconnected_plex_as_content_not_as_an_error(self, client):
        """No Plex is configured in the test app. A 500 here would hide the very fact being sought."""
        _enable(client)
        r = client.get("/api/support/health")
        assert r.status_code == 200
        plex = next(c for c in r.json()["checks"] if c["name"] == "Plex server")
        assert plex["ok"] is False and plex["detail"] == "not connected"
        assert "BAD  Plex server" in r.json()["text"]

    def test_health_says_what_kind_of_address_an_unreachable_plex_is_saved_at(self, client, monkeypatch):
        """The host is scrubbed from a report, so without the kind nobody can tell an internet
        address — which breaks when the public IP changes — from a LAN one (issue #139)."""
        import requests

        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", f"https://8-8-8-8.{'a' * 32}.plex.direct:32400")
            store.set("plex.token", "owner-token")
            session.commit()

        def refuse(self, *a, **k):
            raise requests.exceptions.ConnectionError("[Errno 111] Connection refused")

        monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient.__init__", refuse)
        _enable(client)

        plex = next(c for c in client.get("/api/support/health").json()["checks"] if c["name"] == "Plex server")

        assert plex["ok"] is False
        assert " at a plex.direct (internet) address (https): ConnectionError" in plex["detail"]
        assert "8-8-8-8" not in plex["detail"]

    def test_every_health_check_reports_independently(self, client):
        """One broken probe must not take the others with it — the panel's whole job is the contrast
        between what works and what doesn't."""
        _enable(client)
        checks = client.get("/api/support/health").json()["checks"]
        assert {c["name"] for c in checks} >= {"Plex server", "Database", "Clocks", "Last run"}
        assert next(c for c in checks if c["name"] == "Database")["ok"] is True

    def test_a_probe_that_raises_is_one_failed_check_among_the_others(self, client, monkeypatch):
        def broken(_session):
            raise RuntimeError("roster exploded")

        monkeypatch.setattr(support_api, "_probe_tokens", broken)
        _enable(client)

        response = client.get("/api/support/health")

        assert response.status_code == 200
        checks = {c["name"]: c for c in response.json()["checks"]}
        assert checks["Share tokens"]["ok"] is False and "roster exploded" in checks["Share tokens"]["detail"]
        assert checks["Database"]["ok"] is True and checks["Clocks"]["ok"] is True

    def test_libraries_reports_an_unreachable_server_in_the_copy_block(self, client):
        _enable(client)
        body = client.get("/api/support/libraries").json()
        assert body["libraries"] == []
        assert "COULD NOT READ" in body["text"]


class TestReadsAreAudited:
    def test_running_a_tool_records_who_looked_at_what(self, client):
        _enable(client)
        client.get("/api/support/title", params={"q": "Teacup"})
        with client.app.state.sessions() as session:
            reads = [e.message for e in session.query(Event).filter(Event.scope == "support.read").all()]
        assert {"tool": "title", "q": "Teacup", "matches": 0} in reads


class TestRowSchedule:
    """The tool that answers "I changed the setting and nothing happened"."""

    def test_reports_the_rebuild_cadence_and_how_stale_the_row_is(self, client):
        """The cadence is a cadence, and the engine logs that decision nowhere. At the 8-day default
        a row re-selects about weekly and redelivers unchanged in between — so a correct setting
        genuinely does nothing until the row next rebuilds."""
        with client.app.state.sessions() as session:
            row = session.query(Collection).filter(Collection.slug == "picked").one()
            row.refresh_days = 8
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(
                PickRow(
                    user_id=user.id,
                    tmdb_id=1,
                    media_type="movie",
                    rating_key=1,
                    rank=1,
                    collection_slug="picked",
                    title="Old Pick",
                    created_at=datetime.now(UTC) - timedelta(days=30),
                )
            )
            session.commit()
        _enable(client)

        row = next(r for r in client.get("/api/support/row-schedule").json()["rows"] if r["slug"] == "picked")

        assert row["rebuild_every_days"] > 1  # weekly-ish, not nightly
        assert row["days_since_built"] == 30
        assert row["due"] is True

    def test_a_row_redelivered_last_night_still_reads_as_built_a_month_ago(self, client):
        """The production shape, and the one this endpoint got wrong.

        A carried-forward row is RE-PERSISTED under every run, so `picks.created_at` says "last
        delivered", not "last built" — on any server that runs nightly it is always today. Reading it
        made every row report `days_since_built: 0, due: false`, which is precisely the answer this
        endpoint exists to stop somebody from having to guess at. `built_at` (0086) is the stamp that
        survives a reuse night.
        """
        built = datetime.now(UTC) - timedelta(days=30)
        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
            session.add(
                PickRow(
                    user_id=user_id,
                    tmdb_id=1,
                    media_type="movie",
                    rating_key=1,
                    rank=1,
                    collection_slug="picked",
                    title="Carried Pick",
                    created_at=datetime.now(UTC),  # redelivered last night...
                    built_at=built,  # ...but chosen a month ago
                )
            )
            session.commit()
        _enable(client)

        row = next(r for r in client.get("/api/support/row-schedule").json()["rows"] if r["slug"] == "picked")

        assert row["days_since_built"] == 30
        assert row["due"] is True

    def test_a_cycling_row_is_not_reported_as_holding(self, client):
        """`effective_idle_hold_days` forces 0 for a row that cycles its seed, and the row editor
        hides the control to match. An endpoint whose whole job is answering "why did nothing
        happen" must not point the operator at a setting the engine ignores."""
        with client.app.state.sessions() as session:
            session.query(Collection).filter(Collection.slug == "picked").one().seed_window = 3
            session.commit()
        client.put("/api/settings", json={"values": {"recommendations.idle_hold_days": 60}})
        _enable(client)

        row = next(r for r in client.get("/api/support/row-schedule").json()["rows"] if r["slug"] == "picked")

        assert row["idle_hold_days"] == 0
        assert row["idle_hold_source"] == "forced"

    def test_a_shared_row_is_not_reported_as_holding(self, client):
        """`_shared_row` is a separate builder the hold never reaches, and a row with no single owner
        has nobody whose watching could be idle."""
        with client.app.state.sessions() as session:
            session.add(Collection(slug="popular", name="Popular here", build="shared", enabled=True))
            session.commit()
        client.put("/api/settings", json={"values": {"recommendations.idle_hold_days": 60}})
        _enable(client)

        row = next(r for r in client.get("/api/support/row-schedule").json()["rows"] if r["slug"] == "popular")

        assert row["idle_hold_days"] == 0
        assert row["idle_hold_source"] == "n/a"

    def test_the_row_schedule_text_carries_the_hold_an_operator_pastes(self, client):
        """The JSON is not the artefact — the text block is what `bundle.txt` ships and what gets
        pasted into an issue. A field only in JSON is not "reported" to anybody.

        Asserts the rendered CELL (`30d`), not the bare number: `30` alone is satisfied by the
        block's own `generated` timestamp whenever the minute or second contains 30, and `hold` alone
        by the static column header even if every cell is a dash.
        """
        client.put("/api/settings", json={"values": {"recommendations.idle_hold_days": 30}})
        _enable(client)

        text = client.get("/api/support/row-schedule").json()["text"]

        assert "30d" in text

    def test_the_row_schedule_text_carries_each_next_refresh_date_whole(self, client):
        with client.app.state.sessions() as session:
            session.query(Collection).filter(Collection.slug == "picked").one().schedule = "0 4 * * *"
            session.commit()
        _enable(client)

        body = client.get("/api/support/row-schedule").json()

        dates = [r["next_refresh_at"][:10] for r in body["rows"] if r["next_refresh_at"]]
        assert dates
        assert all(date in body["text"] for date in dates)

    def test_a_hold_that_cannot_fire_says_so_rather_than_claiming_it_holds(self, client):
        """A row is rebuilt on its due night, so at its next due night its age is exactly its
        cadence — a hold only bites when it is strictly GREATER. Printing `rebuilds every 30d`
        beside `hold 30d` with a note saying the row "stays put even on a night it is due" is a
        confidently-wrong explanation, which is the one thing this endpoint exists to prevent."""
        client.put(
            "/api/settings",
            json={"values": {"recommendations.refresh_days": 30, "recommendations.idle_hold_days": 30}},
        )
        _enable(client)

        text = client.get("/api/support/row-schedule").json()["text"]

        assert "no effect" in text.lower()
        assert "stays put" not in text.lower(), "must not claim a hold applies when it cannot fire"

    def test_a_top_seed_rows_hold_is_not_called_a_no_op(self, client):
        """The row the hold was designed around, and the cell my own warning got wrong.

        `effective_refresh_days` FORCES a `{top_seed}` row to rebuild nightly whatever its stored
        cadence says, so an 8-day hold on it is a real 7-night hold. Comparing the hold against the
        STORED cadence classified it as a no-op and told the owner to raise a setting that was
        already working — while the `rebuilds` column beside it printed `every 8d` for a row that
        runs every night. Both halves of that comparison have to come from the engine.
        """
        # The SHAPE the Rows UI actually writes: the typed title lands in `name`, and `name_template`
        # stays empty (`blankInput()`). The engine reads `name_template or name`, so a support helper
        # that only looks at `name_template` sees a plain row and gives exactly the wrong advice —
        # which is what this test caught when it was first written against `name_template` alone.
        with client.app.state.sessions() as session:
            session.add(
                Collection(slug="named_row", name="Because you watched {top_seed}", name_template="", enabled=True)
            )
            session.commit()
        client.put(
            "/api/settings",
            json={"values": {"recommendations.refresh_days": 8, "recommendations.idle_hold_days": 8}},
        )
        _enable(client)

        payload = client.get("/api/support/row-schedule").json()
        row = next(r for r in payload["rows"] if r["slug"] == "named_row")

        assert row["rebuild_every_days"] == 1, "a row named after a watch rebuilds nightly"
        assert "named_row hold" not in payload["text"], "must not call a working hold a no-op"

    def test_the_default_rows_stale_template_column_is_ignored_as_the_engine_ignores_it(self, client):
        """The DEFAULT row renders from the GLOBAL `row.name_template`, not its own column — which
        `collections.py` notes "still carries a stale value" on older databases. Trusting that column
        reports a nightly cadence for a row the engine rebuilds every 8 days, and `due` then reads
        YES for ever."""
        with client.app.state.sessions() as session:
            session.query(Collection).filter(
                Collection.slug == "picked"
            ).one().name_template = "Because you watched {top_seed}"
            session.commit()
        client.put("/api/settings", json={"values": {"recommendations.refresh_days": 8}})
        _enable(client)

        row = next(r for r in client.get("/api/support/row-schedule").json()["rows"] if r["slug"] == "picked")

        assert row["rebuild_every_days"] == 8, "the default row follows the GLOBAL template, not its own column"

    def test_a_frozen_row_hold_is_reported_as_doing_nothing(self, client):
        """`refresh_days=0` never comes due, so the hold cannot fire — and it fell between both
        branches, so the block said nothing at all about it."""
        with client.app.state.sessions() as session:
            session.query(Collection).filter(Collection.slug == "picked").one().refresh_days = 0
            session.commit()
        client.put("/api/settings", json={"values": {"recommendations.idle_hold_days": 30}})
        _enable(client)

        text = client.get("/api/support/row-schedule").json()["text"]

        # The BRANCH-SPECIFIC wording, not just "no effect" — the other dead-hold branch says that
        # too, and it renders "the row already rebuilds every 0d … Raise the hold above 0d to use it",
        # which is nonsense advice this test would have passed straight over.
        assert "never rebuilds (frozen)" in text.lower()

    def test_a_frozen_row_reads_as_frozen_not_as_broken(self, client):
        """0 means "never refresh once built" — a deliberate pinned row. Reporting it as overdue for
        ever would send someone hunting a bug that is a setting."""
        with client.app.state.sessions() as session:
            session.query(Collection).filter(Collection.slug == "picked").one().refresh_days = 0
            session.commit()
        _enable(client)

        row = next(r for r in client.get("/api/support/row-schedule").json()["rows"] if r["slug"] == "picked")

        assert row["rebuild_every_days"] == 0
        assert row["due"] is False
        assert "never (frozen)" in client.get("/api/support/row-schedule").json()["text"]


class TestOperationalTools:
    def test_jobs_surfaces_a_failure_with_its_error(self, client):
        from shortlist.server.db.models import Job

        with client.app.state.sessions() as session:
            session.add(Job(kind="privacy_sync", status="failed", attempts=3, detail="gave up", error="boom"))
            session.commit()
        _enable(client)

        body = client.get("/api/support/jobs").json()
        assert body["failed"] == 1
        assert "FAILED" in body["text"] and "boom" in body["text"]

    def test_clocks_states_the_offset_rather_than_leaving_it_to_be_inferred(self, client, brisbane):
        """Every db timestamp is UTC and every log line is local. Reading one as the other inverts
        the order of events, so the offset is spelled out."""
        _enable(client)

        body = client.get("/api/support/clocks").json()

        assert body["offset_hours"] == 10
        local, utc = datetime.fromisoformat(body["local_now"]), datetime.fromisoformat(body["utc_now"])
        assert (local.utcoffset(), utc.utcoffset()) == (timedelta(hours=10), timedelta(0))
        assert abs(local - utc) < timedelta(minutes=1)
        assert "offset" in body["text"] and "UTC+10" in body["text"]

    def test_database_proves_the_schema_rather_than_trusting_the_head(self, client):
        """A migration that no-ops on a real database still stamps its version — this project has
        shipped exactly that — so tables are counted, not assumed."""
        _enable(client)
        whole = client.get("/api/support/database").json()
        assert whole["head"]
        assert whole["missing_tables"] == []
        assert whole["tables_present"] >= whole["tables_expected"]
        with client.app.state.sessions() as session:
            session.connection().exec_driver_sql("DROP TABLE watched_titles")
            session.commit()

        body = client.get("/api/support/database").json()

        assert body["missing_tables"] == ["watched_titles"]
        assert "PROBLEM" in body["text"] and "watched_titles" in body["text"]

    def test_config_never_renders_a_secret_only_whether_one_is_set(self, client, monkeypatch):
        """Rule 9. This text goes into a chat window, so a token must be unable to reach it even
        when the setting it lives in is being reported on."""
        monkeypatch.setenv("PLEX_TOKEN", "super-secret-value")
        with client.app.state.sessions() as session:
            SettingsStore(session, client.app.state.secrets).set("plex.token", "super-secret-value")
            session.commit()
        _enable(client)

        body = client.get("/api/support/config").json()

        assert "super-secret-value" not in body["text"]
        token_row = next(r for r in body["settings"] if r["key"] == "plex.token")
        assert token_row["secret"] is True and token_row["value"] == ""
        assert "(secret set)" in body["text"]


class TestExplainers:
    def test_why_here_reports_the_seed_and_source_behind_a_pick(self, client):
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(
                PickRow(
                    user_id=user.id,
                    tmdb_id=226637,
                    media_type="show",
                    rating_key=900,
                    rank=2,
                    collection_slug="picked",
                    library="TV Shows",
                    title="Teacup",
                    sources="tmdb_similar",
                    affinity=0.92,
                    seed_title="FROM",
                )
            )
            session.commit()
        _on_plex(client.app)
        _enable(client)

        body = client.get("/api/support/pick", params={"user": "sarah", "title": "Teacup"}).json()

        assert body["picks"][0]["seed_title"] == "FROM"
        assert "tmdb_similar" in body["text"] and "FROM" in body["text"]

    def test_why_missing_says_so_when_the_person_has_never_been_built(self, client):
        _enable(client)

        body = client.get("/api/support/missing", params={"user": "sarah", "title": "Dune"}).json()

        assert "never been built" in body["verdict"]

    def test_why_missing_says_a_title_no_source_proposed_was_never_suggested(self, client, mock_tmdb):
        _engine_traced_run(client.app, mock_tmdb)
        _enable(client)

        body = client.get("/api/support/missing", params={"user": "sarah", "title": "Paddington"}).json()

        assert body["verdict"].startswith("Never even suggested")
        assert body["hits"] == []

    def test_why_missing_says_so_when_the_title_is_actually_present(self, client):
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(
                PickRow(
                    user_id=user.id,
                    tmdb_id=1,
                    media_type="movie",
                    rating_key=1,
                    rank=3,
                    collection_slug="picked",
                    title="Dune",
                )
            )
            session.commit()
        _on_plex(client.app)
        _enable(client)

        assert (
            "It IS in their row"
            in client.get("/api/support/missing", params={"user": "sarah", "title": "Dune"}).json()["verdict"]
        )

    def test_the_funnel_names_the_stage_that_ate_the_row(self, client, mock_tmdb):
        """A short row has one cause per stage and they need different fixes; only the per-stage
        counts tell them apart."""
        _engine_traced_run(client.app, mock_tmdb)
        _enable(client)

        body = client.get("/api/support/funnel", params={"user": "sarah"}).json()

        stage = body["stages"][0]
        # "Dune" came from two sources and counts once.
        assert stage["pooled"] == 4
        assert stage["disposition"] == {
            "kept": 1,
            "already_watched": 1,
            "not_in_your_libraries": 1,
            "lost_ranking_cutoff": 1,
        }
        assert "already_watched" in body["text"]

    def test_the_funnel_names_each_row_that_got_nothing_and_why(self, client):
        with client.app.state.sessions() as session:
            session.query(Collection).filter(Collection.slug == "picked").update({"media": "movie"})
            user = session.query(User).filter(User.slug == "sarah").one()
            user.nickname = "Sal"
            SettingsStore(session, client.app.state.secrets).set("row.user_name", "username")
            run = Run(trigger="manual", status="ok", finished_at=datetime.now(UTC))
            session.add(run)
            session.flush()
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user.id,
                    status="ok",
                    rows_considered={"picked": "due"},
                    trace={"history": {"watched_by_library": {"TV Shows": {"movie": 0, "show": 3}}}},
                )
            )
            session.commit()
        _enable(client)

        body = client.get("/api/support/funnel", params={"user": "sarah"}).json()

        assert [row["reason"] for row in body["empty_rows"]] == ["no_movies"]
        assert body["row_user"] == "sarah", "their rows show the Plex username, whatever the owner calls them"
        assert "they have watched no films, and it is built from them" in " ".join(body["text"].split())
        assert "no_movies" not in body["text"]

    def test_ai_says_plainly_when_no_curator_is_configured(self, client):
        _enable(client)
        body = client.get("/api/support/ai", params={"user": "sarah"}).json()
        assert body["provider"] == "none"
        assert "No AI curator configured" in body["text"]

    def test_per_person_tools_404_on_an_unknown_username(self, client):
        _enable(client)
        for path, params in (
            ("/api/support/pick", {"user": "nobody", "title": "x"}),
            ("/api/support/missing", {"user": "nobody", "title": "x"}),
            ("/api/support/funnel", {"user": "nobody"}),
            ("/api/support/ai", {"user": "nobody"}),
        ):
            assert client.get(path, params=params).status_code == 404, path


class TestHistoryTools:
    def test_the_timeline_renders_local_time_and_says_so(self, client, brisbane):
        """Mixing UTC and local inverts the order of events. The timeline picks one and labels it."""
        with client.app.state.sessions() as session:
            session.add(Run(trigger="manual", status="ok", started_at=datetime(2026, 8, 5, 3, 0, tzinfo=UTC)))
            session.commit()
        _enable(client)

        body = client.get("/api/support/timeline").json()

        assert "times shown LOCAL (db stores UTC)" in body["text"]
        entry = next(e for e in body["entries"] if e["kind"] == "run")
        assert entry["at_utc"] == "2026-08-05T03:00:00+00:00"
        assert entry["at_local"] == "2026-08-05T13:00:00+10:00"
        assert "05 Aug 13:00" in body["text"]

    def test_settings_history_warns_when_a_change_postdates_the_last_build(self, client):
        """The pairing that answers the original bug report: the setting was right, the row simply
        had not rebuilt since it changed."""
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(
                PickRow(
                    user_id=user.id,
                    tmdb_id=1,
                    media_type="movie",
                    rating_key=1,
                    rank=1,
                    collection_slug="picked",
                    title="Built Before The Change",
                    created_at=datetime.now(UTC) - timedelta(days=2),
                )
            )
            session.commit()
        saved = client.put("/api/settings", json={"values": {"recommendations.watched_pct": 0.25}})
        assert saved.status_code == 200, saved.text
        _enable(client)

        body = client.get("/api/support/settings-history").json()

        change = next(c for c in body["changes"] if "recommendations.watched_pct" in c["change"])
        assert change["scope"] == "settings.change"
        assert change["who"]["via"] == "browser"
        # A flag, not the sentence: the prose WRAPS at 76 columns, so any assertion on a full
        # sentence is really an assertion about where the wrap lands. The marker is stable.
        assert body["change_after_last_build"] is True
        assert "NOTE:" in body["text"]


_SARAH = 555000100  # the `client` fixture's enabled person


def _plex_stubs(
    monkeypatch,
    *,
    tokens: dict[int, str] | Exception,
    sections: list[str] | Exception,
    home: list[dict] | None = None,
) -> None:
    """Stand in for plex.tv (share tokens, Home users) and for the PMS library list; an exception is raised."""

    def answer(value):
        def call(*_args):
            if isinstance(value, Exception):
                raise value
            return value

        return call

    plextv = _fake(
        PlexTvClient,
        shared_server_tokens=answer(tokens),
        home_users=answer(home or []),
        home_user_server_token=answer("switched-token"),
    )
    listed = (
        sections
        if isinstance(sections, Exception)
        else [SimpleNamespace(key=k, title=k, type="movie") for k in sections]
    )
    monkeypatch.setattr(connection_choices, "saved_plextv_client", lambda *_a: plextv)
    monkeypatch.setattr(
        connection_choices, "saved_plex_client", lambda _store: _fake(PlexClient, sections=answer(listed))
    )


class TestLivePlexTools:
    """Read-only, and each degrades into content rather than a 500 — Plex is unconfigured here."""

    def test_connection_flags_a_person_with_no_share_token(self, client, monkeypatch):
        """A refused library and a person who watches nothing produce the same empty watched set.
        Only this pairing separates them."""
        _plex_stubs(monkeypatch, tokens={}, sections=["1"])
        _enable(client)

        body = client.get("/api/support/connection").json()

        assert body["problems"] == ["sarah"]
        assert "1 person/people have no token" in body["text"]
        assert "not shared with them" in body["text"]  # the library is unread too

    def test_read_as_refuses_an_endpoint_that_is_not_on_the_allowlist(self, client):
        """An allowlist, never a free URL field: this container sits on someone's home network, so
        an arbitrary-URL fetcher behind owner auth is a port scanner with extra steps."""
        _enable(client)
        r = client.get("/api/support/read-as", params={"user": "sarah", "endpoint": "http://192.168.1.1/admin"})
        assert r.status_code == 400
        assert "Unknown check" in r.json()["detail"]

    def test_read_as_does_not_echo_the_owners_filesystem_layout(self, client, monkeypatch):
        """`/library/sections` returns a `<Location path=…>` per library, and this response sits behind
        a Copy button. A storage layout is routinely named after a person (`/Users/johnsmith/Media`),
        and it answers nothing this tool asks — which is whose token can read which library."""

        xml = (
            '<MediaContainer size="1" machineIdentifier="0123456789abcdef0123456789abcdef01234567">'
            '<Directory key="1" title="Movies"><Location id="1" path="/Users/johnsmith/Media/Movies"/>'
            '</Directory><Video><Part file="/Users/johnsmith/Media/Movies/Heat.mkv"/></Video>'
            "</MediaContainer>"
        )
        monkeypatch.setattr(httpx, "get", lambda *_a, **_k: httpx.Response(200, text=xml))
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", "http://pms:32400")
            store.set("plex.token", "owner-token")
            session.query(User).filter(User.slug == "sarah").update({"user_type": "owner"})
            session.commit()
        _enable(client)

        body = client.get("/api/support/read-as", params={"user": "sarah", "endpoint": "libraries"}).json()

        for field in ("body", "text"):
            assert "johnsmith" not in body[field], field
            assert "/Media/Movies" not in body[field], field
        assert 'path="<path>"' in body["body"], body["body"]
        assert 'file="<path>"' in body["body"]
        assert "Movies" in body["body"], "the library TITLE is the diagnostic part and must survive"

    def test_read_as_refuses_when_no_token_exists_rather_than_reading_as_the_owner(self, client, monkeypatch):
        """Silently falling back to the owner's token would answer a DIFFERENT question and look
        like it worked — the exact confusion the tool exists to end."""
        # Plex connected, so the missing TOKEN is what refuses this rather than the missing server.
        _plex_stubs(monkeypatch, tokens={}, sections=["1"])
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", "http://pms:32400")
            store.set("plex.token", "owner-token")
            session.commit()
        _enable(client)

        r = client.get("/api/support/read-as", params={"user": "sarah", "endpoint": "libraries"})

        assert r.status_code == 409
        assert "No share token" in r.json()["detail"]

    @staticmethod
    def _shared_person_can_be_read(client, monkeypatch) -> list[tuple[str, dict]]:
        """sarah is a shared account with her own token; returns every request the tool sends."""
        sent: list[tuple[str, dict]] = []

        def get(url, **kwargs):
            sent.append((url, kwargs["headers"]))
            return httpx.Response(200, text='<MediaContainer totalSize="3"/>')

        monkeypatch.setattr(httpx, "get", get)
        monkeypatch.setattr(
            connection_choices,
            "saved_plextv_client",
            lambda _store, _mid: _fake(PlexTvClient, shared_server_tokens=lambda: {555000100: "sarah-token"}),
        )
        monkeypatch.setattr(
            connection_choices,
            "saved_plex_client",
            lambda _store: _fake(PlexClient, sections=lambda: [SimpleNamespace(key="1", title="Movies", type="movie")]),
        )
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", "http://pms:32400")
            store.set("plex.token", "owner-token")
            session.commit()
        _enable(client)
        return sent

    def test_read_as_sends_that_persons_token_and_not_the_owners(self, client, monkeypatch):
        sent = self._shared_person_can_be_read(client, monkeypatch)

        r = client.get("/api/support/read-as", params={"user": "sarah", "endpoint": "watched-movies", "section": "1"})

        assert r.status_code == 200, r.text
        ((url, headers),) = sent
        assert url == "http://pms:32400/library/sections/1/all?type=1&includeGuids=1&unwatched=0"
        assert headers["X-Plex-Token"] == "sarah-token"

    def test_read_as_sends_nothing_for_a_library_plex_did_not_list(self, client, monkeypatch):
        sent = self._shared_person_can_be_read(client, monkeypatch)

        r = client.get("/api/support/read-as", params={"user": "sarah", "endpoint": "watched-movies", "section": "99"})

        assert r.status_code == 400
        assert "Pick a library" in r.json()["detail"]
        assert sent == []

    def test_sharing_reports_an_unreachable_plex_as_content(self, client):
        _enable(client)
        body = client.get("/api/support/sharing").json()
        assert body["accounts"] == []
        assert "COULD NOT READ" in body["text"]

    def test_drift_refuses_to_call_anything_missing_when_plex_could_not_be_read(self, client):
        """The most alarming possible false alarm: an unread server reported as an empty one would
        mark every delivered row as missing."""
        from shortlist.server.db.models import Delivery

        with client.app.state.sessions() as session:
            session.add(
                Delivery(collection_slug="picked", user_slug="sarah", library_key="1", rating_key=555, title="x")
            )
            session.commit()
        _enable(client)

        body = client.get("/api/support/drift").json()

        assert body["error"]
        assert body["missing_on_plex"] == []
        assert "No comparison made, because Plex could not be read" in body["text"]

    def test_drift_reports_a_delivered_row_that_is_not_on_the_server(self, client, monkeypatch):
        """The bug class this targets: the database records a change that never reached Plex."""

        monkeypatch.setattr(
            connection_choices,
            "saved_plex_client",
            lambda _store: _fake(
                PlexClient,
                list_owned_collections=lambda: [{"rating_key": 999, "title": "Other", "label": "shortlist_x"}],
                owned_row_surfaces=lambda *_a, **_k: [
                    {"rating_key": 999, "title": "Other", "label": "shortlist_x", "marked": True}
                ],
            ),
        )
        with client.app.state.sessions() as session:
            from shortlist.server.db.models import Delivery

            session.add(
                Delivery(collection_slug="picked", user_slug="sarah", library_key="1", rating_key=555, title="x")
            )
            session.commit()
        _enable(client)

        body = client.get("/api/support/drift").json()

        assert [m["row"] for m in body["missing_on_plex"]] == ["picked"]
        assert body["orphans_on_plex"][0]["title"] == "Other"
        assert "MISSING on Plex: picked for sarah" in body["text"]


class TestSurfacesAnswersWhoCanSeeWhichRow:
    """Issue #75: the admin could see another user's row and nothing in the app could say why.

    The owner has no share filter (plex-safety rule 5), so a row's own promotion flags are the only
    thing keeping it off their screen — and no tool reported those flags.
    """

    @staticmethod
    def _surfaces(monkeypatch, rows):

        monkeypatch.setattr(
            connection_choices,
            "saved_plex_client",
            lambda _store: _fake(
                PlexClient,
                owned_row_surfaces=lambda *_a, **_k: rows,
                list_owned_collections=lambda *_a, **_k: [],
                owned_collections=lambda *_a, **_k: {},
            ),
        )

    @staticmethod
    def _owner(client):
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "mike").one()
            user.user_type, user.enabled = "owner", True
            session.commit()

    @staticmethod
    def _row(label, **flags):
        base = {
            "library": "Movies",
            "library_key": "1",
            "title": f"Picked for You [acct {abs(hash(label)) % 999}]",
            "label": label,
            "marked": True,
            "rating_key": 555,
            "recommended": False,
            "own_home": False,
            "shared_home": True,
        }
        return base | flags

    def test_someone_elses_row_on_the_owners_home_is_called_a_bug(self, client, monkeypatch):
        """The invariant. No setting makes this correct: the owner cannot be filtered, so a
        non-owner's row claiming `promotedToOwnHome` is visible to them with nothing able to hide it."""
        self._owner(client)
        self._surfaces(monkeypatch, [self._row("shortlist_sarah", own_home=True)])
        _enable(client)

        body = client.get("/api/support/surfaces").json()

        assert len(body["on_owner_home"]) == 1
        assert "BUG: 1 row(s) that are not yours sit on YOUR Home screen." in body["text"]

    def test_the_owners_own_row_on_their_home_is_fine(self, client, monkeypatch):
        self._owner(client)
        self._surfaces(monkeypatch, [self._row("shortlist_mike", own_home=True)])
        _enable(client)

        body = client.get("/api/support/surfaces").json()

        assert body["on_owner_home"] == []
        assert "BUG:" not in body["text"]

    def test_a_shared_row_may_sit_on_the_owners_home(self, client, monkeypatch):
        """A shared row is ONE public collection for everybody, so the owner's Home is a legitimate
        placement for it — flagging it would be crying wolf on a correct server."""
        from shortlist.engine.models import SHARED_LABEL_PREFIX

        self._owner(client)
        self._surfaces(monkeypatch, [self._row(f"{SHARED_LABEL_PREFIX}popular", own_home=True)])
        _enable(client)

        body = client.get("/api/support/surfaces").json()

        assert body["on_owner_home"] == []

    def test_a_recommended_row_is_explained_not_blamed(self, client, monkeypatch):
        """The other half of #75, and it is NOT a bug: Plex has one Recommended flag per collection
        and the owner has no filter, so a row set to show on everyone else's library shelf lands on
        the owner's too. The tool must say that is a settings change, not a fault."""
        self._owner(client)
        self._surfaces(monkeypatch, [self._row("shortlist_sarah", recommended=True)])
        _enable(client)

        body = client.get("/api/support/surfaces").json()

        assert len(body["on_owner_shelf"]) == 1
        assert body["on_owner_home"] == []
        assert "BUG" not in body["text"]
        assert "Recommended flag per collection" in body["text"]

    def test_a_collection_of_ours_with_no_label_is_called_out(self, client, monkeypatch):
        """Issue #76's shape: nothing can hide an unlabelled row, and the next run's sweep deletes it
        as an orphan."""
        self._owner(client)
        self._surfaces(monkeypatch, [self._row("", marked=True)])
        _enable(client)

        body = client.get("/api/support/surfaces").json()

        assert len(body["unlabelled"]) == 1
        assert "carry NO label" in body["text"]

    def test_drift_distinguishes_deleted_rows_from_unreadable_labels(self, client, monkeypatch):
        """Both used to report `on plex: 0`. A reporter read that as "my rows were deleted" when the
        rows were there and only their labels were invisible (issue #76)."""

        monkeypatch.setattr(
            connection_choices,
            "saved_plex_client",
            lambda _store: _fake(
                PlexClient,
                # Ours by marker alone, which the client lists with an empty label.
                list_owned_collections=lambda *_a, **_k: [{"rating_key": 1, "title": "Mine", "label": ""}],
                owned_row_surfaces=lambda *_a, **_k: [self._row("", marked=True)],  # but it is there
            ),
        )
        _enable(client)

        body = client.get("/api/support/drift").json()

        assert body["plex_count"] == 0
        assert body["marked_count"] == 1
        assert "lost their label" in body["text"]


#: Every no-argument tool with a text block, each held to the paste width below.
ALL_TOOLS = [
    "/api/support/health",
    "/api/support/libraries",
    "/api/support/rows",
    "/api/support/row-schedule",
    "/api/support/jobs",
    "/api/support/clocks",
    "/api/support/database",
    "/api/support/config",
    "/api/support/timeline",
    "/api/support/settings-history",
    "/api/support/connection",
    "/api/support/sharing",
    "/api/support/surfaces",
    "/api/support/drift",
    "/api/support/errors",
    "/api/support/runs",
]


class TestEveryToolIsGatedAndFormatted:
    def test_every_tool_requires_the_owner_and_support_mode(self):
        """Read from the route table, so a tool added later is covered the day it is written."""
        switches = {"/support/status", "/support/enable", "/support/disable"}
        routes = [*support_api._mode.routes, *support_api._tool.routes]
        tools = [route for route in routes if route.path not in switches]

        ungated = [
            route.path
            for route in tools
            if not {require_owner, require_support_mode} <= {d.call for d in route.dependant.dependencies}
        ]

        assert ungated == []
        # A walk that found nothing would pass the line above.
        assert len(tools) >= 26

    def test_every_tool_is_stamped_terminated_and_narrow_enough_to_paste(self, client):
        """Both destinations wrap or truncate wide text, which destroys the column alignment that
        makes these readable at a glance."""
        _enable(client)
        for path in ALL_TOOLS:
            text = client.get(path).json()["text"]
            assert text.startswith("=== Shortlist support ·"), path
            assert text.rstrip().endswith("=== end ==="), path
            for line in text.splitlines():
                assert len(line) <= 76, f"{path}: {line!r}"

    def test_the_bundle_survives_one_tool_failing(self, client, monkeypatch):
        """The bundle is most wanted when something is broken, which is exactly when a tool may
        raise. One bad section must cost its own section and not the file."""
        import shortlist.server.api.support as support

        def boom(_request):
            raise RuntimeError("kaboom")

        monkeypatch.setattr(support, "drift", boom)
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert "THIS SECTION FAILED: RuntimeError: kaboom" in text
        assert "=== Shortlist support · health ===" in text  # the rest still rendered


class TestNoSecretCanReachACopyBlock:
    """Rule 9, enforced centrally rather than trusted to each tool.

    No tool renders a token deliberately — but these blocks quote EXCEPTION MESSAGES, and an HTTP
    client's error carries the URL it called. One library that puts a credential in a query string,
    now or later, would paste it into a chat window.
    """

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("GET https://plex.tv/api?X-Plex-Token=abc123 failed", "X-Plex-Token=REDACTED"),
            ("http://pms:32400/x?token=deadbeef", "token=REDACTED"),
            ("http://radarr/api?apikey=zzz&x=1", "apikey=REDACTED"),
            ("...api_key=hunter2...", "api_key=REDACTED"),
            # The quoted, colon and dict-repr forms an HTTP client actually produces. All three
            # slipped through the first pattern, which only matched `key=value`.
            ('BadRequest: (401); X-Plex-Token="abc123"', 'X-Plex-Token="REDACTED"'),
            ("X-Plex-Token: abc123", "X-Plex-Token: REDACTED"),
            ("{'X-Plex-Token': 'sk-abc123'}", "'X-Plex-Token': 'REDACTED'"),
            ("api-key=hunter2", "api-key=REDACTED"),
        ],
    )
    def test_credential_shaped_query_params_are_stripped(self, raw, expected):
        from shortlist.server.api.support_report import Block

        rendered = Block("t").line(raw).render()

        assert expected in rendered
        for secret in ("abc123", "deadbeef", "zzz", "hunter2", "sk-abc123"):
            assert secret not in rendered

    def test_the_scrubber_applies_to_labels_and_table_cells_too(self):
        """Applied in `Block`, not at each call site, so a tool added later cannot forget it."""
        from shortlist.server.api.support_report import Block

        rendered = Block("t").kv("error", "boom at ?token=leaky").table(["a"], [["?apikey=alsoleaky"]], [40]).render()

        assert "leaky" not in rendered and "alsoleaky" not in rendered

    def test_the_json_error_fields_are_scrubbed_too_not_only_the_copy_block(self, client, monkeypatch):
        """The page prints `checks[].detail` and `error` on screen verbatim, so a credential in a JSON
        field is just as exposed as one in the block — and the block-only guard read as if it covered
        everything.
        """

        def explode(_store):
            raise RuntimeError("Client error for url 'https://plex.tv/x?X-Plex-Token=SEKRIT'")

        monkeypatch.setattr(connection_choices, "saved_plex_client", explode)
        _enable(client)

        health = client.get("/api/support/health").json()
        libraries = client.get("/api/support/libraries").json()

        assert "SEKRIT" not in json.dumps(health), "a health probe's detail reaches the page raw"
        assert "SEKRIT" not in json.dumps(libraries), "so does an error field"
        assert "SEKRIT" not in health["text"] and "SEKRIT" not in libraries["text"]


class TestSharingCountsLabelsNotClauses:
    """`merge_label_excludes` unions EVERY shortlist label into a single `label!=` condition. Splitting
    on `|` and calling a whole clause "ours" therefore (a) counted 2 exclusions on a server hiding
    forty rows, so the tool could not answer "is every row hidden from this person" — the load-bearing
    check now that the automatic Privacy Check is gone — and (b) reported the owner's own `label!=Kids`
    restriction as something Shortlist had added.
    """

    @staticmethod
    def _accounts(monkeypatch, filters_by_user: dict[str, dict[str, str]]):

        import shortlist.server.api.support as support

        users = [
            SimpleNamespace(username=name, id=1000 + i, filters=filters)
            for i, (name, filters) in enumerate(filters_by_user.items())
        ]
        monkeypatch.setattr(
            connection_choices,
            "saved_plextv_client",
            lambda _store, _mid: _fake(PlexTvClient, list_users=lambda: users),
        )
        monkeypatch.setattr(support, "_machine_id", lambda _session: "m1")

    def test_every_label_is_counted_not_the_clause_it_shares(self, client, monkeypatch):
        # The exact string `merge_label_excludes` produces: one condition, many labels, and a
        # pre-existing foreign label sitting in the same one.
        self._accounts(
            monkeypatch,
            {
                "sarah": {
                    "filterMovies": "label!=Kids,shortlist_mike,shortlist_dan,shortlist_ana",
                    "filterTelevision": "label!=shortlist_mike,shortlist_dan,shortlist_ana",
                }
            },
        )
        # `zoe` exists on the server and is NOT in sarah's filter, so the per-account detail line
        # prints — which is what carries the count being asserted.
        _rows_on_plex(monkeypatch, ["mike", "dan", "ana", "zoe"])
        _enable(client)

        row = client.get("/api/support/sharing").json()["accounts"][0]

        assert row["shortlist_excludes"] == ["shortlist_ana", "shortlist_dan", "shortlist_mike"]
        assert "hides 3 of 4" in client.get("/api/support/sharing").json()["text"]

    def test_a_kept_shared_row_exclude_is_not_reported_as_a_failed_removal(self, client, monkeypatch):
        """`clear_our_excludes` deliberately KEEPS a restricted shared row's exclude on a left-alone
        account — it is the only thing hiding that row from someone outside its audience. This
        report's split was matching on `shortlist_`, which `shortlist__shared_` also starts with, so
        that correct state printed as "the removal has not gone through" on every report, for ever.
        Which is worse than noise: it makes the genuinely stuck case — a plex.tv 422 that really did
        leave our excludes behind — indistinguishable from the normal one.
        """
        from shortlist.server.db.models import User

        self._accounts(
            monkeypatch,
            {"sarah": {"filterMovies": "label!=shortlist__shared_date_night", "filterTelevision": ""}},
        )
        _rows_on_plex(monkeypatch, ["mike"])
        _enable(client)
        with client.app.state.sessions() as session:
            sarah = session.query(User).filter_by(username="sarah").one()
            sarah.plex_account_id = 1000  # the id the faked plex.tv account above carries
            sarah.manage_sharing = False
            session.commit()

        text = client.get("/api/support/sharing").json()["text"]

        assert "The removal has not gone through" not in text
        assert "Left alone by choice" in text

    def test_a_trimmed_account_is_not_a_problem_and_its_group_excludes_are_not_other_conditions(
        self, client, monkeypatch
    ):

        from shortlist.engine.models import OwnedRow
        from shortlist.engine.plex.privacy import group_excludes, row_group_labels
        from shortlist.server.db.models import User

        excludes = ",".join(sorted(group_excludes(3)))
        self._accounts(monkeypatch, {"sarah": {"filterMovies": f"label!={excludes}", "filterTelevision": ""}})
        owned = {
            "mike": OwnedRow(
                label="Shortlist_mike",
                section_types={"movie"},
                rating_keys=[1],
                group_labels=[frozenset(row_group_labels(4))],
                section_keys=["1"],
            )
        }
        monkeypatch.setattr(
            connection_choices,
            "saved_plex_client",
            lambda _store: _fake(
                PlexClient, owned_collections=lambda: owned, owned_row_surfaces=lambda flags=False: []
            ),
        )
        _enable(client)
        with client.app.state.sessions() as session:
            sarah = session.query(User).filter_by(username="sarah").one()
            sarah.plex_account_id = 1000
            sarah.group_code = 3
            sarah.group_verified_code = 3
            session.commit()

        body = client.get("/api/support/sharing").json()

        assert body["missing_excludes_for"] == []
        assert "PROBLEM" not in body["text"]
        assert body["accounts"][0]["other_conditions"] == []

    def test_group_excludes_left_behind_on_a_left_alone_account_are_reported_as_held(self, client, monkeypatch):
        from shortlist.engine.plex.privacy import group_excludes
        from shortlist.server.db.models import User

        excludes = ",".join(sorted(group_excludes(3)))
        self._accounts(monkeypatch, {"sarah": {"filterMovies": f"label!={excludes}", "filterTelevision": ""}})
        _rows_on_plex(monkeypatch, ["mike"])
        _enable(client)
        with client.app.state.sessions() as session:
            sarah = session.query(User).filter_by(username="sarah").one()
            sarah.plex_account_id = 1000
            sarah.manage_sharing = False
            session.commit()

        text = client.get("/api/support/sharing").json()["text"]

        assert "The removal has not gone through" in text

    def test_a_per_person_exclude_left_behind_IS_reported(self, client, monkeypatch):
        """The other half of the same split: a left-alone account still carrying a per-person exclude
        means the removal is genuinely owed, and saying so is the whole point of the block."""
        from shortlist.server.db.models import User

        self._accounts(
            monkeypatch,
            {"sarah": {"filterMovies": "label!=shortlist__shared_date_night,shortlist_mike", "filterTelevision": ""}},
        )
        _rows_on_plex(monkeypatch, ["mike"])
        _enable(client)
        with client.app.state.sessions() as session:
            sarah = session.query(User).filter_by(username="sarah").one()
            sarah.plex_account_id = 1000  # the id the faked plex.tv account above carries
            sarah.manage_sharing = False
            session.commit()

        text = client.get("/api/support/sharing").json()["text"]

        assert "The removal has not gone through" in text
        assert "shortlist_mike" in text
        assert "shortlist__shared_date_night" not in text.split("has not gone through")[1]

    def test_a_foreign_label_in_our_clause_is_not_attributed_to_shortlist(self, client, monkeypatch):
        """The owner's own restriction, sharing the condition we merged into. Reporting it as ours
        would send someone hunting for a Shortlist bug in their own configuration."""
        self._accounts(
            monkeypatch,
            {"sarah": {"filterMovies": "label!=Kids,shortlist_mike|contentRating!=R"}},
        )
        _enable(client)

        row = client.get("/api/support/sharing").json()["accounts"][0]

        assert row["shortlist_excludes"] == ["shortlist_mike"]
        assert any("Kids" in c for c in row["other_conditions"]), row["other_conditions"]
        assert any("contentRating" in c for c in row["other_conditions"])

    def test_a_healthy_server_gets_a_summary_not_a_line_per_account(self, client, monkeypatch):
        """Measured on a real 50-user server: printing every account made this section 446 lines of a
        779-line report — 57% of it, saying "fine" fifty times. That pushed the report past what a
        chat message holds and buried the two lines that mattered."""
        self._accounts(
            monkeypatch,
            {name: {"filterMovies": "label!=shortlist_other"} for name in ("a", "b", "c", "d", "e")},
        )
        with client.app.state.sessions() as session:
            # Exactly one person has a row, and every account hides it — so nothing is missing and
            # the block has nothing per-account to say.
            for existing in session.query(User).all():
                existing.enabled = False
            session.add(User(plex_account_id=99, username="other", slug="other", enabled=True))
            session.commit()
        _rows_on_plex(monkeypatch, ["other"])
        _enable(client)

        body = client.get("/api/support/sharing").json()

        assert body["missing_excludes_for"] == []
        assert "5 of 5 accounts hide every other person's row." in body["text"]
        # No per-account detail when there is nothing to say about any of them.
        assert len(body["text"].splitlines()) < 12, body["text"]

    def test_a_person_missing_an_exclusion_is_named_along_with_the_row_they_can_see(self, client, monkeypatch):
        """The question the tool exists for, and it must name the ROW, not just count.

        The expectation comes from OUR roster of enabled users, never from `len(accounts) - 1`. That
        arithmetic is wrong in both directions: the owner has a row but is absent from the plex.tv
        roster (`list_users` returns shared + Home users only), and a disabled user is in the roster
        with no row. Either way the highest-stakes tool in the app would be crying wolf.
        """
        with client.app.state.sessions() as session:
            for slug, account_id in (("mike", 1001), ("dan", 1002)):
                existing = session.query(User).filter(User.slug == slug).one_or_none()
                if existing is None:
                    session.add(User(plex_account_id=account_id, username=slug, slug=slug, enabled=True))
                else:
                    existing.plex_account_id, existing.enabled = account_id, True
            session.query(User).filter(User.slug == "sarah").one().plex_account_id = 1000
            session.commit()

        self._accounts(
            monkeypatch,
            {
                "sarah": {"filterMovies": "label!=shortlist_mike,shortlist_dan"},
                "mike": {"filterMovies": "label!=shortlist_sarah,shortlist_dan"},
                # dan is missing sarah's — a row of hers is visible to him.
                "dan": {"filterMovies": "label!=shortlist_mike"},
            },
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike", "dan"])
        _enable(client)

        body = client.get("/api/support/sharing").json()

        assert body["missing_excludes_for"] == ["dan"]
        dan = next(a for a in body["accounts"] if a["user"] == "dan")
        assert dan["missing"] == ["shortlist_sarah"]
        assert "NOT HIDDEN: shortlist_sarah" in body["text"]
        assert "PROBLEM: these people can see a row that is not theirs: dan" in body["text"]
        # And nobody is told to hide their OWN row — that would hide them from it permanently.
        assert all(f"shortlist_{a['user']}" not in a["should_hide"] for a in body["accounts"])

    def test_an_enabled_user_absent_from_the_plex_roster_still_counts(self, client, monkeypatch):
        """The OWNER is the real case: they have a row, and `list_users` never returns them. Counting
        `len(accounts) - 1` reported a correctly-configured server as short by exactly one."""
        with client.app.state.sessions() as session:
            owner = session.query(User).filter(User.slug == "mike").one()
            owner.enabled, owner.user_type, owner.plex_account_id = True, "owner", 999
            session.query(User).filter(User.slug == "sarah").one().plex_account_id = 1000
            session.commit()

        # Only sarah is in the roster; the owner (mike) is not — but mike has a row.
        self._accounts(monkeypatch, {"sarah": {"filterMovies": "label!=shortlist_mike"}})
        _rows_on_plex(monkeypatch, ["mike"])
        _enable(client)

        body = client.get("/api/support/sharing").json()

        sarah = body["accounts"][0]
        assert sarah["should_hide"] == ["shortlist_mike"], "the owner's row must be expected"
        assert sarah["missing"] == []
        assert body["missing_excludes_for"] == [], "a correct server must not be reported as short"

    def test_an_exclusion_written_percent_encoded_is_not_reported_missing(self, client, monkeypatch):
        """This report must decide "is that label present" exactly the way the engine does.

        plex.tv stores filter strings byte-for-byte, so a value comes back in whatever encoding the
        last writer used, and `privacy` therefore compares them URL-DECODED (issue #77). This tool
        compared raw — so an excluded label written in the encoded form read as absent here, and the
        one question the report exists to answer ("can anyone see a row that isn't theirs") would be
        answered with a leak that isn't there. Our own slugs are `[a-z0-9_]` and never need encoding,
        which is what keeps this latent rather than live; the two comparisons still must not disagree.
        """
        with client.app.state.sessions() as session:
            session.query(User).filter(User.slug == "sarah").one().plex_account_id = 1000
            session.commit()

        self._accounts(monkeypatch, {"sarah": {"filterMovies": "label!=%73hortlist_mike"}})
        _rows_on_plex(monkeypatch, ["mike"])
        _enable(client)

        body = client.get("/api/support/sharing").json()

        sarah = next(a for a in body["accounts"] if a["user"] == "sarah")
        assert sarah["missing"] == []
        assert body["missing_excludes_for"] == []

    def test_an_enabled_user_with_no_row_yet_is_not_reported_as_a_leak(self, client, monkeypatch):
        """Issue #76. The engine only excludes labels it FOUND on the PMS, so a user who has never
        received a row (cold start, zero picks, a delivery that failed) has no label in anybody's
        filter — correctly. Expecting one made every single account read as short, and this tool
        told a reporter `0 of 19 accounts hide every row` on a server that was fine. One of their
        servers had 13 of 24 users sitting on picks=0.
        """
        with client.app.state.sessions() as session:
            for slug, account_id in (("mike", 1001), ("ghost", 1002)):
                existing = session.query(User).filter(User.slug == slug).one_or_none()
                if existing is None:
                    session.add(User(plex_account_id=account_id, username=slug, slug=slug, enabled=True))
                else:
                    existing.plex_account_id, existing.enabled = account_id, True
            session.query(User).filter(User.slug == "sarah").one().plex_account_id = 1000
            session.commit()

        # sarah hides mike's row — the only row that exists. `ghost` is enabled but has none.
        self._accounts(monkeypatch, {"sarah": {"filterMovies": "label!=shortlist_mike"}})
        _rows_on_plex(monkeypatch, ["mike"])
        _enable(client)

        body = client.get("/api/support/sharing").json()

        assert body["missing_excludes_for"] == [], "a user with no row must not be expected in a filter"
        sarah = next(a for a in body["accounts"] if a["user"] == "sarah")
        assert "shortlist_ghost" not in sarah["should_hide"]
        assert sarah["missing"] == []
        assert "1 of 1 accounts hide every other person's row." in body["text"]

    def test_a_plex_read_that_failed_is_not_reported_as_a_healthy_server(self, client, monkeypatch):
        """The fail-safe half: with no list of rows, every account trivially hides all zero of them.
        Printing `N of N accounts hide every row` off a failed read is the most reassuring possible
        lie, on the tool whose whole job is catching a leak."""

        def boom(_store):
            raise RuntimeError("PMS unreachable")

        self._accounts(monkeypatch, {"sarah": {"filterMovies": "label!=shortlist_mike"}})
        monkeypatch.setattr(connection_choices, "saved_plex_client", boom)
        _enable(client)

        body = client.get("/api/support/sharing").json()

        assert body["rows_error"]
        assert "COULD NOT READ THE ROWS ON PLEX" in body["text"]
        assert "hide every other person's row" not in body["text"]

    def test_rows_that_lost_their_labels_are_not_reported_as_nothing_to_hide(self, client, monkeypatch):
        """The state issue #76's reporter was actually in, and the most reassuring possible lie.

        A label read that SUCCEEDS and returns nothing looks identical to a server with no rows. But
        rows that exist without labels are visible to EVERYONE — no `label!=` can match them — so
        printing "there is nothing for anyone to hide" is exactly backwards. The title marker is
        independent of the label, so the two disagreeing says which of the two is true.
        """

        monkeypatch.setattr(
            connection_choices,
            "saved_plex_client",
            lambda _store: _fake(
                PlexClient,
                owned_collections=lambda: {},  # no LABELS came back...
                owned_row_surfaces=lambda *_a, **_k: [{"marked": True}, {"marked": True}],  # ...but rows are there
            ),
        )
        self._accounts(monkeypatch, {"sarah": {"filterMovies": ""}})
        _enable(client)

        body = client.get("/api/support/sharing").json()

        assert body["rows_error"], "an empty read beside marked rows is UNKNOWN, not 'nothing to hide'"
        assert "2 collection(s) are ours by title but carry no label" in body["rows_error"]
        assert "no per-person rows exist" not in body["text"].lower()
        assert "COULD NOT READ THE ROWS ON PLEX" in body["text"]

    def test_no_rows_on_the_server_says_so_rather_than_claiming_health(self, client, monkeypatch):
        """A fresh install, or the window right after an uninstall — nothing exists to hide yet."""
        self._accounts(monkeypatch, {"sarah": {"filterMovies": ""}})
        _rows_on_plex(monkeypatch, [])
        _enable(client)

        body = client.get("/api/support/sharing").json()

        assert body["rows_on_plex"] == []
        assert "No per-person rows exist on Plex yet" in body["text"]

    def test_a_shared_row_is_not_something_every_account_must_hide(self, client, monkeypatch):
        """Shared rows are public (or audience-scoped) by design and are deliberately NOT excluded
        from everyone, so counting them here would report every account as leaking one."""

        from shortlist.engine.models import SHARED_LABEL_PREFIX, OwnedRow

        owned = {
            "mike": OwnedRow(label="shortlist_mike", section_types={"movie"}),
            "_shared_popular": OwnedRow(label=f"{SHARED_LABEL_PREFIX}popular"),
        }
        monkeypatch.setattr(
            connection_choices, "saved_plex_client", lambda _store: _fake(PlexClient, owned_collections=lambda: owned)
        )
        with client.app.state.sessions() as session:
            mike = session.query(User).filter(User.slug == "mike").one()
            mike.plex_account_id, mike.enabled = 1001, True
            session.query(User).filter(User.slug == "sarah").one().plex_account_id = 1000
            session.commit()
        self._accounts(monkeypatch, {"sarah": {"filterMovies": "label!=shortlist_mike"}})
        _enable(client)

        body = client.get("/api/support/sharing").json()

        assert body["rows_on_plex"] == ["shortlist_mike"]
        assert body["missing_excludes_for"] == []

    def test_an_unparseable_filter_is_reported_rather_than_mis_attributed(self, client, monkeypatch):
        """The engine refuses to rewrite a filter it cannot fully represent; this refuses to judge one."""
        self._accounts(monkeypatch, {"sarah": {"filterMovies": "garbage-with-no-operator"}})
        _enable(client)

        row = client.get("/api/support/sharing").json()["accounts"][0]

        assert row["shortlist_excludes"] == []
        assert any("unparseable" in c for c in row["other_conditions"])


class TestTitleGroupingEdgeCases:
    def test_two_unidentified_watched_titles_do_not_merge(self, client):
        """`WatchedTitle.tmdb_id` is nullable, and a bare `or 0` fallback would collapse every
        un-identified row for one person into a single group — the merge-two-titles bug in miniature.
        Unreachable today (the watch cache only stores rows carrying a `tmdb://` guid), asserted
        because the cost of being wrong here is a false verdict."""
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            for rating_key, title in ((11, "Mystery One"), (12, "Mystery Two")):
                session.add(
                    WatchedTitle(
                        user_id=user.id,
                        section_key="1",
                        rating_key=rating_key,
                        tmdb_id=None,
                        media_type="show",
                        title=title,
                        watch_count=1,
                        viewed_leaf_count=1,
                        leaf_count=10,
                    )
                )
            session.commit()
        _enable(client)

        rows = client.get("/api/support/title", params={"q": "Mystery"}).json()["rows"]

        assert sorted(r["title"] for r in rows) == ["Mystery One", "Mystery Two"]
        # And an absent id is reported as absent, not as TMDB id 0.
        assert all(r["tmdb_id"] is None for r in rows)


class TestTimelineShowsSignalNotItsOwnFootprints:
    def test_the_diagnostics_own_read_events_are_excluded(self, client):
        """Every check writes a `support.read` audit row, so within one support session they outnumbered
        everything else and the tool that answers "what has been happening" showed nothing but the
        fact that someone had been looking. The audit rows still exist — they are just not what this
        question is asking.
        """
        _enable(client)
        for path in ("/api/support/health", "/api/support/rows", "/api/support/jobs"):
            client.get(path)

        body = client.get("/api/support/timeline").json()

        assert body["entries"], "the timeline came back empty"
        assert all("support.read" not in e["what"] for e in body["entries"]), body["entries"]
        # Switching the mode IS a state change, and rare — it stays.
        assert any("support.enable" in e["what"] for e in body["entries"])

    def test_an_event_reads_as_words_not_a_python_dict(self, client):
        """`str(message)` renders `{'user': 'sarah'}`, which is noise to someone who has never seen
        this app's internals."""
        with client.app.state.sessions() as session:
            session.add(Event(scope="privacy.sync", level="info", message={"user": "sarah", "added": 3}))
            session.commit()
        _enable(client)

        entries = client.get("/api/support/timeline").json()["entries"]

        privacy = next(e for e in entries if "privacy.sync" in e["what"])
        assert privacy["what"] == "privacy.sync user=sarah", privacy["what"]


class TestSuggestions:
    """Type-ahead for the checks that take a name. A username typed from memory is the commonest way
    a check comes back empty — and empty is indistinguishable from "nothing is wrong"."""

    def test_offers_every_person_and_the_titles_worth_asking_about(self, client):
        _seed_teacup(client.app, viewed=2, total=8, delivered=True)
        _enable(client)

        body = client.get("/api/support/suggestions").json()

        assert "sarah" in [p["slug"] for p in body["people"]]
        assert "Teacup" in body["titles"]

    def test_disabled_people_are_offered_too_but_ranked_after_the_enabled_ones(self, client):
        """A disabled person is a legitimate thing to ask about — "why did their row vanish" — so
        excluding them would hide the answer. Enabled first, because that is the common case."""
        _enable(client)

        people = client.get("/api/support/suggestions").json()["people"]

        assert {p["slug"] for p in people} >= {"sarah", "mike"}
        assert people[0]["enabled"] is True
        assert any(p["enabled"] is False for p in people), "mike ships disabled in the fixture"

    def test_it_needs_no_plex_connection(self, client, monkeypatch):
        """It populates the inputs of the checks used WHEN PLEX IS DOWN, so it must not need Plex."""

        def explode(_store):
            raise RuntimeError("PMS unreachable")

        monkeypatch.setattr(connection_choices, "saved_plex_client", explode)
        _enable(client)

        assert client.get("/api/support/suggestions").status_code == 200


class TestTheReportCarriesWhatABugReportActuallyNeeds:
    """The question that prompted these: does the downloadable report let someone else troubleshoot?

    It used to be a configuration-and-state snapshot with NO log lines and no run detail — so the two
    things a maintainer asks for first ("what's the error?", "which run failed?") were exactly what it
    left out.
    """

    def test_the_bundle_includes_recent_errors_and_recent_runs(self, client):
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert "=== Shortlist support · recent warnings and errors ===" in text
        assert "=== Shortlist support · recent runs ===" in text
        assert "THIS SECTION FAILED" not in text

    def test_a_logged_error_reaches_the_report(self, client):
        """Read through `log_reader`, which redacts with `http_retry.redact` — a wider net than this
        module's own scrubber."""
        logs = client.app.state.config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "shortlist.log").write_text(
            "2026-08-05 10:00:00.000 | ERROR    | shortlist.engine.pipeline:run:1 - "
            "boom talking to http://pms:32400/x?X-Plex-Token=SEKRIT\n"
        )
        _enable(client)

        body = client.get("/api/support/errors").json()

        assert body["total_matched"] >= 1
        assert "boom talking to" in body["text"]
        assert "SEKRIT" not in body["text"], "the log reader must have redacted this"

    def test_a_failed_run_names_the_person_and_the_error(self, client):
        """ "A run failed" is not actionable; "it failed for sarah, with this error" is."""
        from shortlist.server.db.models import Run, RunUser

        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            run = Run(trigger="schedule", status="error")
            session.add(run)
            session.flush()
            session.add(RunUser(run_id=run.id, user_id=user.id, status="error", error="no token for sarah"))
            session.commit()
        _enable(client)

        body = client.get("/api/support/runs").json()

        assert body["runs"][0]["failed"] == [{"user": "sarah", "error": "no token for sarah"}]
        assert "FAILED sarah: no token for sarah" in body["text"]

    def test_a_privacy_exposure_survives_the_six_key_stats_truncation(self, client):
        """The run line prints the first six stats keys so
        it stays pasteable — but `filters_not_enforced` reports Plex serving one person another
        person's row, and it sorts well outside the first six. The bundle that silently dropped it is
        exactly the artifact someone attaches when reporting that leak.
        """
        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            session.add(
                Run(
                    trigger="schedule",
                    status="ok",
                    stats={
                        "a": 1,
                        "b": 2,
                        "c": 3,
                        "d": 4,
                        "e": 5,
                        "f": 6,
                        "g": 7,
                        "filters_not_enforced": {"sarah": [101, 102]},
                        "unreadable_filters": {"mike": "their Plex restriction uses the label 'Kids & Family'"},
                    },
                )
            )
            session.commit()
        _enable(client)

        text = client.get("/api/support/runs").json()["text"]

        assert "filters_not_enforced" in text, "a privacy exposure must never be truncated out"
        assert "sarah" in text and "101" in text, "and it has to name who, and which rows"
        assert "unreadable_filters" in text and "Kids & Family" in text, "#116: an account nothing can hide"

    def test_an_ordinary_run_does_not_grow_the_privacy_line(self, client):
        """The `!!` line is a fault report; a clean run must not carry one, or it becomes wallpaper."""
        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            session.add(Run(trigger="schedule", status="ok", stats={"filters_not_enforced": {}, "picked": 4}))
            session.commit()
        _enable(client)

        assert "!! filters_not_enforced" not in client.get("/api/support/runs").json()["text"]

    def test_a_missing_log_directory_degrades_instead_of_500ing(self, client):
        """A fresh install has no log file yet, and this must not be the thing that breaks."""
        shutil.rmtree(client.app.state.config_dir / "logs")
        _enable(client)

        body = client.get("/api/support/errors").json()

        assert body["log_file"] is None
        assert "none found" in body["text"]
        assert body["text"].rstrip().endswith("=== end ===")


class TestTheDownloadCarriesTheLogsToo:
    """The text report is capped so it can be pasted; the download is for when that is not enough.

    Asking someone to then find the Logs page and export separately is a step that does not happen,
    so the one button gives them everything.
    """

    def test_the_zip_holds_the_report_and_the_log_files(self, client):
        import io
        import zipfile

        logs = client.app.state.config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "shortlist.log").write_text("2026-08-05 10:00:00.000 | INFO | a:b:1 - hello\n")
        _enable(client)

        response = client.get("/api/support/report.zip")

        assert response.status_code == 200
        assert response.headers["content-type"] == "application/zip"
        assert "shortlist-report.zip" in response.headers["content-disposition"]
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            names = archive.namelist()
            assert "shortlist-report.txt" in names
            assert any(n.startswith("logs/") for n in names), names
            report = archive.read("shortlist-report.txt").decode()
            assert report.startswith("=== Shortlist support")

    def test_the_logs_in_the_zip_are_redacted(self, client):
        """An export is the single most likely thing to end up in a public issue tracker."""
        import io
        import zipfile

        logs = client.app.state.config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "shortlist.log").write_text(
            "2026-08-05 10:00:00.000 | ERROR | a:b:1 - GET /x?X-Plex-Token=SUPERSECRET failed\n"
        )
        _enable(client)

        with zipfile.ZipFile(io.BytesIO(client.get("/api/support/report.zip").content)) as archive:
            blob = b"".join(archive.read(n) for n in archive.namelist())

        assert b"SUPERSECRET" not in blob

    def test_an_unreadable_log_directory_still_produces_a_zip(self, client, monkeypatch):
        """The download is most wanted when something is broken; the logs failing must cost the logs
        and not the report."""
        import io
        import zipfile

        from shortlist.server.services import log_reader

        monkeypatch.setattr(log_reader, "build_zip", lambda *_a: (_ for _ in ()).throw(OSError("disk gone")))
        _enable(client)

        with zipfile.ZipFile(io.BytesIO(client.get("/api/support/report.zip").content)) as archive:
            assert "shortlist-report.txt" in archive.namelist()
            assert "logs/UNAVAILABLE.txt" in archive.namelist()
            assert b"disk gone" in archive.read("logs/UNAVAILABLE.txt")

    def test_the_report_includes_detail_for_the_people_it_flagged(self, client):
        """The report answers the follow-up it has just invited. Without this, "here is the server, now
        ask me about each of 46 people" is a round trip — and a round trip with a non-technical
        reporter costs a day."""
        from shortlist.server.db.models import Run, RunUser

        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            run = Run(trigger="schedule", status="error")
            session.add(run)
            session.flush()
            session.add(RunUser(run_id=run.id, user_id=user.id, status="error", error="no token"))
            session.commit()
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert "=== Shortlist support · person ===" in text
        assert "person        sarah" in text

    def test_a_healthy_server_gets_no_per_person_sections(self, client, monkeypatch):
        """A clean report stays short — otherwise the flagged sections stop meaning anything."""
        import shortlist.server.api.support as support

        def clean(_request):
            return {"users": [], "problems": [], "error": None, "text": "=== Shortlist support · x ===\n=== end ==="}

        monkeypatch.setattr(support, "connection", clean)
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert "=== Shortlist support · person ===" not in text


class TestWhatTheReportDiscloses:
    """The report is destined for a PUBLIC issue tracker. What is in it is a privacy decision.

    "No passwords or tokens" is not enough beside a button that posts publicly: a Plex username or the
    server's address must not be in the report either.
    """

    def test_the_server_address_is_reduced_to_a_shape(self, client):
        """A bare `http://192.168.1.10:32400` hands over someone's LAN topology, and a `plex.direct`
        hostname embeds their server's machine id. Scheme and port are the only diagnostic parts."""
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", "http://192.168.1.10:32400")
            store.set("tautulli.url", "https://tautulli.mydomain.example:8181")
            session.commit()
        _enable(client)

        body = client.get("/api/support/config").json()

        assert "192.168.1.10" not in body["text"]
        assert "tautulli.mydomain.example" not in body["text"]
        assert "http://<host>:32400" in body["text"], body["text"]
        assert "https://<host>:8181" in body["text"]

    def test_the_report_names_people(self, client):
        """A person who wants names out of an issue takes them out: the bundle does not do it for them."""
        logs = client.app.state.config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "shortlist.log").write_text(
            "2026-08-05 03:31:02.000 | WARNING | a:b:1 - watch cache: sarah section 2 failed\n"
        )
        _seed_teacup(client.app, viewed=None, total=None, delivered=True)
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert "sarah" in text

    def test_the_zip_does_not_carry_this_servers_machine_id_in_its_logs(self, client):
        """A log can carry the machine id URL-encoded, as `uri=server%3A%2F%2F<id>%2F…`.

        A `\\b` pattern cannot match after the `F` of a `%2F`, so the zip needs `build_zip`'s
        known-literal pass over every log file.
        """
        import io
        import zipfile

        machine_id = "0123456789abcdef0123456789abcdef01234567"
        with client.app.state.sessions() as session:
            session.query(Server).update({"machine_id": machine_id, "url": "http://192.168.1.10:32400"})
            session.commit()
        logs = client.app.state.config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        # Both escapings: `%2F` is what a real log carries and the pattern now catches it, `%252F` is
        # reachable ONLY by the literal pass — so this cannot pass with either half missing.
        (logs / "shortlist.log").write_text(
            f"2026-08-05 03:31:02.000 | DEBUG | a:b:1 - PUT /library/collections/9"
            f"?type=1&uri=server%3A%2F%2F{machine_id}%2Fcom.plexapp\n"
            f"2026-08-05 03:31:03.000 | DEBUG | a:b:1 - retry uri=server%253A%252F%252F{machine_id}%252Fcom\n"
            "2026-08-05 03:31:04.000 | DEBUG | a:b:1 - GET 192.168.1.10 -> 200 in 0.03s\n"
        )
        _enable(client)

        with zipfile.ZipFile(io.BytesIO(client.get("/api/support/report.zip").content)) as archive:
            blob = b"".join(archive.read(n) for n in archive.namelist())

        assert machine_id.encode() not in blob, "machine id survived"
        assert b"192.168.1.10" not in blob, "address survived"
        assert b"<machine-id>" in blob

    def test_the_errors_check_shapes_addresses_in_its_json_not_only_its_text(self, client):
        """`read_lines` serves the live Logs view, which is allowed to show the owner their own
        address. The same lines reaching a bug report are not, and the JSON `lines` field was the one
        part of this response nothing had shaped."""
        logs = client.app.state.config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "shortlist.log").write_text(
            "2026-08-05 03:31:02.000 | ERROR | a:b:1 - host='192.168.1.10', port=32400 unreachable\n"
        )
        _enable(client)

        body = client.get("/api/support/errors").json()

        assert "192.168.1.10" not in body["text"]
        assert "192.168.1.10" not in json.dumps(body["lines"]), body["lines"]
        assert "<host>" in json.dumps(body["lines"])

    def test_the_plain_log_download_carries_the_same_guarantee(self, client):
        """`/api/system/logs/download` is the OTHER export whose docstring calls it "the attachment for
        a bug report", and it had only the credential pass — so it shipped the machine id and every one
        of the tens of thousands of addresses a log file accumulates."""
        import io
        import zipfile

        machine_id = "0123456789abcdef0123456789abcdef01234567"
        with client.app.state.sessions() as session:
            session.query(Server).update({"machine_id": machine_id, "url": "http://192.168.1.10:32400"})
            session.commit()
        logs = client.app.state.config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "shortlist.log").write_text(
            f"2026-08-05 03:31:02.000 | DEBUG | a:b:1 - uri=server%253A%252F%252F{machine_id}%252Fcom\n"
            "2026-08-05 03:31:03.000 | DEBUG | a:b:1 - GET 192.168.1.10 -> 200\n"
        )

        with zipfile.ZipFile(io.BytesIO(client.get("/api/system/logs/download").content)) as archive:
            blob = b"".join(archive.read(n) for n in archive.namelist())

        assert machine_id.encode() not in blob
        assert b"192.168.1.10" not in blob


class TestNoDisplayNameReachesTheReport:
    """The report renders SLUGS, never the display names an owner types.

    A slug is the identifier the privacy system already keys on and it appears in Plex as
    `shortlist_<slug>`, so a maintainer can act on it. A nickname or friendly name is free text and
    routinely someone's real name — "Sarah's Partner", say — which
    identifies a person far beyond what the report needs. This pins it, so a check that prints a display name fails here
    rather than in someone's public GitHub issue.
    """

    def test_a_nickname_never_appears_in_the_report(self, client):
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            user.nickname = "Zaphod"
            user.friendly_name = "Beeblebrox"
            session.commit()
        _seed_teacup(client.app, viewed=None, total=None, delivered=True)
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        for name in ("Zaphod", "Beeblebrox"):
            assert name not in text, f"{name} reached the report — render the slug instead"


class TestAddressesAndAccountNamesInTheReport:
    """What the report must scrub (server addresses, machine ids) and what it must still name (accounts)."""

    def test_the_server_address_never_reaches_the_report_via_an_exception(self, client, monkeypatch):
        """`config` shaped the settings it printed, and the test only checked `config` — but the
        same address arrives in every quoted exception. "My Plex is unreachable" is the single most
        likely line in a support report, and it printed `host='192.168.1.10', port=32400` verbatim.
        """

        def explode(_store):
            raise RuntimeError(
                "HTTPConnectionPool(host='192.168.1.10', port=32400): "
                "Max retries exceeded with url: https://192-168-1-5.abc123def456abc123def456abc12345.plex.direct:32400/x"
            )

        monkeypatch.setattr(connection_choices, "saved_plex_client", explode)
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert "192.168.1.10" not in text
        assert "192-168-1-5" not in text
        assert "abc123def456abc123def456abc12345" not in text, "a plex.direct name embeds the machine id"
        assert "<host>" in text

    def test_a_machine_id_in_a_plextv_path_is_hidden(self):
        """The other form: `plex.tv/api/servers/<32-hex>/shared_servers`."""
        from shortlist.server.api.support_report import scrub_text

        out = scrub_text(
            "HTTPError: 500 for https://plex.tv/api/servers/a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6/shared_servers"
        )

        assert "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6" not in out
        assert "<machine-id>" in out

    def test_the_scheme_and_port_survive_because_they_are_diagnostic(self):
        from shortlist.server.api.support_report import scrub_text

        assert scrub_text("GET https://pms.example:32400/library") == "GET https://<host>:32400/library"

    def test_a_share_added_since_the_last_sync_still_reaches_the_report(self, client, monkeypatch):
        """`sharing` prints usernames from the LIVE plex.tv roster, so a share added since the last
        user sync is absent from our `users` table — and is GUARANTEED to be flagged, because with no
        excludes yet it can see everyone's rows. It must still appear, which is the whole point."""

        import shortlist.server.api.support as support

        roster = [SimpleNamespace(username="NewFriendBob", id=987654, filters={"filterMovies": ""})]
        monkeypatch.setattr(
            connection_choices, "saved_plextv_client", lambda _s, _m: _fake(PlexTvClient, list_users=lambda: roster)
        )
        monkeypatch.setattr(support, "_machine_id", lambda _s: "m1")
        # A row has to EXIST for the new share to be leaking one — that is what flags them.
        _rows_on_plex(monkeypatch, ["mike"])
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert "NewFriendBob" in text

    def test_a_privacy_fault_yields_a_person_section_when_username_differs_from_slug(self, client, monkeypatch):
        """`sharing` returned usernames; `person()` keys on slugs, and `slugify` lowercases and
        replaces punctuation — so they differ for essentially every real Plex account. The per-person
        detail 404'd for exactly the people with a privacy fault."""

        import shortlist.server.api.support as support

        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            user.username, user.plex_account_id, user.enabled = "Sarah_Plex", 4242, True
            for other in session.query(User).filter(User.slug != "sarah").all():
                other.enabled = False
            session.add(User(plex_account_id=99, username="Other", slug="other", enabled=True))
            session.commit()

        roster = [SimpleNamespace(username="Sarah_Plex", id=4242, filters={"filterMovies": ""})]
        monkeypatch.setattr(
            connection_choices, "saved_plextv_client", lambda _s, _m: _fake(PlexTvClient, list_users=lambda: roster)
        )
        monkeypatch.setattr(support, "_machine_id", lambda _s: "m1")
        # `other`'s row exists on the server, so Sarah_Plex's empty filter really is a fault.
        _rows_on_plex(monkeypatch, ["other"])
        _enable(client)

        sharing_body = client.get("/api/support/sharing").json()
        text = client.get("/api/support/bundle.txt").text

        assert sharing_body["missing_excludes_for"] == ["Sarah_Plex"], "the block shows the username"
        assert sharing_body["missing_excludes_slugs"] == ["sarah"], "the machine-readable field is a slug"
        assert "THIS SECTION FAILED" not in text, text[-600:]
        assert "person        sarah" in text, "the per-person section must actually render"


class TestKnownIdentifiersAreRedactedAsLiterals:
    """Pattern matching alone misses this server's machine id.

    In a URL-encoded log line (`uri=server%3A%2F%2F<id>%2F…`) `\\b` cannot match, because the `F` of
    `%2F` is itself a hex character. The server's own values are known, so they are redacted as literals;
    the regexes are only the net for ids belonging to something else.
    """

    MACHINE = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0"

    def _link(self, client):
        from shortlist.server.db.models import Server

        with client.app.state.sessions() as session:
            server = session.query(Server).first()
            server.machine_id = self.MACHINE
            server.url = "http://192.168.1.10:32400"
            session.commit()

    def test_a_url_encoded_machine_id_is_redacted(self, client):
        """Percent-escapes either side leave no word boundary. Escaped twice, no pattern matches, so this passes
        only if the gate handed the tool the server's known values."""
        self._link(client)
        logs = client.app.state.config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "shortlist.log").write_text(
            f"2026-08-05 03:31:02.000 | WARNING | a:b:1 - PUT /x?uri=server%253A%252F%252F{self.MACHINE}%252Fcom\n"
        )
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert self.MACHINE not in text
        assert "<machine-id>" in text

    def test_a_bare_host_in_a_log_line_is_redacted(self, client):
        """`http_retry` logs every PMS call as a bare host with no scheme — tens of thousands of lines
        on a real server, and 17,234 of them leaked past the scheme-based pattern."""
        self._link(client)
        logs = client.app.state.config_dir / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        (logs / "shortlist.log").write_text(
            "2026-08-05 03:31:02.000 | WARNING | http_retry:_send:134 - GET 192.168.1.10 -> 500 in 0.05s\n"
        )
        _enable(client)

        text = client.get("/api/support/bundle.txt").text

        assert "192.168.1.10" not in text
        assert "<host>" in text

    def test_a_version_string_is_not_mistaken_for_an_address(self):
        """`1.43.3.10861` must survive — over-redaction that eats the PMS version costs a diagnostic."""
        from shortlist.server.api.support_report import scrub_text

        assert scrub_text("PMS 1.43.3.10861-07dfddaeb ready") == "PMS 1.43.3.10861-07dfddaeb ready"


class TestNeverReadIsNotStatedAsAFault:
    """Run on a healthy 46-user server and it flagged two people as a PROBLEM.

    Their only "problem" was a Sports library that had never been shared with them — correct
    configuration. And an unshared library is indistinguishable from a failing one at this layer:
    `watching.sync` records nothing for a 403 or for a failed read, so neither leaves a trace. A check that
    cannot tell them apart must not claim one; it points at the log, which can.
    """

    def test_the_connection_check_states_a_fact_and_names_the_ambiguity(self, client, monkeypatch):
        _plex_stubs(monkeypatch, tokens={_SARAH: "t"}, sections=["1"])
        _enable(client)

        body = client.get("/api/support/connection").json()
        text = body["text"]

        assert (body["problems"], body["unread"]) == ([], ["sarah"]), "an unread library is not a problem"
        assert "have a library we have never read" in text
        assert "not shared with them" in text
        assert "Logged errors" in text
        assert "PROBLEM:" not in text, "it cannot prove a fault, so it must not assert one"

    def test_a_person_with_an_unread_library_is_reported_the_same_way(self, client):
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(
                WatchedTitle(user_id=user.id, section_key="7", rating_key=1, tmdb_id=5, media_type="show", title="X")
            )
            session.commit()
        _enable(client)

        text = client.get("/api/support/person/sarah").json()["text"]

        assert "NEVER READ for this person" in text
        assert "not shared with them" in text


class TestOnlyWhatIsOnPlexCountsAsInARow:
    """Picks are kept for every run, so a pick alone says a title was delivered once, not that it is there."""

    def _dropped(self, app):
        with app.state.sessions() as session:
            session.add(Run(id=7, trigger="manual", status="ok"))
            session.commit()
        _pick(app, run_id=7, title="Old Favourite")

    def test_why_missing_says_until_when_rather_than_that_it_is_there(self, client):
        self._dropped(client.app)
        _enable(client)

        body = client.get("/api/support/missing", params={"user": "sarah", "title": "Old Favourite"}).json()

        assert body["verdict"] == "It was in their row (picked) until run #7."

    def test_why_here_lists_it_as_past_and_in_no_row(self, client):
        self._dropped(client.app)
        _enable(client)

        body = client.get("/api/support/pick", params={"user": "sarah", "title": "Old Favourite"}).json()

        assert body["picks"] == []
        assert body["past"] == [{"title": "Old Favourite", "row": "picked", "until": "run #7"}]
        assert "Not in their rows now." in body["text"]

    def test_title_lookup_reports_no_delivery_and_no_problem(self, client):
        self._dropped(client.app)
        _enable(client)

        row = client.get("/api/support/title", params={"q": "Old Favourite"}).json()["rows"][0]

        assert row["delivered"] == []
        assert row["delivered_before"] == {"row": "picked", "until": "run #7"}
        assert row["problem"] is False

    def test_title_lookups_pasted_block_keeps_the_run_number(self, client):
        self._dropped(client.app)
        _enable(client)

        text = client.get("/api/support/title", params={"q": "Old Favourite"}).json()["text"]

        assert "until run #7" in text


class TestATitleInTwoRows:
    def test_each_row_is_judged_by_its_own_cap_and_one_failure_flags_the_title(self, client):
        with client.app.state.sessions() as session:
            session.add(Collection(slug="loose", name="Loose", media="both", size=10, watched_pct=1.0))
            session.commit()
        _set_row_cap(client.app, 0.0)
        # The lenient row is delivered first, so reading only the first row would pass the title.
        _pick(client.app, collection_slug="loose", title="Heat")
        _pick(client.app, collection_slug="picked", title="Heat")
        _on_plex(client.app)
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(
                WatchedTitle(
                    user_id=user.id,
                    section_key="2",
                    rating_key=1,
                    tmdb_id=1,
                    media_type="movie",
                    title="Heat",
                    viewed_at=datetime.now(UTC) - timedelta(days=2),
                )
            )
            session.commit()
        _enable(client)

        row = client.get("/api/support/title", params={"q": "Heat"}).json()["rows"][0]

        assert [(d["row"], d["cap_pct"], d["problem"]) for d in row["delivered"]] == [
            ("loose", 1.0, False),
            ("picked", 0.0, True),
        ]
        assert (row["problem"], row["cap_pct"]) == (True, 0.0)


class TestWildcardsInATitleSearch:
    @pytest.mark.parametrize(("needle", "other"), [("A_B", "AxB"), ("100%", "1000")])
    def test_a_typed_wildcard_matches_only_itself(self, client, needle, other):
        _pick(client.app, title=f"{needle} film", tmdb_id=1)
        _pick(client.app, title=f"{other} film", tmdb_id=2)
        _on_plex(client.app)
        _enable(client)

        for path, params, key in (
            ("/api/support/title", {"q": needle}, "rows"),
            ("/api/support/pick", {"user": "sarah", "title": needle}, "picks"),
        ):
            found = client.get(path, params=params).json()[key]
            assert [r["title"] for r in found] == [f"{needle} film"], path
        missing = client.get("/api/support/missing", params={"user": "sarah", "title": needle}).json()
        assert missing["verdict"].startswith("It IS in their row")


class TestWhyMissingReadsTheRunsOwnTrace:
    @pytest.mark.parametrize(
        ("title", "verdict"),
        [
            ("Sicario", "Suggested, then dropped: lost_ranking_cutoff."),
            ("Arrival", "Suggested and shortlisted, but not picked for a row."),
            ("Part Two", "Suggested, then dropped: not_in_your_libraries."),
        ],
    )
    def test_each_fate_is_named(self, client, mock_tmdb, title, verdict):
        _engine_traced_run(client.app, mock_tmdb)
        _enable(client)

        body = client.get("/api/support/missing", params={"user": "sarah", "title": title}).json()

        assert body["verdict"] == verdict

    def test_a_film_and_its_sequel_get_a_verdict_each(self, client, mock_tmdb):
        _engine_traced_run(client.app, mock_tmdb)
        _enable(client)

        body = client.get("/api/support/missing", params={"user": "sarah", "title": "Dune"}).json()

        assert "Dune: Suggested, then dropped: already_watched." in body["verdict"]
        assert "Dune: Part Two: Suggested, then dropped: not_in_your_libraries." in body["verdict"]

    def test_a_partial_sample_is_not_reported_as_never_suggested(self, client, mock_tmdb, monkeypatch):
        import shortlist.engine.picking.candidates as candidates

        monkeypatch.setattr(candidates, "_TRACE_RETURNS_SAMPLE", 1)
        _engine_traced_run(client.app, mock_tmdb)
        _enable(client)

        body = client.get("/api/support/missing", params={"user": "sarah", "title": "Nowhere"}).json()

        assert body["verdict"].startswith("Not among the suggestions recorded")


class TestTimesCarryAnOffset:
    def test_every_database_time_in_every_tool_says_it_is_utc(self, client):
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(WatchSyncState(user_id=user.id, section_key="1", last_full_at=datetime.now(UTC)))
            session.add(Run(trigger="manual", status="ok", finished_at=datetime.now(UTC)))
            session.add(Job(kind="privacy_sync", status="failed", error="boom", finished_at=datetime.now(UTC)))
            session.add(Event(scope="settings.change", level="info", message={"changed": {"row.size": {}}}))
            session.commit()
        _pick(client.app, title="Heat")
        _on_plex(client.app)
        _enable(client)

        bodies = [
            client.get(path, params=params).json()
            for path, params in (
                ("/api/support/person/sarah", {}),
                ("/api/support/pick", {"user": "sarah", "title": "Heat"}),
                ("/api/support/row-schedule", {}),
                ("/api/support/jobs", {}),
                ("/api/support/timeline", {}),
                ("/api/support/settings-history", {}),
                ("/api/support/runs", {}),
            )
        ]

        def strings(value):
            if isinstance(value, str):
                yield value
            elif isinstance(value, dict):
                for key, inner in value.items():
                    if key != "text":
                        yield from strings(inner)
            elif isinstance(value, list):
                for inner in value:
                    yield from strings(inner)

        times = [s for body in bodies for s in strings(body) if re.match(r"\d{4}-\d\d-\d\dT\d\d:", s)]
        assert len(times) >= 8
        assert [t for t in times if not re.search(r"(\+\d\d:\d\d|Z)$", t)] == []


class TestBothToolsReportTheCadenceTheEngineRuns:
    def test_a_row_named_after_a_watch_is_nightly_and_forced_in_both(self, client):
        with client.app.state.sessions() as session:
            session.add(
                Collection(slug="because", name="Because you watched {top_seed}", media="both", size=10, refresh_days=8)
            )
            session.commit()
        _enable(client)

        for path, key in (("/api/support/rows", "refresh_days"), ("/api/support/row-schedule", "rebuild_every_days")):
            row = next(r for r in client.get(path).json()["rows"] if r["slug"] == "because")
            assert (row[key], row["refresh_days_source"]) == (1, "forced"), path


class TestAnOldJobFailureIsNotHidden:
    def test_a_failure_behind_fifty_newer_jobs_is_counted_and_named(self, client):
        with client.app.state.sessions() as session:
            session.add(Job(kind="backup", status="failed", error="disk full"))
            session.add_all(Job(kind="privacy_sync", status="ok") for _ in range(50))
            session.commit()
        _enable(client)

        body = client.get("/api/support/jobs").json()

        assert body["failed"] == 1
        assert body["counts"] == {"failed": 1, "ok": 50}
        assert body["failures"][0]["error"] == "disk full"
        assert "disk full" in body["text"]


class TestConfigReportsAClearedSecretAsUnset:
    @pytest.mark.parametrize(("values", "has_value"), [(["abc123"], True), (["abc123", ""], False), ([], False)])
    def test_set_cleared_and_never_set(self, client, values, has_value):
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            for value in values:
                store.set("tautulli.apikey", value)
            session.commit()
        _enable(client)

        body = client.get("/api/support/config").json()

        row = next(r for r in body["settings"] if r["key"] == "tautulli.apikey")
        assert (row["has_value"], row["value"]) == (has_value, "")


class TestOnePersonsTimeline:
    def test_it_holds_only_their_runs_and_events_however_old(self, client):
        with client.app.state.sessions() as session:
            sarah = session.query(User).filter(User.slug == "sarah").one()
            mike = session.query(User).filter(User.slug == "mike").one()
            theirs, others = Run(trigger="manual", status="ok"), Run(trigger="manual", status="ok")
            session.add_all([theirs, others])
            session.flush()
            session.add(RunUser(run_id=theirs.id, user_id=sarah.id, status="ok"))
            session.add(RunUser(run_id=others.id, user_id=mike.id, status="ok"))
            session.add(Job(kind="backup", status="ok"))
            session.add(Event(scope="users.update", level="info", message={"slug": "sarah"}))
            # Newer than hers, and enough of them to push it past an unfiltered limit.
            session.add_all(Event(scope="users.update", level="info", message={"slug": "sarah2"}) for _ in range(45))
            session.commit()
            theirs_id = theirs.id
        _enable(client)

        body = client.get("/api/support/timeline", params={"user": "sarah"}).json()

        assert sorted(e["what"] for e in body["entries"]) == [f"run #{theirs_id} ok", "users.update slug=sarah"]


class TestSettingsHistoryJudgesAChangeByWhatItAffects:
    """The pick was REDELIVERED after the change (created_at) but chosen before it (built_at)."""

    def _after_a_change(self, client, key: str, *, ran_since: bool = False) -> dict:
        now = datetime.now(UTC)
        _pick(client.app, title="Heat", built_at=now - timedelta(days=5), created_at=now)
        with client.app.state.sessions() as session:
            changed = Event(scope="settings.change", level="info", message={"changed": {key: {}}})
            changed.ts = now - timedelta(days=1)
            session.add(changed)
            if ran_since:
                session.add(Run(trigger="schedule", status="ok", started_at=now - timedelta(hours=1)))
            session.commit()
        _enable(client)
        return client.get("/api/support/settings-history").json()

    def test_a_setting_no_row_uses_is_never_pending(self, client):
        assert self._after_a_change(client, "backup.max_keep")["change_after_last_build"] is False

    @pytest.mark.parametrize("ran_since", [False, True])
    def test_the_language_of_row_names_is_pending_until_the_next_run(self, client, ran_since):
        body = self._after_a_change(client, "row.language", ran_since=ran_since)

        assert body["change_after_last_build"] is not ran_since

    def test_a_recipe_setting_is_pending_until_the_next_run(self, client):
        assert self._after_a_change(client, "recommendations.watched_pct")["change_after_last_build"] is True

    def test_a_recipe_setting_has_applied_once_a_run_followed_it(self, client):
        body = self._after_a_change(client, "recommendations.watched_pct", ran_since=True)

        assert body["change_after_last_build"] is False

    def test_another_row_setting_waits_for_a_rebuild_not_a_redelivery(self, client):
        body = self._after_a_change(client, "recommendations.genre_avoidance", ran_since=True)

        assert body["change_after_last_build"] is True
        assert "NOTE:" in body["text"]


class TestReadAsAsksWhatARunAsks:
    def test_the_watched_shows_request_matches_the_engines(self, client, monkeypatch):

        from shortlist.engine.clients import http_retry
        from shortlist.engine.clients.plex_pms import PlexClient

        sent: dict[str, tuple[str, dict]] = {}

        def engine_get(url, **kwargs):
            sent["engine"] = (url, kwargs["headers"])
            return httpx.Response(200, text="<MediaContainer/>", request=httpx.Request("GET", url))

        def tool_get(url, **kwargs):
            sent["tool"] = (url, kwargs["headers"])
            return httpx.Response(200, text='<MediaContainer totalSize="3"/>')

        engine = plex_client(SimpleNamespace(url=lambda path, **_k: f"http://pms:32400{path}"), timeout=8)
        monkeypatch.setattr(http_retry, "get", engine_get)
        engine._read_watched_page("2", 2, "tok-en", 0)

        plex = _fake(PlexClient, sections=lambda: [SimpleNamespace(key="2", title="TV", type="show")])
        monkeypatch.setattr(connection_choices, "saved_plex_client", lambda _store: plex)
        monkeypatch.setattr(httpx, "get", tool_get)
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", "http://pms:32400")
            store.set("plex.token", "tok-en")
            session.query(User).filter(User.slug == "sarah").one().user_type = "owner"
            session.commit()
        _enable(client)

        body = client.get(
            "/api/support/read-as", params={"user": "sarah", "endpoint": "watched-shows", "section": "2"}
        ).json()

        assert sent["tool"][0] == sent["engine"][0]
        assert sent["tool"][1]["X-Plex-Container-Start"] == "0"
        assert int(sent["tool"][1]["X-Plex-Container-Size"]) > 0
        assert body["total_size"] == "3"


class TestEveryStringIsScrubbed:
    """Every place an error or event string can reach the JSON, each carrying a token, an address and a
    machine id, with the machine id placed where a length cut would split it."""

    MACHINE = "a1b2c3d4e5f6a7b8c9d0e1f2a3b4c5d6e7f8a9b0"

    def _secret(self, pad: int = 0) -> str:
        return f"{'x' * pad} X-Plex-Token=sekret123 http://10.1.2.3:32400 {self.MACHINE}"

    def _check(self, response) -> None:
        assert response.status_code == 200
        for leak in ("sekret123", "10.1.2.3", self.MACHINE[:12]):
            assert leak not in response.text, leak

    def test_stored_errors_and_events(self, client):
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            run = Run(trigger="manual", status="error")
            session.add(run)
            session.flush()
            # The padding puts the machine id across the 200 and 300 character cuts.
            session.add(RunUser(run_id=run.id, user_id=user.id, status="error", error=self._secret(130)))
            session.add(Job(kind="backup", status="failed", detail=self._secret(), error=self._secret(130)))
            session.add(Event(scope="settings.change", level="info", message={"changed": self._secret(110)}))
            session.add(
                Event(scope="x", level="info", message={"user": self._secret(), "actor": {"via": self._secret()}})
            )
            session.add(Event(scope="y", level="info", message={"note": self._secret()}))
            session.commit()
        _enable(client)

        for path, params in (
            ("/api/support/jobs", {}),
            ("/api/support/runs", {}),
            ("/api/support/ai", {"user": "sarah"}),
            ("/api/support/timeline", {}),
            ("/api/support/settings-history", {}),
        ):
            self._check(client.get(path, params=params))

    def test_an_error_plex_returns_per_row(self, client, monkeypatch):

        surfaces = [{"title": "Row", "library": "Movies", "error": self._secret()}]
        monkeypatch.setattr(
            connection_choices,
            "saved_plex_client",
            lambda _s: _fake(PlexClient, owned_row_surfaces=lambda **_k: surfaces),
        )
        _enable(client)

        self._check(client.get("/api/support/surfaces"))


class TestToolsRunOffTheEventLoop:
    """Plex, plex.tv and the log zip block. On the event loop they stall every request, the live progress
    stream and Docker's health check."""

    def test_no_tool_is_a_coroutine(self):
        import inspect

        import shortlist.server.api.support as support

        assert [r.path for r in support._tool.routes if inspect.iscoroutinefunction(r.endpoint)] == []

    @pytest.mark.parametrize("path", ["/api/support/health", "/api/support/libraries", "/api/support/report.zip"])
    def test_plex_is_called_from_a_worker_thread_that_still_redacts(self, client, monkeypatch, path):
        import asyncio
        import io
        import zipfile

        on_loop: list[bool] = []

        def plex(_store):
            try:
                asyncio.get_running_loop()
                on_loop.append(True)
            except RuntimeError:
                on_loop.append(False)
            # `pms` is the linked server's host, which no pattern matches: only the known literals do.
            raise RuntimeError("cannot reach pms today")

        monkeypatch.setattr(connection_choices, "saved_plex_client", plex)
        _enable(client)

        response = client.get(path)

        assert on_loop and not any(on_loop)
        if path.endswith(".zip"):
            text = zipfile.ZipFile(io.BytesIO(response.content)).read("shortlist-report.txt").decode()
        else:
            text = response.text
        assert "cannot reach <host> today" in text


class TestConfigShapesEveryAddressItLists:
    def test_every_seeded_address_is_reported_as_a_shape(self):
        """The config tool prints what `ENV_SEEDS` fills, into text meant for a public issue. A new address
        seed that is not in `FETCHED_URL_KEYS` would be printed verbatim."""
        addresses = {key for key in ENV_SEEDS.values() if key.endswith(".url")}

        assert addresses and addresses <= set(FETCHED_URL_KEYS)


def _health(client, name: str) -> dict:
    return next(c for c in client.get("/api/support/health").json()["checks"] if c["name"] == name)


def _save(client, **settings: str) -> None:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        for key, value in settings.items():
            store.set(key.replace("__", "."), value)
        session.commit()


class TestHealthJudgesAiAndTmdb:
    def test_running_with_no_ai_is_healthy(self, client):
        _enable(client)

        cell = _health(client, "AI curator")

        assert (cell["ok"], cell["detail"]) == (True, "built-in picker, no AI")

    def test_a_hosted_provider_with_no_key_is_a_fault(self, client):
        _save(client, curator__provider="anthropic")
        _enable(client)

        cell = _health(client, "AI curator")

        assert (cell["ok"], cell["detail"]) == (False, "anthropic: no API key saved")

    @pytest.mark.parametrize(("provider", "key"), [("anthropic", "sk-test"), ("openai_compatible", "")])
    def test_a_usable_provider_is_healthy(self, client, provider, key, monkeypatch):
        curator = MagicMock()
        curator.list_models.return_value = ["a-model"]
        monkeypatch.setattr(support_api, "make_curator", MagicMock(return_value=curator))
        _save(client, curator__provider=provider, curator__api_key=key)
        _enable(client)

        cell = _health(client, "AI curator")

        assert (cell["ok"], cell["detail"]) == (True, provider)

    @respx.mock
    def test_a_dead_ai_key_is_a_fault_and_is_not_printed(self, client):
        route = respx.get(url__startswith="https://api.anthropic.com/v1/models").mock(
            return_value=httpx.Response(401, json={"type": "error", "error": {"type": "authentication_error"}})
        )
        _save(client, curator__provider="anthropic", curator__api_key="sk-ant-dead")
        _enable(client)

        cell = _health(client, "AI curator")

        assert (cell["ok"], cell["detail"]) == (
            False,
            "anthropic: the model list could not be read (AuthenticationError)",
        )
        assert route.call_count == 1

    @respx.mock
    def test_a_tmdb_key_that_tmdb_rejects_is_a_fault_and_is_not_printed(self, client):
        respx.get(url__startswith="https://api.themoviedb.org/3/configuration").mock(
            return_value=httpx.Response(401, json={})
        )
        _save(client, tmdb__apikey="deadbeefkey")
        _enable(client)

        cell = _health(client, "TMDB")

        assert cell["ok"] is False
        assert "deadbeefkey" not in cell["detail"]

    @respx.mock
    def test_a_working_tmdb_key_is_healthy(self, client):
        respx.get(url__startswith="https://api.themoviedb.org/3/configuration").mock(
            return_value=httpx.Response(200, json={"images": {}})
        )
        _save(client, tmdb__apikey="goodkey")
        _enable(client)

        cell = _health(client, "TMDB")

        assert (cell["ok"], cell["detail"]) == (True, "key works")

    def test_no_tmdb_key_is_a_fault(self, client):
        _enable(client)

        cell = _health(client, "TMDB")

        assert (cell["ok"], cell["detail"]) == (False, "not set")


class TestRowScheduleAcrossPeople:
    """Each person's copy of a row rebuilds on its own night, so one person's recent build says nothing
    about another's."""

    def _copy(self, client, slug: str, days_old: int) -> None:
        built = datetime.now(UTC) - timedelta(days=days_old)
        _pick(client.app, slug, built_at=built, tmdb_id=days_old + 1)
        _on_plex(client.app, slug)

    def _picked(self, client) -> dict:
        rows = client.get("/api/support/row-schedule").json()["rows"]
        return next(r for r in rows if r["slug"] == "picked")

    def test_the_oldest_copy_on_plex_decides_the_age_and_whether_one_is_due(self, client):
        with client.app.state.sessions() as session:
            session.query(Collection).filter(Collection.slug == "picked").one().refresh_days = 8
            session.query(User).filter(User.slug == "mike").one().enabled = True
            session.commit()
        self._copy(client, "sarah", 0)
        self._copy(client, "mike", 20)
        _enable(client)

        row = self._picked(client)

        assert (row["days_since_built"], row["due"]) == (20, True)
        assert row["oldest_built_at"] < row["last_built_at"]

    def test_a_switched_off_persons_old_copy_is_not_counted(self, client):
        self._copy(client, "sarah", 0)
        self._copy(client, "mike", 20)  # mike is not enabled
        _enable(client)

        assert self._picked(client)["days_since_built"] == 0

    def test_the_next_refresh_is_the_first_run_date_that_is_someones_night(self, client):
        schedule = "0 4 * * 1"  # Mondays only, so a night falling on another day does not count
        with client.app.state.sessions() as session:
            row = session.query(Collection).filter(Collection.slug == "picked").one()
            row.refresh_days, row.schedule, row.enabled = 8, schedule, True
            session.query(User).filter(User.slug == "mike").one().enabled = True
            session.commit()
        self._copy(client, "sarah", 0)
        self._copy(client, "mike", 3)
        _enable(client)

        fire = datetime.fromisoformat(self._picked(client)["next_refresh_at"]).astimezone()

        def is_someones_night(at: datetime) -> bool:
            day = at.astimezone(UTC).date().toordinal()  # a run counts its UTC date
            return any(is_refresh_night("picked", who, day, 8) for who in ("sarah", "mike"))

        now = datetime.now().astimezone()
        earlier = [fire - timedelta(weeks=n) for n in range(1, 60) if fire - timedelta(weeks=n) > now]
        assert fire > now and fire.weekday() == 0
        assert is_someones_night(fire)
        assert not any(is_someones_night(run) for run in earlier)

    def test_a_row_with_no_schedule_has_no_next_refresh(self, client):
        with client.app.state.sessions() as session:
            session.query(Collection).filter(Collection.slug == "picked").one().schedule = ""
            session.commit()
        _enable(client)

        assert self._picked(client)["next_refresh_at"] is None


class TestConnectionReportsEachCauseSeparately:
    def _person(self, client, **fields) -> None:
        with client.app.state.sessions() as session:
            session.query(User).filter(User.slug == "sarah").update(fields)
            session.commit()

    def _read(self, client, section: str = "1") -> None:
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            session.add(WatchSyncState(user_id=user.id, section_key=section))
            session.commit()

    def _connection(self, client) -> dict:
        _enable(client)
        return client.get("/api/support/connection").json()

    @pytest.mark.parametrize(("user_type", "tokens"), [("owner", {}), ("shared", {_SARAH: "t"})])
    def test_a_person_with_a_token_and_every_library_read_is_fine(self, client, monkeypatch, user_type, tokens):
        self._person(client, user_type=user_type)
        self._read(client)
        _plex_stubs(monkeypatch, tokens=tokens, sections=["1"])

        body = self._connection(client)

        assert (body["problems"], body["unread"], body["error"]) == ([], [], None)
        assert "1 of 1 people can be read in full." in body["text"]

    def test_a_managed_profile_off_the_roster_is_read_by_switching_to_it(self, client, monkeypatch):
        self._person(client, user_type="managed")
        self._read(client)
        _plex_stubs(monkeypatch, tokens={}, sections=["1"], home=[{"id": _SARAH, "protected": False}])

        body = self._connection(client)

        assert body["problems"] == []
        assert body["users"][0]["read_by_switch"] is True

    def test_a_pin_protected_profile_off_the_roster_has_no_token(self, client, monkeypatch):
        self._person(client, user_type="managed")
        _plex_stubs(monkeypatch, tokens={}, sections=["1"], home=[{"id": _SARAH, "protected": True}])

        assert self._connection(client)["problems"] == ["sarah"]

    def test_a_missing_token_alone_does_not_claim_an_unread_library(self, client, monkeypatch):
        self._read(client)
        _plex_stubs(monkeypatch, tokens={}, sections=["1"])

        body = self._connection(client)

        assert (body["problems"], body["unread"]) == (["sarah"], [])
        assert "never read:" not in body["text"]

    def test_a_failed_token_read_blames_nobody(self, client, monkeypatch):
        self._read(client)
        _plex_stubs(monkeypatch, tokens=RuntimeError("plex.tv is down"), sections=["1"])

        body = self._connection(client)

        assert body["problems"] == []
        assert "plex.tv is down" in body["error"]
        assert body["users"][0]["has_token"] is None
        assert "Share tokens could not be checked." in body["text"]
        assert "can be read in full" not in body["text"]

    def test_an_unlisted_library_list_is_not_reported_as_all_read(self, client, monkeypatch):
        _plex_stubs(monkeypatch, tokens={_SARAH: "t"}, sections=RuntimeError("PMS is down"))

        body = self._connection(client)

        assert "PMS is down" in body["error"]
        assert "PMS is down" in body["text"]
        assert "can be read in full" not in body["text"]

    def test_person_says_its_library_list_may_be_short(self, client, monkeypatch):
        _plex_stubs(monkeypatch, tokens={}, sections=RuntimeError("PMS is down"))
        _enable(client)

        body = client.get("/api/support/person/sarah").json()

        assert "PMS is down" in body["error"]
        assert "PMS is down" in body["text"]
        assert "may be missing from this list" in body["text"]

    def test_read_as_reports_the_real_token_failure(self, client, monkeypatch):
        _save(client, plex__url="http://pms:32400", plex__token="owner-token")
        _plex_stubs(monkeypatch, tokens=RuntimeError("plex.tv is down"), sections=["1"])
        _enable(client)

        r = client.get("/api/support/read-as", params={"user": "sarah", "endpoint": "libraries"})

        assert r.status_code == 502
        assert "plex.tv is down" in r.json()["detail"]

    def test_read_as_switches_to_a_managed_profile_off_the_roster(self, client, monkeypatch):
        self._person(client, user_type="managed")
        _save(client, plex__url="http://pms:32400", plex__token="owner-token")
        _plex_stubs(monkeypatch, tokens={}, sections=["1"])
        sent: list[str] = []

        def get(_url, **kwargs):
            sent.append(kwargs["headers"]["X-Plex-Token"])
            return httpx.Response(200, text="<MediaContainer/>")

        monkeypatch.setattr(httpx, "get", get)
        _enable(client)

        r = client.get("/api/support/read-as", params={"user": "sarah", "endpoint": "libraries"})

        assert r.status_code == 200
        assert sent == ["switched-token"]

    def test_the_report_keeps_privacy_cases_ahead_of_the_token_list(self):
        findings = {
            "connection": {"problems": [f"p{n}" for n in range(8)]},
            "sharing": {"missing_excludes_slugs": ["leaked"]},
        }

        assert support_api._people_worth_including(findings)[0] == "leaked"


class TestSurfacesWithNoOwnerOnRecord:
    """Without an owner row nobody's row can be told apart from the owner's own."""

    ROW: ClassVar[dict] = {
        "title": "Picked for You",
        "library": "Movies",
        "label": "shortlist_sarah",
        "recommended": True,
        "own_home": True,
        "shared_home": False,
    }

    def _surfaces(self, client, monkeypatch, rows: list[dict]) -> dict:
        monkeypatch.setattr(
            connection_choices, "saved_plex_client", lambda _store: _fake(PlexClient, owned_row_surfaces=lambda: rows)
        )
        _enable(client)
        return client.get("/api/support/surfaces").json()

    def test_no_row_is_accused_and_the_answer_says_it_cannot_judge(self, client, monkeypatch):
        body = self._surfaces(client, monkeypatch, [self.ROW])

        assert (body["on_owner_home"], body["on_owner_shelf"]) == ([], [])
        assert "No owner is recorded yet" in body["error"]
        assert "BUG" not in body["text"]
        assert "cannot be judged" in body["text"]

    def test_an_unlabelled_collection_is_still_reported(self, client, monkeypatch):
        body = self._surfaces(client, monkeypatch, [self.ROW | {"label": "", "marked": True}])

        assert len(body["unlabelled"]) == 1
        assert body["error"] is None
        assert "carry NO label" in body["text"]


class TestTheRecentRunsErrorIsRedactedBeforeItIsCut:
    def test_a_bare_key_crossing_the_200th_character_does_not_leave_half_of_itself(self, client):
        key = "sk-ant-api03-" + "Zq7" * 20
        with client.app.state.sessions() as session:
            user = session.query(User).filter(User.slug == "sarah").one()
            run = Run(trigger="manual", status="error")
            session.add(run)
            session.flush()
            session.add(RunUser(run_id=run.id, user_id=user.id, status="error", error="x" * 180 + " " + key))
            session.commit()
        _enable(client)

        error = client.get("/api/support/runs").json()["runs"][0]["failed"][0]["error"]

        assert "sk-ant" not in error and "Zq7" not in error


def _add_run(app, **fields) -> None:
    with app.state.sessions() as session:
        session.add(Run(trigger="manual", **fields))
        session.commit()


class TestTheLastRunCellAgreesWithTheBell:
    def test_a_later_dry_run_does_not_hide_a_failed_real_run(self, client):
        _add_run(client.app, status="error")
        _add_run(client.app, status="ok", dry_run=True)
        _enable(client)

        cell = _health(client, "Last run")

        assert cell["ok"] is False and cell["detail"].startswith("#1 error")

    def test_a_failed_dry_run_is_not_a_failed_run(self, client):
        _add_run(client.app, status="ok")
        _add_run(client.app, status="error", dry_run=True)
        _enable(client)

        cell = _health(client, "Last run")

        assert cell["ok"] is True and cell["detail"].startswith("#1 ok")

    def test_a_run_that_failed_for_some_people_is_not_healthy(self, client):
        _add_run(client.app, status="ok", stats={"users_error": 2})
        _enable(client)

        assert _health(client, "Last run")["ok"] is False


class TestHealthSaysWhatToDo:
    def test_the_last_run_time_says_it_is_utc(self, client):
        _add_run(client.app, status="ok", finished_at=datetime(2026, 5, 1, 5, 37, tzinfo=UTC))
        _enable(client)

        assert _health(client, "Last run")["detail"] == "#1 ok at 01 May 05:37 UTC"

    def test_share_tokens_names_who_has_not_been_read_and_the_next_step(self, client):
        _enable(client)

        detail = _health(client, "Share tokens")["detail"]

        assert detail == "0 of 1 reading. Run Sync watch history on the Jobs page to read sarah."
        copied = " ".join(client.get("/api/support/health").json()["text"].split())
        assert "0 of 1 reading. Run Sync watch history on the Jobs page to read the rest." in copied
        assert "sarah" not in copied


class TestWhyMissingSaysWhetherItIsInTheRow:
    def test_a_title_in_their_row_is_flagged_as_present(self, client):
        _pick(client.app, title="Dune")
        _on_plex(client.app)
        _enable(client)

        body = client.get("/api/support/missing", params={"user": "sarah", "title": "Dune"}).json()

        assert body["in_row"] is True

    def test_a_search_matching_one_title_present_and_one_gone_is_not_all_present(self, client):
        _pick(client.app, title="Dune")
        _on_plex(client.app)
        # Delivered after the snapshot, so it is history rather than in a row now.
        _pick(client.app, title="Dune: Part Two", tmdb_id=2, rank=2)
        _enable(client)

        body = client.get("/api/support/missing", params={"user": "sarah", "title": "Dune"}).json()

        assert body["in_row"] is False

    def test_a_title_in_no_row_is_not_present(self, client):
        _enable(client)

        body = client.get("/api/support/missing", params={"user": "sarah", "title": "Paddington"}).json()

        assert body["in_row"] is False


class TestSuggestionsCarryThePlexUsername:
    def test_each_person_has_their_plex_username(self, client):
        with client.app.state.sessions() as session:
            session.query(User).filter(User.slug == "sarah").one().username = "Sarah.Test-Name"
            session.commit()
        _enable(client)

        people = client.get("/api/support/suggestions").json()["people"]

        assert next(p for p in people if p["slug"] == "sarah")["username"] == "Sarah.Test-Name"


class TestReadAsRefusesALibraryOfTheWrongKind:
    @pytest.mark.parametrize(("endpoint", "section"), [("watched-shows", "1"), ("watched-movies", "2")])
    def test_a_watched_read_of_the_other_kind_of_library_is_refused(self, client, monkeypatch, endpoint, section):
        sent = TestLivePlexTools._shared_person_can_be_read(client, monkeypatch)
        sections = [
            SimpleNamespace(key="1", title="Movies", type="movie"),
            SimpleNamespace(key="2", title="TV", type="show"),
        ]
        monkeypatch.setattr(
            connection_choices, "saved_plex_client", lambda _store: _fake(PlexClient, sections=lambda: sections)
        )

        r = client.get("/api/support/read-as", params={"user": "sarah", "endpoint": endpoint, "section": section})

        assert r.status_code == 400
        assert "Pick a library" in r.json()["detail"]
        assert sent == []


class TestTheChecksTheTextNamesExist:
    """The server text sends people to other checks by name, so each name must be a label on the page."""

    def test_every_quoted_check_name_is_a_label_on_the_issue_page(self):
        root = Path(__file__).resolve().parents[3]
        page = (root / "web/src/pages/issue.tsx").read_text()
        labels = set(re.findall(r'label: "([^"]+)"', page))

        assert {support_api._CHECK_WHY_NOT_IN_ROW, support_api._CHECK_LOGGED_ERRORS} <= labels
