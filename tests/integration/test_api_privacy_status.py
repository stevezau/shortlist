"""`GET /api/privacy/status` — what plex.tv and Plex say about hiding, RIGHT NOW.

The one rule this file exists to hold: **no verdict here may come from what Shortlist WROTE.**
`report.filter_writes` and the `run.privacy_sync` events record an intention that reached plex.tv,
not a fact about what plex.tv now stores. Reading one back as "hidden" would be a second
false-privacy bug, on the one screen whose whole job is to be believed. Every cell is a live read or
the words "not checked".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.models import OwnedRow
from shortlist.server.db.models import RestrictionSnapshotRow, Run, User
from tests.integration.conftest import OWNER_ID

pytestmark = pytest.mark.integration

ACCOUNT_KEYS = {
    "user",
    "display_name",
    "slug",
    "account_id",
    "user_id",
    "user_type",
    "restriction_profile",
    "manage_sharing",
    "state",
    "hides",
    "should_hide",
    "missing",
    "other_conditions",
}


def _roster(monkeypatch, filters_by_user: dict[str, dict[str, str]], ids: dict[str, int] | None = None) -> None:
    """What plex.tv reports for every account, right now. Shared + Home users only — `list_users`
    never returns the owner, which is why the owner row is added by the endpoint."""
    from shortlist.server.services import privacy_status

    ids = ids or {}
    users = [
        SimpleNamespace(username=name, id=ids.get(name, 1000 + i), filters=filters)
        for i, (name, filters) in enumerate(filters_by_user.items())
    ]
    monkeypatch.setattr(
        privacy_status, "_plextv_client", lambda _store, _mid: SimpleNamespace(list_users=lambda: users)
    )


def _stored_everywhere(value: str) -> dict[str, str]:
    """An account's filters as a run leaves them: every run merges the excludes into BOTH restricted
    fields, so a filter that is only right for Movies is not a synced account, it is one leaking TV rows."""
    return {"filterMovies": value, "filterTelevision": value}


def _rows_on_plex(
    monkeypatch,
    slugs: list[str],
    *,
    marked_but_unlabelled: int = 0,
    shared: tuple[str, ...] = (),
    library_types: set[str] | None = None,
) -> None:
    """The per-person rows that exist on the PMS right now.

    `owned_row_surfaces` is NOT optional on this fake. `existing_row_labels` only consults it when
    the label read came back EMPTY — so a fake without it raised `AttributeError` inside the
    fail-safe's own `except`, and every test passing `[]` silently got `rows_error` set instead of
    the "no rows exist" answer it meant to set up. That made the one branch behind the SPA's "there's
    nothing for anyone to hide" banner unreachable from any test. A fake must be no easier than the
    real server; here it was harder, in the direction that hides a bug.
    """
    from shortlist.server.services import privacy_status

    owned = {slug: OwnedRow(label=f"shortlist_{slug}", section_types=set(library_types or ())) for slug in slugs}
    owned |= {f"_shared_{slug}": OwnedRow(label=f"shortlist__shared_{slug}") for slug in shared}
    # Every collection of ours carries the title marker, shared rows included.
    surfaces = [{"label": row.label, "marked": True} for row in owned.values()]
    surfaces += [{"label": "", "marked": True}] * marked_but_unlabelled
    monkeypatch.setattr(
        privacy_status,
        "_plex_client",
        lambda _store: SimpleNamespace(
            owned_collections=lambda: owned,
            owned_row_surfaces=lambda flags=False: surfaces,
        ),
    )


def _seed_users(client: TestClient, people: list[dict]) -> None:
    with client.app.state.sessions() as session:
        for person in people:
            existing = session.query(User).filter_by(slug=person["slug"]).one_or_none()
            if existing is None:
                session.add(User(username=person["slug"], **person))
            else:
                for key, value in person.items():
                    setattr(existing, key, value)
        session.commit()


class TestTheVerdictIsAlwaysALiveRead:
    def test_a_verdict_is_never_taken_from_what_we_wrote(self, client: TestClient, monkeypatch):
        """THE test with teeth. A run records a SUCCESSFUL filter write for sarah's account, and
        plex.tv reports that account without the exclude. The only honest answer is "missing".

        Source `hides` from `run.stats["filter_writes"]` instead of the roster and this fails — which
        is exactly the `ebd4e48` false-privacy bug, moved to a new screen."""
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        with client.app.state.sessions() as session:
            session.add(
                Run(
                    status="ok",
                    trigger="manual",
                    started_at=datetime.now(UTC),
                    finished_at=datetime.now(UTC),
                    stats={
                        # We wrote it, plex.tv acknowledged it, and it is not there now.
                        "filter_writes": {"1000": {"username": "sarah", "fields": {"filterMovies": "ok"}}},
                    },
                )
            )
            session.commit()
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        _roster(monkeypatch, {"sarah": {"filterMovies": ""}}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        assert sarah["missing"] == ["shortlist_mike"], "a recorded write was read back as a hide rule"
        assert sarah["hides"] == []
        assert sarah["state"] == "missing"

    def test_a_failed_plextv_read_reports_unknown_and_no_account_as_hiding(self, client: TestClient, monkeypatch):
        from shortlist.server.services import privacy_status

        def boom(_store, _mid):
            return SimpleNamespace(list_users=lambda: (_ for _ in ()).throw(TimeoutError("plex.tv timed out")))

        _seed_users(client, [{"slug": "sarah", "plex_account_id": 1000, "enabled": True}])
        _rows_on_plex(monkeypatch, ["sarah"])
        monkeypatch.setattr(privacy_status, "_plextv_client", boom)

        body = client.get("/api/privacy/status").json()

        assert body["error"], "a failed roster read must say so"
        assert body["accounts"] == [], "with no roster, nothing may be reported as hidden"

    def test_a_failed_plextv_read_does_not_leave_the_owner_row_behind(self, client: TestClient, monkeypatch):
        """The owner row needs no roster, so it would survive the outage — and the page's banner says
        "nothing below is current". That sentence has to be true of everything below it."""
        from shortlist.server.services import privacy_status

        _seed_users(client, [{"slug": "steve", "plex_account_id": OWNER_ID, "user_type": "owner", "enabled": True}])
        _rows_on_plex(monkeypatch, ["steve"])
        monkeypatch.setattr(
            privacy_status,
            "_plextv_client",
            lambda _store, _mid: SimpleNamespace(list_users=lambda: (_ for _ in ()).throw(TimeoutError("down"))),
        )

        body = client.get("/api/privacy/status").json()

        assert body["accounts"] == []
        assert body["summary"] == "unreadable"

    def test_a_failed_pms_row_read_withholds_the_verdict(self, client: TestClient, monkeypatch):
        """No list of rows means every account trivially hides all zero of them. Saying so beats
        reporting a clean bill of health off a failed read."""
        from shortlist.server.services import privacy_status

        _seed_users(client, [{"slug": "sarah", "plex_account_id": 1000, "enabled": True}])
        monkeypatch.setattr(
            privacy_status,
            "_plex_client",
            lambda _store: SimpleNamespace(
                owned_collections=lambda: (_ for _ in ()).throw(ConnectionError("PMS down"))
            ),
        )
        _roster(monkeypatch, {"sarah": {"filterMovies": ""}}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        assert body["rows_error"], "a failed PMS read must be reported, not swallowed"
        assert body["rows_on_plex"] == []
        assert body["summary"] == "rows_unknown"
        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        assert sarah["state"] == "unknown", "nobody is 'hiding' off a failed read"

    def test_a_server_with_no_rows_yet_is_reported_as_clean_not_as_unknown(self, client: TestClient, monkeypatch):
        """The other half of the fail-safe, and the branch behind the SPA's "there's nothing for
        anyone to hide" banner. A read that SUCCEEDED and found nothing is a real answer; only a read
        that failed, or one contradicted by the title marker, is UNKNOWN."""
        _seed_users(client, [{"slug": "sarah", "plex_account_id": 1000, "enabled": True}])
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {"sarah": {"filterMovies": ""}}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        assert body["rows_error"] is None, "a successful read that found nothing is not an error"
        assert body["rows_on_plex"] == []
        assert body["summary"] == "clean"
        assert next(a for a in body["accounts"] if a["slug"] == "sarah")["state"] == "hiding"

    @pytest.mark.parametrize(("unlabelled", "summary_is_unknown"), [(0, False), (1, True)])
    def test_labelled_shared_rows_are_not_counted_as_rows_that_lost_their_labels(
        self, client: TestClient, monkeypatch, unlabelled: int, summary_is_unknown: bool
    ):
        _seed_users(client, [{"slug": "sarah", "plex_account_id": 100}])
        _roster(monkeypatch, {"sarah": {}})
        _rows_on_plex(monkeypatch, [], shared=("trending",), marked_but_unlabelled=unlabelled)

        body = client.get("/api/privacy/status").json()

        assert (body["summary"] == "rows_unknown") is summary_is_unknown
        if summary_is_unknown:
            assert body["rows_error"].startswith("1 collection(s) are ours by title")
        else:
            assert body["rows_error"] is None

    def test_rows_that_lost_their_labels_are_unknown_not_nothing_to_hide(self, client: TestClient, monkeypatch):
        """The most reassuring possible lie, at the API boundary. Rows exist by title marker but read
        as unlabelled — which is exactly the state where they are visible to everyone."""
        _seed_users(client, [{"slug": "sarah", "plex_account_id": 1000, "enabled": True}])
        _rows_on_plex(monkeypatch, [], marked_but_unlabelled=3)
        _roster(monkeypatch, {"sarah": {"filterMovies": ""}}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        assert "carry no label" in body["rows_error"]
        assert body["summary"] == "rows_unknown"
        assert next(a for a in body["accounts"] if a["slug"] == "sarah")["state"] == "unknown"

    def test_an_account_missing_an_exclude_names_the_rows_it_can_see(self, client: TestClient, monkeypatch):
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
                {"slug": "dan", "plex_account_id": 1002, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike", "dan"])
        _roster(
            monkeypatch,
            {"sarah": _stored_everywhere("label!=shortlist_mike,shortlist_dan"), "dan": {"filterMovies": ""}},
            ids={"sarah": 1000, "dan": 1002},
        )

        body = client.get("/api/privacy/status").json()

        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        dan = next(a for a in body["accounts"] if a["slug"] == "dan")
        assert sarah["missing"] == [] and sarah["state"] == "hiding"
        assert dan["missing"] == ["shortlist_mike", "shortlist_sarah"], "name the rows, don't just count them"

    def test_an_exclude_plex_ignores_is_reported_missing_not_hiding(self, client: TestClient, monkeypatch):
        """#116. Behind a `|` both excludes are STORED — and a real PMS ORs them away, showing Sarah
        every row. Counting labels by presence called that account `hiding`, which is the one answer
        this report exists never to give falsely."""
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
                {"slug": "dan", "plex_account_id": 1002, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike", "dan"])
        _roster(
            monkeypatch,
            {"sarah": {"filterMovies": "contentRating!=R|label!=shortlist_mike,shortlist_dan"}},
            ids={"sarah": 1000},
        )

        body = client.get("/api/privacy/status").json()

        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        assert sarah["missing"] == ["shortlist_dan", "shortlist_mike"]
        assert sarah["state"] == "missing"
        assert sarah["hides"] == [], "the count beside it must not say 'hides 2 of 2'"

    def test_a_label_applied_in_tv_does_not_cover_movies_ignoring_it(self, client: TestClient, monkeypatch):
        """Each field is judged on its own: pooled, TV's enforced exclude would vouch for the Movies filter that
        ORs the same exclude away (#116's shape), and the account would read clean."""
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        _roster(
            monkeypatch,
            {
                "sarah": {
                    "filterMovies": "contentRating!=R|label!=shortlist_mike",
                    "filterTelevision": "label!=shortlist_mike",
                }
            },
            ids={"sarah": 1000},
        )

        body = client.get("/api/privacy/status").json()

        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        assert sarah["missing"] == ["shortlist_mike"]
        assert sarah["hides"] == []

    @pytest.mark.parametrize("tv_filter", ["", "contentRating!=R", None], ids=["empty", "owner-only", "absent"])
    def test_a_field_with_none_of_our_excludes_hides_nothing_there(self, client: TestClient, monkeypatch, tv_filter):
        """Every run merges the excludes into BOTH filters, so a filter holding none of them is one the owner
        cleared or no run has reached, and that account sees every TV row. Skipping such a field would let the
        Movies filter alone report the account as hiding everything."""
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"], library_types={"movie", "show"})
        filters = {"filterMovies": "label!=shortlist_mike"}
        if tv_filter is not None:
            filters["filterTelevision"] = tv_filter
        _roster(monkeypatch, {"sarah": filters}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        assert sarah["missing"] == ["shortlist_mike"]
        assert sarah["state"] == "missing"
        assert sarah["hides"] == []

    def test_a_row_only_in_movie_libraries_is_hidden_by_the_movies_filter_alone(self, client: TestClient, monkeypatch):
        """`filterTelevision` only applies to TV libraries, so it has nothing to hide for a row that lives in
        none. Asking it to carry the exclude anyway would report a leak on every movies-only server."""
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"], library_types={"movie"})
        _roster(
            monkeypatch,
            {"sarah": {"filterMovies": "label!=shortlist_mike", "filterTelevision": ""}},
            ids={"sarah": 1000},
        )

        body = client.get("/api/privacy/status").json()

        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        assert sarah["missing"] == []
        assert sarah["state"] == "hiding"

    def test_a_row_whose_libraries_are_unknown_must_be_hidden_in_both(self, client: TestClient, monkeypatch):
        """No library read, no claim: the conservative answer is that either filter may be the one that shows it."""
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        _roster(monkeypatch, {"sarah": {"filterMovies": "label!=shortlist_mike"}}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        assert next(a for a in body["accounts"] if a["slug"] == "sarah")["missing"] == ["shortlist_mike"]

    def test_one_unreadable_field_leaves_nothing_counted_as_hidden(self, client: TestClient, monkeypatch):
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        _roster(
            monkeypatch,
            {
                "sarah": {
                    "filterMovies": "label!=Kids & Family,shortlist_mike",
                    "filterTelevision": "label!=shortlist_mike",
                }
            },
            ids={"sarah": 1000},
        )

        body = client.get("/api/privacy/status").json()

        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        assert sarah["state"] == "unreadable_filter"
        assert sarah["missing"] == ["shortlist_mike"], "never a blank 'Can see:' beside the unreadable badge"
        assert sarah["hides"] == []

    def test_a_filter_with_a_literal_ampersand_label_hides_nothing_it_claims_to(self, client: TestClient, monkeypatch):
        """Plex fails that account's Home outright (measured), so no exclude in it can be vouched for — even
        one our own parser reads as sitting in the right place."""
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        _roster(monkeypatch, {"sarah": {"filterMovies": "label!=Kids & Family,shortlist_mike"}}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        assert sarah["missing"] == ["shortlist_mike"]
        assert sarah["state"] == "unreadable_filter", "'the next run merges it back in' is false for this one"
        assert body["summary"] == "filter_unreadable"


class TestTheThingsItRefusesToClaim:
    def test_the_owner_is_reported_as_a_plex_limitation_not_a_fault(self, client: TestClient, monkeypatch):
        """Plex has no share for the account that owns the server (rule 5). The owner sees every row,
        that is Plex, and rendering it as a fault would train the owner to ignore this screen."""
        _seed_users(
            client,
            [
                {"slug": "steve", "plex_account_id": OWNER_ID, "user_type": "owner", "enabled": True},
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["steve", "sarah"])
        _roster(monkeypatch, {"sarah": _stored_everywhere("label!=shortlist_steve")}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        owner = next(a for a in body["accounts"] if a["user_type"] == "owner")
        assert owner["state"] == "owner", "the owner is never a fault"
        assert owner["missing"] == [], "the owner has no share, so nothing is 'missing' from it"
        assert body["summary"] == "clean", "an owner row must not make the whole server look broken"

    def test_a_left_alone_account_is_reported_as_a_setting_not_a_fault(self, client: TestClient, monkeypatch):
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True, "manage_sharing": False},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        _roster(monkeypatch, {"sarah": {"filterMovies": ""}}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        sarah = next(a for a in body["accounts"] if a["slug"] == "sarah")
        assert sarah["state"] == "left_alone"
        assert sarah["missing"] == ["shortlist_mike"], "still reported truthfully — it is a setting, not a secret"
        assert body["summary"] == "clean", "a deliberate choice is not a leak"

    def test_an_account_with_a_parental_profile_is_reported_as_refused_by_plex(self, client: TestClient, monkeypatch):
        """plex.tv rejects the filter write outright for these (422, live-confirmed 2026-07-29), so
        no exclude can ever be stored and this screen may claim nothing about them."""
        _seed_users(
            client,
            [
                {
                    "slug": "kid",
                    "plex_account_id": 1000,
                    "enabled": True,
                    "user_type": "managed",
                    "restriction_profile": "little_kid",
                },
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["kid", "mike"])
        _roster(monkeypatch, {"kid": {"filterMovies": ""}}, ids={"kid": 1000})

        body = client.get("/api/privacy/status").json()

        kid = next(a for a in body["accounts"] if a["slug"] == "kid")
        assert kid["state"] == "refused_by_plex", "Plex refuses the write; that is not a hide rule we failed to send"


class TestEnforcement:
    """The look-through-their-eyes spot-check, read from the last run that actually MEASURED."""

    @staticmethod
    def _run(client: TestClient, *, stats: dict, minutes_ago: int) -> int:
        with client.app.state.sessions() as session:
            run = Run(
                status="ok",
                trigger="manual",
                started_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
                finished_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
                stats=stats,
            )
            session.add(run)
            session.commit()
            return run.id

    def test_no_run_has_measured_reports_not_checked_never_all_clear(self, client: TestClient, monkeypatch):
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {})

        enforcement = client.get("/api/privacy/status").json()["enforcement"]

        assert enforcement["measured"] is False
        assert enforcement["run_id"] is None
        assert enforcement["not_enforced"] == {}, "empty AND unmeasured — the UI must not read this as clean"

    def test_enforcement_reads_the_latest_run_that_MEASURED_not_the_latest_run(self, client: TestClient, monkeypatch):
        """An errored run carries no measurement. Reading it as "clean" is exactly how a live alert
        gets cleared — the shape `test_notifications.py` already pins for the notification."""
        measured = self._run(client, stats={"filters_not_enforced": {"sarah": [21, 22]}}, minutes_ago=60)
        self._run(client, stats={"error": "plex.tv timed out"}, minutes_ago=5)
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {})

        enforcement = client.get("/api/privacy/status").json()["enforcement"]

        assert enforcement["run_id"] == measured, "read the newest run that MEASURED, not the newest run"
        assert enforcement["measured"] is True
        assert enforcement["not_enforced"] == {"sarah": [21, 22]}

    def test_a_finding_stands_however_many_runs_since_measured_nothing(self, client: TestClient, monkeypatch):
        """The bell reads the same key with no look-back limit, so this screen must not call it unmeasured."""
        measured = self._run(
            client, stats={"filters_not_enforced": {"sarah": [21]}, "unhideable_rows": {"kid": [31]}}, minutes_ago=600
        )
        for minutes_ago in range(55):
            self._run(client, stats={}, minutes_ago=minutes_ago)
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {})

        enforcement = client.get("/api/privacy/status").json()["enforcement"]

        assert (enforcement["run_id"], enforcement["unhideable_run_id"]) == (measured, measured)
        _seed_users(client, [{"slug": "kid", "plex_account_id": 1002, "enabled": True}])
        kid = next(u for u in client.get("/api/users").json() if u["slug"] == "kid")
        assert kid["unhidden_rows"] == 1, "the Users list reads the same run"

    def test_a_measured_exposure_outranks_a_stored_filter_in_the_headline(self, client: TestClient, monkeypatch):
        """The worst thing this screen can do, and the reason the summary exists.

        `_verify_filters_enforced` only spot-checks accounts that ALREADY carry our excludes — so the exact state
        discussion #88 describes is: every filter is stored, every account reads `hiding`, `missing` is empty
        everywhere, and Plex is serving other people's rows anyway. A summary that only looks at `missing` calls
        that "clean" and
        prints "Every account hides all N rows that aren't theirs" directly above the red panel saying Plex is
        ignoring the filter."""
        self._run(client, stats={"filters_not_enforced": {"sarah": [21, 22]}}, minutes_ago=30)
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        # Everything is stored correctly. That is exactly the point.
        _roster(monkeypatch, {"sarah": _stored_everywhere("label!=shortlist_mike")}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        assert next(a for a in body["accounts"] if a["slug"] == "sarah")["missing"] == []
        assert body["summary"] == "not_enforced", "a measured exposure must outrank a stored filter"

    def test_a_failed_read_still_outranks_a_measured_exposure(self, client: TestClient, monkeypatch):
        """Ranking, not a flat priority swap: with no roster nothing below is current, including
        which accounts the old measurement named."""
        from shortlist.server.services import privacy_status

        self._run(client, stats={"filters_not_enforced": {"sarah": [21]}}, minutes_ago=30)
        _rows_on_plex(monkeypatch, ["sarah"])
        monkeypatch.setattr(
            privacy_status,
            "_plextv_client",
            lambda _store, _mid: SimpleNamespace(list_users=lambda: (_ for _ in ()).throw(TimeoutError("down"))),
        )

        assert client.get("/api/privacy/status").json()["summary"] == "unreadable"

    def test_an_unmeasured_exposure_cannot_reach_the_headline(self):
        """ "Nobody looked" is not "somebody is exposed". Asserted against `_summary` directly, because
        `_enforcement` can only ever ship `not_enforced: {}` alongside `measured: False` — so the
        combination this guards is unreachable through the endpoint and a request-level test would
        pass without the guard existing."""
        from shortlist.server.api.privacy import _summary
        from shortlist.server.services.privacy_status import SharingStatus

        clean = SharingStatus(read_at="now")
        exposure = {
            "measured": False,
            "run_id": None,
            "measured_at": None,
            "not_enforced": {"sarah": [21]},
            # Its own flag, because the two measurements are selected from different runs.
            "unhideable": {},
            "unhideable_measured": False,
        }

        assert _summary(clean, [], exposure) == "clean"

    def test_a_missing_rule_outranks_a_measured_exposure_because_only_it_is_actionable(
        self, client: TestClient, monkeypatch
    ):
        """The two CAN co-occur.

        `_verify_filters_enforced` gates the spot-check on `any(...)` — at least ONE of our labels, not all of
        them — and `unhidden_rows_on_home` reports any of our rows on that Home whether or not that
        particular row's exclude was ever stored. So an account carrying mike's exclude but missing
        dan's is both `missing` AND in `filters_not_enforced`. Leading with "Plex saved every hide
        rule" there is false, and it sends the owner to file an issue when the next run would fix it.
        """
        self._run(client, stats={"filters_not_enforced": {"sarah": [21]}}, minutes_ago=30)
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
                {"slug": "dan", "plex_account_id": 1002, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike", "dan"])
        # Carries mike's exclude, missing dan's — enough to pass the engine's `any()` gate.
        _roster(monkeypatch, {"sarah": _stored_everywhere("label!=shortlist_mike")}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        assert next(a for a in body["accounts"] if a["slug"] == "sarah")["missing"] == ["shortlist_dan"]
        assert body["summary"] == "missing", "the fixable verdict has to win when there is one"
        # The measurement is not hidden — it still reaches the enforcement panel on its own.
        assert body["enforcement"]["not_enforced"] == {"sarah": [21]}

    def test_a_clean_measurement_is_reported_as_measured_and_empty(self, client: TestClient, monkeypatch):
        """The empty dict is what lets a fixed server clear the alert, so it must survive as
        `measured: true` + `not_enforced: {}` rather than collapsing into "not checked"."""
        run_id = self._run(client, stats={"filters_not_enforced": {}}, minutes_ago=10)
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {})

        enforcement = client.get("/api/privacy/status").json()["enforcement"]

        assert enforcement == {
            "measured": True,
            "run_id": run_id,
            "measured_at": enforcement["measured_at"],
            "not_enforced": {},
            # Its sibling, selected from its OWN newest measuring run — the two flags are
            # independent, so they routinely land on different nights. Empty here for the same reason
            # `not_enforced` is: a run that looked and found nothing, which is what clears the alert.
            "unhideable": {},
            # FALSE, not True, and that is the fix working: this run recorded only
            # `filters_not_enforced`. The two measurements have independent flags and are selected
            # from independent runs, so a night that measured one has not measured the other.
            "unhideable_measured": False,
            "unhideable_run_id": None,
            "unhideable_measured_at": None,
            "unchecked": None,
        }
        assert enforcement["measured_at"], "an owner has to know how old the reading is"

    @pytest.mark.parametrize(
        ("stats", "unchecked"),
        [
            ({"unhideable_rows": {}, "privacy_unchecked": ["kid"]}, ["kid"]),
            ({"unhideable_rows": {}, "privacy_unchecked": []}, []),
            # A run recorded before the key existed says nothing about who it looked through.
            ({"unhideable_rows": {}}, None),
        ],
        ids=["could-not-look", "looked-through-everyone", "not-recorded"],
    )
    def test_the_accounts_a_run_could_not_look_through_come_with_its_unhideable_reading(
        self, client: TestClient, monkeypatch, stats, unchecked
    ):
        """Without them an account nobody checked reads like one a run looked through and found clean."""
        self._run(client, stats=stats, minutes_ago=10)
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {})

        assert client.get("/api/privacy/status").json()["enforcement"]["unchecked"] == unchecked


class TestTheEndpointContract:
    def test_the_status_endpoint_is_owner_gated_but_not_support_gated(self, client: TestClient, monkeypatch):
        """Support mode is off by default even for the owner. This screen must work without it —
        being buried behind support mode is the entire reason this item exists."""
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {})

        assert client.get("/api/privacy/status").status_code == 200

        client.cookies.clear()
        assert client.get("/api/privacy/status").status_code in (401, 403)

    def test_every_account_renders_every_key(self, client: TestClient, monkeypatch):
        """A Pydantic response model FILTERS: a key it forgets to declare is dropped silently, and on
        this screen a dropped key reads as "nothing to hide"."""
        _seed_users(client, [{"slug": "sarah", "plex_account_id": 1000, "enabled": True}])
        _rows_on_plex(monkeypatch, ["sarah"])
        _roster(monkeypatch, {"sarah": {"filterMovies": "label!=Kids"}}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        assert set(body) == {
            "read_at",
            "accounts",
            "rows_on_plex",
            "rows_error",
            "error",
            "enforcement",
            "summary",
            "snapshots_kept",
        }
        assert set(body["accounts"][0]) == ACCOUNT_KEYS
        assert body["accounts"][0]["other_conditions"] == ["filterMovies: label!=Kids"], (
            "the owner's own conditions are shown, so rule 3's byte-preservation is visible"
        )

    def test_the_support_tool_and_the_status_endpoint_come_from_one_computation(self, client: TestClient, monkeypatch):
        """Prevents the two drifting as one is fixed. Same fakes, same accounts, same verdict."""
        from shortlist.server.api import support as support_api
        from shortlist.server.services import privacy_status

        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        _roster(monkeypatch, {"sarah": {"filterMovies": ""}}, ids={"sarah": 1000})
        # The support tool builds its own clients; point them at the same fakes.
        monkeypatch.setattr(support_api, "_plex_client", privacy_status._plex_client)
        monkeypatch.setattr(support_api, "_plextv_client", privacy_status._plextv_client)
        monkeypatch.setattr(support_api, "_machine_id", lambda _session: "m1")
        assert client.post("/api/support/enable").status_code == 200

        status = client.get("/api/privacy/status").json()
        support = client.get("/api/support/sharing").json()

        assert [a["missing"] for a in status["accounts"] if a["state"] != "owner"] == [
            a["missing"] for a in support["accounts"]
        ]
        assert status["rows_on_plex"] == support["rows_on_plex"]


class TestSnapshotsKept:
    """The strip's "Snapshots kept" cell: how many pre-Shortlist share-filter records uninstall can
    restore from (plex-safety rule 2). A database count, so it does not wait on plex.tv."""

    def test_a_server_with_no_snapshots_reports_zero(self, client: TestClient, monkeypatch):
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {})

        assert client.get("/api/privacy/status").json()["snapshots_kept"] == 0

    def test_it_counts_every_snapshot_row(self, client: TestClient, monkeypatch):
        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True},
            ],
        )
        with client.app.state.sessions() as session:
            ids = {u.slug: u.id for u in session.query(User).filter(User.slug.in_(["sarah", "mike"]))}
            session.add(RestrictionSnapshotRow(user_id=ids["sarah"], reason="initial", filters_before={}))
            session.add(RestrictionSnapshotRow(user_id=ids["sarah"], reason="sync", filters_before={}))
            session.add(RestrictionSnapshotRow(user_id=ids["mike"], reason="initial", filters_before={}))
            session.commit()
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        _roster(monkeypatch, {"sarah": {}, "mike": {}}, ids={"sarah": 1000, "mike": 1001})

        assert client.get("/api/privacy/status").json()["snapshots_kept"] == 3

    def test_it_is_reported_even_when_plextv_cannot_be_read(self, client: TestClient, monkeypatch):
        from shortlist.server.services import privacy_status

        _seed_users(client, [{"slug": "sarah", "plex_account_id": 1000, "enabled": True}])
        with client.app.state.sessions() as session:
            uid = session.query(User).filter_by(slug="sarah").one().id
            session.add(RestrictionSnapshotRow(user_id=uid, reason="initial", filters_before={}))
            session.commit()
        _rows_on_plex(monkeypatch, ["sarah"])

        def _down():
            raise RuntimeError("plex.tv unreachable")

        monkeypatch.setattr(privacy_status, "_plextv_client", lambda _store, _mid: SimpleNamespace(list_users=_down))

        body = client.get("/api/privacy/status").json()
        assert body["error"]
        assert body["snapshots_kept"] == 1


class TestAMeasuredUnhideableRowIsNeverPaintedGreen:
    """A run that looked through a profiled account's eyes and SAW other people's rows is a measured
    exposure. `filters_not_enforced` was given this treatment; its sibling `unhideable_rows` was
    missed, so the page printed "Every account hides all N rows that aren't theirs" over the top of
    it — the exact over-claim this whole screen exists to prevent.
    """

    def test_the_summary_escalates_above_clean(self, client: TestClient, monkeypatch):
        TestEnforcement._run(
            client,
            stats={"filters_not_enforced": {}, "unhideable_rows": {"kid": [31, 32]}},
            minutes_ago=10,
        )
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {})

        body = client.get("/api/privacy/status").json()

        assert body["summary"] != "clean", "a measured exposure was reported as a clean bill of health"
        assert body["summary"] == "unhideable"

    def test_it_ranks_below_a_missing_rule(self, client: TestClient, monkeypatch):
        """A missing rule is the one the next run fixes; an unhideable row needs the owner to change
        a Plex parental profile. The actionable verdict leads.

        The setup has to make an account genuinely `missing`, or this asserts nothing: with no rows
        and an empty roster the summary is `unhideable` whichever way the ranking is written, and
        moving `unhideable` above `missing` would leave the test green.
        """
        TestEnforcement._run(
            client,
            stats={"filters_not_enforced": {}, "unhideable_rows": {"kid": [31]}},
            minutes_ago=10,
        )
        _rows_on_plex(monkeypatch, ["sarah", "mike"])
        # sarah's filter carries none of mike's excludes, so she is `missing`.
        _roster(monkeypatch, {"sarah": {"filterMovies": ""}}, ids={"sarah": 1000})

        body = client.get("/api/privacy/status").json()

        assert body["summary"] == "missing", "the fixable verdict must lead"
        assert body["enforcement"]["unhideable"] == {"kid": [31]}, "the measurement still reaches the panel"

    def test_an_unmeasured_run_reports_nothing_rather_than_exposure(self, client: TestClient, monkeypatch):
        """A finished run that recorded neither measurement did not look, so it is no reading at all."""
        TestEnforcement._run(client, stats={}, minutes_ago=10)
        _rows_on_plex(monkeypatch, [])
        _roster(monkeypatch, {})

        body = client.get("/api/privacy/status").json()

        enforcement = body["enforcement"]
        assert (enforcement["measured"], enforcement["unhideable_measured"]) == (False, False)
        assert (enforcement["run_id"], enforcement["unhideable_run_id"]) == (None, None)
        assert body["summary"] == "clean"


