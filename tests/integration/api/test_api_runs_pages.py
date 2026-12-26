"""What the Runs pages read and clear: shared rows in a row's run list, backfilled pick details, trace
flags, the stored pick shape and the record left by clearing history."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, inspect

from shortlist.server.db.models import Event, PickRow, Run, RunLogLine, RunSharedRow, RunUser, User


def _run(client: TestClient, *, dry_run: bool = False) -> tuple[int, int]:
    """A finished run with nothing in it, and the id of a seeded person."""
    with client.app.state.sessions() as session:
        user_id = session.query(User).filter_by(slug="sarah").one().id
        run = Run(trigger="manual", status="ok", dry_run=dry_run)
        session.add(run)
        session.commit()
        return run.id, user_id


def _add(client: TestClient, *records) -> None:
    with client.app.state.sessions() as session:
        session.add_all(records)
        session.commit()


def _shared(run_id: int, **fields) -> RunSharedRow:
    values = {"status": "ok", "delivered_at": datetime(2026, 12, 1, tzinfo=UTC)} | fields
    return RunSharedRow(run_id=run_id, collection_slug="house", **values)


def _pick(run_id: int, user_id: int, **fields) -> PickRow:
    values = {"tmdb_id": 1, "media_type": "movie", "rating_key": 11, "rank": 1, "title": "Dune"} | fields
    return PickRow(run_id=run_id, user_id=user_id, **values)


class TestRunsFilteredByRow:
    def test_a_delivered_shared_row_lists_its_run(self, client: TestClient):
        run_id, _ = _run(client)
        _add(client, _shared(run_id))

        assert [r["id"] for r in client.get("/api/runs?collection=house").json()] == [run_id]

    @pytest.mark.parametrize(
        ("dry_run", "fields"),
        [
            (False, {"status": "skipped"}),
            (False, {"status": "error"}),
            (False, {"delivered_at": None}),
            (True, {}),
        ],
    )
    def test_a_shared_row_that_delivered_nothing_is_not_listed(self, client: TestClient, dry_run, fields):
        run_id, _ = _run(client, dry_run=dry_run)
        _add(client, _shared(run_id, **fields))

        assert client.get("/api/runs?collection=house").json() == []


class TestClearingRunHistory:
    def test_it_removes_the_log_lines_and_records_who_cleared_how_many(self, client: TestClient):
        run_id, _ = _run(client)
        _add(client, RunLogLine(run_id=run_id, seq=1, ts=datetime(2026, 12, 1, tzinfo=UTC), stage="done"))

        assert client.delete("/api/runs").json() == {"deleted": 1}

        with client.app.state.sessions() as session:
            assert session.query(RunLogLine).count() == 0
            audit = session.query(Event).filter_by(scope="runs.cleared").one()
            assert audit.level == "info"
            assert audit.message["deleted"] == 1
            assert audit.message["actor"]["account_id"] == 555000001


class TestBackfilledPickDetails:
    def test_each_row_and_library_gets_the_details_of_its_own_pick(self, client: TestClient):
        run_id, user_id = _run(client)
        one = {"rank": 1, "title": "Dune", "tmdb_id": 1, "media_type": "movie"}
        breakdown = [
            {"row_slug": "picked", "library_key": "1", "picks": [one]},
            {"row_slug": "because", "library_key": "2", "picks": [one]},
        ]
        _add(
            client,
            RunUser(run_id=run_id, user_id=user_id, status="ok", breakdown=breakdown),
            _pick(run_id, user_id, collection_slug="picked", section_key="1", rating_key=11, sources="tmdb_similar"),
            _pick(run_id, user_id, collection_slug="because", section_key="2", rating_key=22, sources="llm_web"),
        )

        entries = client.get(f"/api/runs/{run_id}").json()["users"][0]["breakdown"]

        assert [(e["picks"][0]["rating_key"], e["picks"][0]["sources"]) for e in entries] == [
            (11, ["tmdb_similar"]),
            (22, ["llm_web"]),
        ]

    def test_a_pick_recorded_without_a_row_or_library_is_still_matched_by_title(self, client: TestClient):
        run_id, user_id = _run(client)
        entry = {"row_slug": "picked", "library_key": "1", "picks": [{"tmdb_id": 1, "media_type": "movie"}]}
        _add(
            client,
            RunUser(run_id=run_id, user_id=user_id, status="ok", breakdown=[entry]),
            _pick(run_id, user_id, collection_slug="", section_key="", rating_key=33),
        )

        picks = client.get(f"/api/runs/{run_id}").json()["users"][0]["breakdown"][0]["picks"]

        assert picks[0]["rating_key"] == 33

    def test_an_affinity_already_in_the_breakdown_is_kept(self, client: TestClient):
        run_id, user_id = _run(client)
        stored = {"tmdb_id": 1, "media_type": "movie", "sources": [], "affinity": 0.25}
        _add(
            client,
            RunUser(
                run_id=run_id,
                user_id=user_id,
                status="ok",
                breakdown=[{"row_slug": "picked", "library_key": "1", "picks": [stored]}],
            ),
            _pick(run_id, user_id, collection_slug="picked", section_key="1", affinity=0.9),
        )

        picks = client.get(f"/api/runs/{run_id}").json()["users"][0]["breakdown"][0]["picks"]

        assert picks[0]["affinity"] == 0.25


class TestTraceFlags:
    @pytest.mark.parametrize(
        ("trace", "expected"),
        [(None, []), ({"history": {}}, []), ({"exclusions_skipped": ["picked"]}, ["picked"])],
    )
    def test_the_run_page_gets_the_rows_that_set_their_rules_aside(self, client: TestClient, trace, expected):
        run_id, user_id = _run(client)
        _add(client, RunUser(run_id=run_id, user_id=user_id, status="ok", trace=trace))

        assert client.get(f"/api/runs/{run_id}").json()["users"][0]["exclusions_skipped"] == expected

    @pytest.mark.parametrize(
        ("trace", "expected"),
        [({}, False), (None, False), ({"picks": []}, False), ({"history": {}, "picks": []}, True)],
    )
    def test_has_trace_ignores_the_picks_a_dry_run_keeps_there(self, client: TestClient, trace, expected):
        run_id, user_id = _run(client, dry_run=True)
        _add(client, RunUser(run_id=run_id, user_id=user_id, status="skipped", trace=trace))

        assert client.get(f"/api/runs/{run_id}").json()["users"][0]["has_trace"] is expected

    def test_the_trace_endpoint_leaves_the_stored_picks_out(self, client: TestClient):
        run_id, user_id = _run(client, dry_run=True)
        _add(client, RunUser(run_id=run_id, user_id=user_id, status="ok", trace={"seeds": [], "picks": []}))

        assert client.get(f"/api/runs/{run_id}/users/{user_id}/trace").json()["trace"] == {"seeds": []}

    @pytest.mark.parametrize(("trace", "expected"), [({}, False), ({"gathers": []}, True)])
    def test_a_shared_row_says_whether_it_has_a_trace(self, client: TestClient, trace, expected):
        run_id, _ = _run(client)
        _add(client, _shared(run_id, trace=trace))

        assert client.get(f"/api/runs/{run_id}").json()["shared_rows"][0]["has_trace"] is expected

    @pytest.mark.parametrize("path", ["/api/runs/{run}", "/api/users/{user}/runs"])
    def test_pages_that_only_need_the_flag_never_read_a_trace(self, client: TestClient, path):
        run_id, user_id = _run(client)
        _add(client, RunUser(run_id=run_id, user_id=user_id, status="ok", trace={"seeds": []}))
        statements: list[str] = []
        engine = client.app.state.sessions.kw["bind"]

        def record(_conn, _cursor, statement, parameters, *_args):
            # Two wrappers answer in SQL: a flag, and the few row slugs under this one key.
            statement = statement.replace("json_remove(run_users.trace", "")
            if "$.exclusions_skipped" in parameters:
                statement = statement.replace("json_extract(run_users.trace", "")
            statements.append(statement)

        event.listen(engine, "before_cursor_execute", record)
        try:
            assert client.get(path.format(run=run_id, user=user_id)).status_code == 200
        finally:
            event.remove(engine, "before_cursor_execute", record)

        selected = " ".join(statements)
        assert "run_users.status" in selected, "no run_users query was recorded"
        assert "run_users.trace" not in selected

    @pytest.mark.parametrize("model", [RunUser, RunSharedRow])
    def test_loading_a_run_record_leaves_its_trace_unread_until_asked(self, client: TestClient, model):
        """Every reader gets this, not only the routes that remember to ask for it."""
        run_id, user_id = _run(client)
        _add(client, RunUser(run_id=run_id, user_id=user_id, status="ok", trace={"seeds": []}))
        _add(client, _shared(run_id, trace={"gathers": []}))

        with client.app.state.sessions() as session:
            record = session.query(model).filter_by(run_id=run_id).one()

            assert "trace" in inspect(record).unloaded
            assert record.trace  # still there for the trace views, read on first use


class TestStoredPicks:
    def test_a_shared_row_pick_missing_fields_still_renders(self, client: TestClient):
        run_id, _ = _run(client)
        _add(client, _shared(run_id, picks=[{"title": "Dune", "reason": None}]))

        pick = client.get(f"/api/runs/{run_id}").json()["shared_rows"][0]["picks"][0]

        assert (pick["title"], pick["reason"], pick["rating_key"], pick["sources"]) == ("Dune", "", 0, [])

    def test_a_dry_run_pick_with_no_reason_still_renders(self, client: TestClient):
        run_id, user_id = _run(client, dry_run=True)
        _add(client, RunUser(run_id=run_id, user_id=user_id, status="ok", trace={"picks": [{"title": "Dune"}]}))

        response = client.get(f"/api/runs/{run_id}")

        assert response.status_code == 200
        assert response.json()["users"][0]["picks"][0]["reason"] == ""


def test_a_delivered_ai_search_pick_alone_means_the_ai_search_ran(client: TestClient):
    """A search answered from the cache with no token report leaves only the pick as evidence."""
    run_id, user_id = _run(client)
    entry = {"row_slug": "picked", "library_key": "1", "picks": [{"title": "A", "rank": 1, "sources": ["llm_web"]}]}
    _add(client, RunUser(run_id=run_id, user_id=user_id, status="ok", breakdown=[entry]))

    assert client.get(f"/api/runs/{run_id}").json()["web_share"] == {"picked": 1.0, "all": 1.0}
