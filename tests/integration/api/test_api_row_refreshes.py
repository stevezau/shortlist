"""A row's `triggers` on `/api/collections`, its refresh list, and watch runs staying out of the run list."""

from __future__ import annotations

from fastapi.testclient import TestClient

from shortlist.server.db.models import RowRefresh, Run, User


def test_triggers_and_the_gap_round_trip_through_create_and_patch(client: TestClient):
    plain = client.post("/api/collections", json={"name": "Plain"}).json()
    trigger = {
        "event": "finished_film",
        "genres": ["Crime"],
        "genre_rule": "except",
        "libraries": ["1"],
        "in_row": True,
    }

    patched = client.patch(
        f"/api/collections/{plain['id']}", json={"name": "Plain", "triggers": [trigger], "trigger_gap_minutes": 30}
    )
    created = client.post("/api/collections", json={"name": "Fresh", "triggers": [{"event": "finished_show"}]})

    assert (plain["triggers"], plain["trigger_gap_minutes"]) == ([], None)
    assert patched.status_code == 200, patched.json()
    assert (patched.json()["triggers"], patched.json()["trigger_gap_minutes"]) == (
        [trigger | {"any_library": False}],
        30,
    )
    assert created.json()["triggers"] == [
        {
            "event": "finished_show",
            "genres": [],
            "genre_rule": "only",
            "libraries": [],
            "any_library": False,
            "in_row": False,
        }
    ]


def test_an_unknown_event_is_refused(client: TestClient):
    response = client.post("/api/collections", json={"name": "No", "triggers": [{"event": "started_film"}]})

    assert response.status_code == 422


def test_refreshes_lists_the_newest_twenty(client: TestClient):
    row = client.post("/api/collections", json={"name": "Listed"}).json()
    with client.app.state.sessions() as session:
        sarah = session.query(User).filter_by(slug="sarah").one().id
        for i in range(22):
            cause = {"event": "finished_film", "title": f"Film {i}", "year": 2000}
            session.add(RowRefresh(collection_id=row["id"], user_id=sarah, status="done", cause=cause, added=i))
        session.commit()

    listed = client.get(f"/api/collections/{row['id']}/refreshes").json()["refreshes"]

    assert len(listed) == 20
    assert (listed[0]["title"], listed[0]["person"], listed[0]["added"]) == ("Film 21", "sarah", 21)
    assert client.get("/api/collections/999999/refreshes").status_code == 404


def test_a_refresh_says_when_it_is_due_what_changed_and_which_run(client: TestClient):
    row = client.post("/api/collections", json={"name": "Listed"}).json()
    with client.app.state.sessions() as session:
        sarah = session.query(User).filter_by(slug="sarah").one().id
        run = Run(trigger="watch", status="ok")
        session.add(run)
        session.flush()
        done = {"event": "finished_film", "title": "Heat", "run_id": run.id}
        session.add(RowRefresh(collection_id=row["id"], user_id=sarah, status="done", cause=done, added=3, removed=2))
        waiting = {"event": "finished_film", "title": "Ronin", "run_id": None}
        session.add(RowRefresh(collection_id=row["id"], user_id=sarah, status="waiting", cause=waiting))
        session.commit()
        run_id = run.id

    listed = client.get(f"/api/collections/{row['id']}/refreshes").json()["refreshes"]

    by_title = {entry["title"]: entry for entry in listed}
    assert (by_title["Heat"]["changed"], by_title["Heat"]["run_id"], by_title["Heat"]["due_at"]) == (3, run_id, None)
    assert (by_title["Ronin"]["run_id"], by_title["Ronin"]["changed"]) == (None, 0)
    assert by_title["Ronin"]["due_at"]


def test_watch_runs_are_listed_only_on_request(client: TestClient):
    with client.app.state.sessions() as session:
        session.add(Run(trigger="schedule", status="ok"))
        session.add(Run(trigger="watch", status="ok"))
        session.commit()

    assert [r["trigger"] for r in client.get("/api/runs").json()] == ["schedule"]
    assert sorted(r["trigger"] for r in client.get("/api/runs?watch=true").json()) == ["schedule", "watch"]


def test_a_shared_row_cannot_refresh_more_than_once_an_hour(client: TestClient):
    refused = client.post("/api/collections", json={"name": "Everyone", "build": "shared", "trigger_gap_minutes": 59})
    row = client.post("/api/collections", json={"name": "Mine", "trigger_gap_minutes": 10}).json()
    switched = client.patch(f"/api/collections/{row['id']}", json={"name": "Mine", "build": "shared"})
    hourly = client.patch(
        f"/api/collections/{row['id']}", json={"name": "Mine", "build": "shared", "trigger_gap_minutes": 60}
    )

    assert refused.status_code == 422
    assert "A shared row can refresh at most once an hour." in refused.text
    assert switched.status_code == 422
    assert hourly.status_code == 200, hourly.json()