def _coded_rows_on_plex(monkeypatch, rows: dict[str, set[str]]) -> None:
    """Per-person rows that carry these group labels (one row each, in a movie library)."""
    from shortlist.server.services import privacy_status

    owned = {
        slug: OwnedRow(
            label=f"Shortlist_{slug}",
            rating_keys=[i],
            section_types={"movie", "show"},
            group_labels=[frozenset(labels)],
            section_keys=["1"],
        )
        for i, (slug, labels) in enumerate(rows.items(), start=1)
    }
    monkeypatch.setattr(
        privacy_status,
        "_plex_client",
        lambda _store: SimpleNamespace(
            owned_collections=lambda: owned,
            owned_row_surfaces=lambda flags=False: [],
        ),
    )


class TestGroupLabels:
    def test_a_person_hidden_only_by_group_labels_is_not_missing(self, client: TestClient, monkeypatch):
        """A trimmed account holds 7 group excludes and no person label. Their rows are hidden, so the page must
        not call them missing, and the 7 group excludes are ours, not "other conditions"."""
        from shortlist.engine.privacy import group_excludes, row_group_labels

        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True, "group_code": 3, "group_verified_code": 3},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True, "group_code": 4},
            ],
        )
        _coded_rows_on_plex(monkeypatch, {"mike": set(row_group_labels(4)), "sarah": set(row_group_labels(3))})
        excludes = ",".join(sorted(group_excludes(3)))
        _roster(monkeypatch, {"sarah": _stored_everywhere(f"label!={excludes}")}, ids={"sarah": 1000})

        sarah = next(a for a in client.get("/api/privacy/status").json()["accounts"] if a["slug"] == "sarah")

        assert sarah["missing"] == []
        assert sarah["state"] == "hiding"
        assert sarah["hides"] == ["shortlist_mike"]
        assert sarah["other_conditions"] == []

    def test_a_partially_coded_person_is_missing_until_their_label_is_back(self, client: TestClient, monkeypatch):
        from shortlist.engine.privacy import group_excludes, row_group_labels

        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True, "group_code": 3, "group_verified_code": 3},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True, "group_code": 4},
            ],
        )
        partial = {label for label in row_group_labels(4) if label.split("_")[1] in "3456"}
        _coded_rows_on_plex(monkeypatch, {"mike": partial, "sarah": set(row_group_labels(3))})
        excludes = ",".join(sorted(group_excludes(3)))

        _roster(monkeypatch, {"sarah": _stored_everywhere(f"label!={excludes}")}, ids={"sarah": 1000})
        before = next(a for a in client.get("/api/privacy/status").json()["accounts"] if a["slug"] == "sarah")
        _roster(monkeypatch, {"sarah": _stored_everywhere(f"label!={excludes},shortlist_mike")}, ids={"sarah": 1000})
        after = next(a for a in client.get("/api/privacy/status").json()["accounts"] if a["slug"] == "sarah")

        assert (before["state"], before["missing"]) == ("missing", ["shortlist_mike"])
        assert (after["state"], after["missing"]) == ("hiding", [])

    def test_group_excludes_in_one_field_do_not_vouch_for_the_other(self, client: TestClient, monkeypatch):
        from shortlist.engine.privacy import group_excludes, row_group_labels

        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True, "group_code": 3, "group_verified_code": 3},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True, "group_code": 4},
            ],
        )
        _coded_rows_on_plex(monkeypatch, {"mike": set(row_group_labels(4))})
        excludes = ",".join(sorted(group_excludes(3)))
        _roster(
            monkeypatch, {"sarah": {"filterMovies": f"label!={excludes}", "filterTelevision": ""}}, ids={"sarah": 1000}
        )

        sarah = next(a for a in client.get("/api/privacy/status").json()["accounts"] if a["slug"] == "sarah")

        assert sarah["missing"] == ["shortlist_mike"]

    def test_group_excludes_the_server_never_verified_are_not_credited(self, client: TestClient, monkeypatch):
        """The writer keeps the person label until the server verified the account's code, so the status must not
        call the person hidden on the strength of excludes the writer would not credit."""
        from shortlist.engine.privacy import group_excludes, row_group_labels

        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True, "group_code": 3},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True, "group_code": 4},
            ],
        )
        _coded_rows_on_plex(monkeypatch, {"mike": set(row_group_labels(4)), "sarah": set(row_group_labels(3))})
        excludes = ",".join(sorted(group_excludes(3)))
        _roster(monkeypatch, {"sarah": _stored_everywhere(f"label!={excludes}")}, ids={"sarah": 1000})

        sarah = next(a for a in client.get("/api/privacy/status").json()["accounts"] if a["slug"] == "sarah")

        assert sarah["missing"] == ["shortlist_mike"]

    def test_a_verification_of_another_code_is_not_credited(self, client: TestClient, monkeypatch):
        from shortlist.engine.privacy import group_excludes, row_group_labels

        _seed_users(
            client,
            [
                {"slug": "sarah", "plex_account_id": 1000, "enabled": True, "group_code": 3, "group_verified_code": 5},
                {"slug": "mike", "plex_account_id": 1001, "enabled": True, "group_code": 4},
            ],
        )
        _coded_rows_on_plex(monkeypatch, {"mike": set(row_group_labels(4)), "sarah": set(row_group_labels(3))})
        excludes = ",".join(sorted(group_excludes(3)))
        _roster(monkeypatch, {"sarah": _stored_everywhere(f"label!={excludes}")}, ids={"sarah": 1000})

        sarah = next(a for a in client.get("/api/privacy/status").json()["accounts"] if a["slug"] == "sarah")

        assert sarah["missing"] == ["shortlist_mike"]
