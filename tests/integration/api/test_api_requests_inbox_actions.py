"""What the request inbox lists for each title, and what reject, restore, delete and clear do to it."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.server.auth import SESSION_COOKIE
from shortlist.server.db.models import Event, Job, RequestCandidate, TrailerFile
from tests.integration.requests_support import _inbox
from tests.integration.requests_support import client as client


class TestRequestsApi:
    def test_requires_owner_session(self, client: TestClient):
        client.cookies.delete(SESSION_COOKIE)
        assert client.get("/api/requests").status_code == 401

    def test_an_over_long_id_list_is_refused_rather_than_500ing(self, client: TestClient):
        """`ids` feeds `.in_()` in five handlers, one bind parameter each. Past SQLite's compiled
        ceiling that is an OperationalError reaching the client as a 500 with a SQL string in it, so
        the list is bounded at the schema and comes back as the 422 every other bad input gets."""
        assert client.post("/api/requests/reject", json={"ids": list(range(1001))}).status_code == 422
        assert client.post("/api/requests/reject", json={"ids": list(range(1000))}).status_code == 200

    def test_list_is_pending_first_then_most_wanted(self, client: TestClient):
        rows = _inbox(client)
        # Pending before sent; within pending, higher demand first.
        assert [r["tmdb_id"] for r in rows] == [20, 10, 30]
        assert rows[-1]["status"] == "sent"

    def test_poster_path_is_served_as_a_path_never_a_url(self, client: TestClient):
        """The inbox builds the image URL, so the API must hand over TMDB's raw path.

        Storing a full URL would bake today's image host and size bucket into every row; a title with
        no artwork gets "" (never null), which is what lets the UI draw a placeholder tile.
        """
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["poster_path"] == "/wanted-film.jpg"
        assert rows[20]["poster_path"] == ""  # seeded without one — absent, not null

    def test_overview_is_served_and_is_empty_never_null_when_absent(self, client: TestClient):
        """The inbox omits the synopsis paragraph on "", and a null would break the typed client."""
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["overview"] == "Two people want this one."
        assert rows[20]["overview"] == ""  # a pre-0071 row, or a title TMDB has no synopsis for

    def test_reject_marks_rejected_and_drops_from_pending(self, client: TestClient):
        body = client.post("/api/requests/reject", json={"ids": [1]}).json()
        assert body["rejected"] == 1
        # The whole body: a handler that stopped returning its one key would answer `{}` with a 200, and the
        # button would look like it worked and report nothing.
        assert set(body) == {"rejected"}
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["status"] == "rejected"

    @pytest.mark.parametrize(("action", "removed"), [("reject", [["movie", 10]]), ("delete", None)])
    def test_only_a_rejected_title_is_taken_out_of_peoples_rows(self, client: TestClient, action, removed):
        with client.app.state.sessions() as session:
            for tmdb_id in (10, 30):  # 30 is sent, so rejecting it changes nothing
                clip = {"section_key": "1", "folder": "f", "rating_key": tmdb_id, "state": "ready"}
                session.add(TrailerFile(tmdb_id=tmdb_id, media="movie", **clip))
            session.commit()

        client.post(f"/api/requests/{action}", json={"ids": [1, 3], "dry_run": True})
        client.post(f"/api/requests/{action}", json={"ids": [1, 3]})

        with client.app.state.sessions() as session:
            queued = [job.payload["rejected"] for job in session.query(Job).filter_by(kind="trailers.remove")]
        assert queued == ([removed] if removed else [])

    def test_reject_leaves_a_sent_title_sent_and_does_not_count_it(self, client: TestClient):
        """A stale selection can still hold an id that was sent meanwhile; rejecting must not rewrite it."""
        body = client.post("/api/requests/reject", json={"ids": [1, 3]}).json()
        assert body["rejected"] == 1
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[30]["status"] == "sent" and rows[10]["status"] == "rejected"

    def test_an_inbox_action_records_the_ids_it_changed_not_the_ids_it_was_sent(self, client: TestClient):
        """A partly skipped batch has to be readable from the log: id 3 is sent, so reject leaves it alone."""
        client.post("/api/requests/reject", json={"ids": [1, 3, 99]})

        with client.app.state.sessions() as session:
            message = session.query(Event).filter_by(scope="requests.reject").one().message
        assert (message["ids"], message["count"]) == ([1], 1)

    def test_every_inbox_action_returns_its_own_count_and_nothing_else(self, client: TestClient):
        """One assertion per action, because each names its count differently and the UI reads the
        name — `deleted` arriving where `cleared` was expected is a silent no-op in the inbox."""
        assert set(client.post("/api/requests/restore", json={"ids": [1]}).json()) == {"restored"}
        assert set(client.post("/api/requests/clear", json={"ids": [3]}).json()) == {"cleared"}
        assert set(client.post("/api/requests/delete", json={"ids": [1]}).json()) == {"deleted"}

    def test_delete_removes_the_row_entirely_leaving_no_tombstone(self, client: TestClient):
        # Delete (unlike reject) removes the row outright, so a later run can re-surface the title.
        assert client.post("/api/requests/delete", json={"ids": [1]}).json()["deleted"] == 1
        assert 10 not in {r["tmdb_id"] for r in _inbox(client)}
        with client.app.state.sessions() as session:
            assert session.get(RequestCandidate, 1) is None

    def test_delete_lifts_a_rejection_so_it_can_come_back(self, client: TestClient):
        # Reject first (a permanent tombstone), then delete it — the block is gone.
        client.post("/api/requests/reject", json={"ids": [1]})
        assert client.post("/api/requests/delete", json={"ids": [1]}).json()["deleted"] == 1
        with client.app.state.sessions() as session:
            assert session.get(RequestCandidate, 1) is None

    def test_delete_never_removes_a_sent_row(self, client: TestClient):
        # `sent` is a load-bearing tombstone: dropping it would let a still-downloading title be seen
        # as missing and re-requested nightly. A delete of a sent id is a no-op, not a removal.
        assert client.post("/api/requests/delete", json={"ids": [3]}).json()["deleted"] == 0
        with client.app.state.sessions() as session:
            assert session.get(RequestCandidate, 3) is not None  # id 3 is the seeded "Sent Film"

    def test_clear_hides_a_sent_row_but_keeps_the_tombstone(self, client: TestClient):
        # "Clear from log" hides a sent title from the inbox, but the row stays (status still sent,
        # hidden=True) so a still-downloading title can't be seen as missing and re-requested.
        assert client.post("/api/requests/clear", json={"ids": [3]}).json()["cleared"] == 1
        # Gone from the inbox list...
        assert 30 not in {r["tmdb_id"] for r in _inbox(client)}
        # ...but still on file as a sent tombstone.
        with client.app.state.sessions() as session:
            row = session.get(RequestCandidate, 3)
            assert row is not None and row.status == "sent" and row.hidden is True
        # Idempotent: clearing an already-hidden row is a no-op (nothing left to hide).
        assert client.post("/api/requests/clear", json={"ids": [3]}).json()["cleared"] == 0

    def test_clear_ignores_a_pending_row(self, client: TestClient):
        # Clear is for the send log only; a pending id (id 2) has Delete/Reject, so clear is a no-op.
        assert client.post("/api/requests/clear", json={"ids": [2]}).json()["cleared"] == 0
        assert 20 in {r["tmdb_id"] for r in _inbox(client)}

    def test_restore_moves_a_rejected_title_back_to_pending(self, client: TestClient):
        # "Allow again": a rejected title returns to Waiting immediately, ready to send — not deleted.
        client.post("/api/requests/reject", json={"ids": [1]})
        assert client.post("/api/requests/restore", json={"ids": [1]}).json()["restored"] == 1
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["status"] == "pending"  # back in the waiting queue, metadata intact

    def test_restore_only_touches_rejected_rows(self, client: TestClient):
        # A pending row (id 2) and a sent row (id 3) must be left exactly as they are.
        body = client.post("/api/requests/restore", json={"ids": [2, 3]}).json()
        assert body["restored"] == 0
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[20]["status"] == "pending" and rows[30]["status"] == "sent"

    def test_list_surfaces_stored_tags(self, client: TestClient):
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["tags"] == ["kids", "sarah"]  # what the run recorded, round-tripped to the UI
        assert rows[20]["tags"] == []  # a title queued with no tags carries none

    def test_list_surfaces_who_wanted_each_title(self, client: TestClient):
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["wanters"] == ["Sarah", "Mike"]  # the "who" behind the demand count
        assert rows[20]["wanters"] == []  # a pre-wanters row (or none recorded) carries none

    def test_list_says_why_the_request_filter_held_a_title(self, client: TestClient):
        with client.app.state.sessions() as session:
            session.get(RequestCandidate, 1).detail = "held by your request filter: genre Music"
            session.commit()

        rows = {r["id"]: r for r in _inbox(client)}

        assert rows[1]["held_by"] == "genre Music"
        assert [row["held_by"] for key, row in rows.items() if key != 1] == [""] * (len(rows) - 1)


class TestTheInboxNamesTheRowThatClaimedIt:
    """`row_slug` decides which Sonarr/Radarr target an approval uses, and the inbox could not show
    it: the column was persisted correctly but never serialised, so the UI had no way to tell the
    owner where an approval would land. Found while interpreting a live two-row run (2026-08-18)."""

    def test_the_claiming_row_is_exposed(self, client: TestClient):
        with client.app.state.sessions() as session:
            session.query(RequestCandidate).filter_by(id=1).one().row_slug = "kids"
            session.commit()

        row = next(r for r in _inbox(client) if r["id"] == 1)

        assert row["row_slug"] == "kids"

    def test_a_pre_per_row_candidate_reports_null_rather_than_guessing(self, client: TestClient):
        """Null is the honest answer for anything queued before per-row settings — it falls back to
        the global config, and inventing a row here would name one that never claimed it."""
        row = next(r for r in _inbox(client) if r["id"] == 2)

        assert row["row_slug"] is None
