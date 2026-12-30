"""Row ideas through the API: what the AI is sent, what comes back, and who may ask."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.curator.base import AgentTurn, PlanError
from shortlist.engine.curator.chatgpt import SIGN_IN_AGAIN
from shortlist.server.auth import CSRF_HEADER
from shortlist.server.db.models import AgentRun, Collection, User, WatchedTitle
from shortlist.server.services.agents import owner_ai, records
from shortlist.server.services.agents.lists import NO_PROVIDER, NOT_INDEXED
from shortlist.server.services.chatgpt import tokens
from shortlist.server.services.runs import context_builder
from tests.unit.engine.agent.support import ScriptedCurator, calls, library_table, search
from tests.unit.server.services.chatgpt_support import connect, put

FIVE = [f"m{n}" for n in range(1, 6)]
IDEA = {
    "name": "🎭 Quiet Dramas",
    "for": "everyone",
    "why": "People here like a slow drama.",
    "facts": ["f1"],
    "how": "Slow, well rated dramas.",
    "titles": FIVE,
    "kind": "film",
}
WEEKNIGHT = IDEA | {
    "name": "Short Enough for Tonight",
    "for": "each person",
    "max_minutes": 100,
    "year_from": 2000,
    "days": ["Monday", "Tuesday"],
}
IDEAS = calls(("suggest_rows", {"ideas": [IDEA, WEEKNIGHT, IDEA | {"name": "Third"}]}))


@pytest.fixture
def table(client: TestClient, monkeypatch, tmp_path):
    made = library_table(tmp_path)
    monkeypatch.setattr(type(client.app.state.run_service), "library_table", property(lambda _: made))
    return made


def provide(monkeypatch, *script) -> ScriptedCurator:
    """A scripted model in place of the provider the owner saved."""
    curator = ScriptedCurator(*script)
    monkeypatch.setattr(owner_ai, "saved_curator", lambda *_args, **_kwargs: curator)
    return curator


def test_ideas_are_found_and_read_back(client: TestClient, monkeypatch, table):
    provide(monkeypatch, search("drama"), IDEAS)
    assert client.get("/api/row-ideas").json() == {"run": None, "ideas": [], "found_at": None}

    started = client.post("/api/row-ideas")

    assert started.status_code == 202, started.text
    found = client.get("/api/row-ideas").json()
    run = found["run"]
    assert (run["id"], run["status"], run["error"], run["tokens"]) == (started.json()["run_id"], "ok", None, 200)
    assert [(step["tool"], step["asked"], step["found"]) for step in run["steps"]] == [
        ("search_library", "drama", 12),
        ("suggest_rows", "", 3),
    ]
    first, second, _ = found["ideas"]
    assert first | {"titles": []} == {
        "name": "🎭 Quiet Dramas",
        "scope": "everyone",
        "why": "People here like a slow drama.",
        "facts": ["The libraries hold 12 films and 0 shows."],
        "prompt": "Slow, well rated dramas.",
        "titles": [],
        "media": "movie",
        "max_runtime": None,
        "min_year": None,
        "max_year": None,
        "show_days": [],
    }
    assert first["titles"][0] == {"tmdb_id": 1, "media": "movie", "title": "Film 1", "year": 2001, "rating_key": 1001}
    assert (second["scope"], second["max_runtime"], second["min_year"], second["show_days"]) == (
        "person",
        100,
        2000,
        [1, 2],
    )
    assert found["found_at"] == run["finished_at"]


def test_the_ai_is_sent_counts_and_rows_and_nobodys_name(client: TestClient, monkeypatch, table):
    state = client.app.state
    with state.sessions() as session:
        people = [
            User(plex_account_id=900 + n, username=name, slug=name.lower(), enabled=True)
            for n, name in enumerate(("Marguerite", "Bartholomew"))
        ]
        session.add_all(people)
        session.flush()
        for person in people:
            session.add(
                WatchedTitle(
                    user_id=person.id,
                    section_key="1",
                    rating_key=1003,
                    tmdb_id=3,
                    media_type="movie",
                    viewed_at=datetime.now(UTC) - timedelta(days=2),
                )
            )
        session.add(Collection(slug="hers", name="Films for Marguerite", build="shared", media="movie", enabled=False))
        session.commit()
    curator = provide(monkeypatch, search(), IDEAS)

    client.post("/api/row-ideas")

    system, conversation = curator.seen[-1]
    sent = system + "".join(
        part.text for turn in conversation for part in (turn if isinstance(turn, list) else [turn]) if part.text
    )
    assert "Film 3 (2003) by 2 people" in sent and "watched by 2 here" in sent
    assert "- Films for {user} (one list for everyone, films, switched off)" in sent
    assert "Watch it again: Rewatches" in sent
    assert "marguerite" not in sent.lower() and "bartholomew" not in sent.lower()


@pytest.mark.parametrize(
    ("watched", "row_sees_counts", "said_of_titles"),
    [
        ({"ann": [3], "ben": [3]}, True, True),
        ({"ann": [3], "ben": [4]}, False, True),
        ({"ann": [], "ben": []}, False, False),
    ],
)
def test_the_ai_is_told_what_is_known_about_watching(
    client: TestClient, monkeypatch, table, watched, row_sees_counts, said_of_titles
):
    with client.app.state.sessions() as session:
        for n, (name, films) in enumerate(watched.items()):
            person = User(plex_account_id=900 + n, username=name, slug=name, enabled=True)
            session.add(person)
            session.flush()
            for film in films:
                session.add(
                    WatchedTitle(
                        user_id=person.id,
                        section_key="1",
                        rating_key=1000 + film,
                        tmdb_id=film,
                        media_type="movie",
                        viewed_at=datetime.now(UTC) - timedelta(days=200),
                    )
                )
        session.commit()
    curator = provide(monkeypatch, search(), IDEAS)

    client.post("/api/row-ideas")

    system, conversation = curator.seen[-1]
    assert ("It sees how many people here have watched each title" in system) is row_sees_counts
    assert ("It can't see what has been watched" in system) is not row_sees_counts
    [looked_up] = conversation[-1]
    assert ("few or none here have watched it" in looked_up.text) is said_of_titles
    # An AI row made from the idea is offered the same counts.
    assert client.get("/api/agent-rows/status").json()["popular_available"] is row_sees_counts


def test_new_ideas_are_told_the_old_ones(client: TestClient, monkeypatch, table):
    provide(monkeypatch, search(), IDEAS)
    client.post("/api/row-ideas")
    more = [IDEA | {"name": name} for name in ("Quiet dramas", "Four", "Five", "Six")]
    curator = provide(monkeypatch, search(), calls(("suggest_rows", {"ideas": more})))

    client.post("/api/row-ideas")

    assert "- 🎭 Quiet Dramas" in curator.seen[0][1][0].text
    # The same name again is the same idea.
    assert [idea["name"] for idea in client.get("/api/row-ideas").json()["ideas"]] == ["Four", "Five", "Six"]


def test_a_failed_search_says_why_and_keeps_the_ideas_there_were(client: TestClient, monkeypatch, table):
    provide(monkeypatch, search(), IDEAS)
    client.post("/api/row-ideas")
    before = client.get("/api/row-ideas").json()
    provide(monkeypatch, PlanError("Your Claude plan has reached its limit."))

    client.post("/api/row-ideas")

    after = client.get("/api/row-ideas").json()
    assert (after["run"]["status"], after["run"]["error"]) == ("failed", "Your Claude plan has reached its limit.")
    assert (after["ideas"], after["found_at"]) == (before["ideas"], before["found_at"])


def test_a_search_that_breaks_still_ends(client: TestClient, monkeypatch, table):
    provide(monkeypatch, search())
    monkeypatch.setattr("shortlist.server.services.ideas.finder.count_facts", lambda _: 1 / 0)

    client.post("/api/row-ideas")

    run = client.get("/api/row-ideas").json()["run"]
    assert run["status"] == "failed" and run["error"].startswith("Something went wrong")
    provide(monkeypatch, search(), IDEAS)
    assert client.post("/api/row-ideas").status_code == 202


def test_one_search_at_a_time(client: TestClient, monkeypatch, table):
    provide(monkeypatch, search(), IDEAS)
    with client.app.state.sessions() as session:
        running = records.claim(session, collection_id=None, user_id=None, cause=records.IDEAS)
    try:
        assert client.get("/api/row-ideas").json()["run"]["status"] == "running"
        second = client.post("/api/row-ideas")
        assert (second.status_code, second.json()["detail"]) == (409, "Shortlist is already looking for ideas.")
        # A list being tried is another matter.
        with client.app.state.sessions() as session:
            records.release(records.claim(session, collection_id=None, user_id=None, cause="try"))
    finally:
        records.release(running)

    # Nothing in this process is working on it, so it was cut off by a restart.
    cut_off = client.get("/api/row-ideas").json()["run"]
    assert (cut_off["status"], cut_off["error"]) == ("failed", records.INTERRUPTED)


def test_a_name_cut_short_in_a_long_request_does_not_get_through(client: TestClient, monkeypatch, table):
    with client.app.state.sessions() as session:
        session.add(User(plex_account_id=900, username="Bartholomew", slug="bartholomew", enabled=True))
        # The request is cut at 200 characters, in the middle of the name.
        prompt = "Slow films. ".ljust(196, "x") + " Bartholomew likes them."
        session.add(Collection(slug="slow", name="Slow", build="shared", theme_mode="agent", agent_prompt=prompt))
        session.commit()
    curator = provide(monkeypatch, search(), IDEAS)

    client.post("/api/row-ideas")

    sent = str(curator.seen)
    assert "Slow films." in sent and "Bar" not in sent


def test_removing_a_person_takes_the_ideas_with_them(client: TestClient, monkeypatch, table):
    provide(monkeypatch, search(), IDEAS)
    client.post("/api/row-ideas")
    with client.app.state.sessions() as session:
        gone = User(plex_account_id=900, username="gone", slug="gone", enabled=True, departed_at=datetime.now(UTC))
        session.add(gone)
        session.commit()
        user_id = gone.id

        running = records.claim(session, collection_id=None, user_id=None, cause=records.IDEAS)

    try:
        assert client.delete(f"/api/users/{user_id}").status_code == 200

        # The search under way keeps its record, or its id would go to the next AI run.
        left = client.get("/api/row-ideas").json()
        assert (left["run"]["id"], left["run"]["status"], left["ideas"]) == (running, "running", [])
    finally:
        records.release(running)


def test_without_an_ai_or_a_library_there_is_a_sentence(client: TestClient, monkeypatch, tmp_path):
    unread = client.post("/api/row-ideas")
    monkeypatch.setattr(
        type(client.app.state.run_service), "library_table", property(lambda _: library_table(tmp_path))
    )
    no_ai = client.post("/api/row-ideas")

    assert (unread.status_code, unread.json()["detail"]) == (409, NOT_INDEXED)
    assert (no_ai.status_code, no_ai.json()["detail"]) == (409, NO_PROVIDER)
    with client.app.state.sessions() as session:
        assert session.query(AgentRun).count() == 0


def test_an_ended_plan_sign_in_is_not_replaced_by_the_api_key(client: TestClient, monkeypatch, table):
    curator = provide(monkeypatch, search(), IDEAS)
    # The real choice of client, so that the ended sign-in is what refuses it.
    monkeypatch.setattr(owner_ai, "saved_curator", context_builder.saved_curator)
    monkeypatch.setattr(context_builder, "make_curator", lambda *_args, **_kwargs: curator)
    connect(client.app.state)
    put(client.app.state, tokens.CONNECTION_KEY, json.dumps({"id_token": "x"}))

    refused = client.post("/api/row-ideas")

    assert (refused.status_code, refused.json()["detail"]) == (409, SIGN_IN_AGAIN)
    assert curator.seen == []


def test_only_the_owners_browser_may_ask(client: TestClient, monkeypatch, table):
    curator = provide(monkeypatch, search(), IDEAS)
    bearer = {"Authorization": "Bearer anything"}

    by_token = client.post("/api/row-ideas", headers=bearer)
    read_by_token = client.get("/api/row-ideas", headers=bearer)
    del client.headers[CSRF_HEADER]
    forged = client.post("/api/row-ideas")
    client.cookies.clear()
    signed_out = client.get("/api/row-ideas")

    assert (by_token.status_code, read_by_token.status_code, forged.status_code) == (403, 403, 403)
    assert signed_out.status_code == 401
    assert curator.seen == []


def test_a_search_is_not_an_ai_rows_run(client: TestClient, monkeypatch, table):
    provide(monkeypatch, search(), IDEAS)
    run_id = client.post("/api/row-ideas").json()["run_id"]

    assert client.get(f"/api/agent-rows/runs/{run_id}").status_code == 404


def test_an_ai_that_only_talks_ends_in_a_sentence(client: TestClient, monkeypatch, table):
    provide(monkeypatch, *[AgentTurn(text="Sure!", calls=(), stop="done", raw=None)] * 2)

    client.post("/api/row-ideas")

    assert client.get("/api/row-ideas").json()["run"]["error"] == "The AI stopped without giving any ideas. Try again."
