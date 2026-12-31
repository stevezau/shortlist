"""Suggestions: the facts code counts, what the AI is sent, and what accepting or declining does."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.server.db.models import Collection, Delivery, Event, PickRow, Suggestion, User
from shortlist.server.scheduler import build_scheduler
from shortlist.server.services import jobs
from shortlist.server.services.suggestions import store
from shortlist.server.settings_store import SettingsStore

NAMES = ["Quillon", "Berrin", "Tavish", "Orla", "Fenwick", "Maribel", "Osric", "Delphine", "Ignatius", "Perpetua"]


def seed_row(
    client: TestClient,
    *,
    slug: str = "docs",
    name: str = "Documentaries",
    people: int = 10,
    played: int = 1,
    age: int = 30,
    stale: int | None = None,
    **values,
) -> int:
    """A per-person row delivered ``age`` days ago to ``people``, ``played`` of whom played from it.

    ``stale`` is how many days ago its newest title entered; None for yesterday.
    """
    now = datetime.now(UTC)
    with client.app.state.sessions() as session:
        row = Collection(slug=slug, name=name, **values)
        session.add(row)
        session.flush()
        for i, person in enumerate(NAMES[:people]):
            user = session.scalar(select(User).where(User.slug == person.lower()))
            if user is None:
                user = User(plex_account_id=700 + i, username=person, slug=person.lower(), enabled=True)
                session.add(user)
                session.flush()
            session.add(Delivery(collection_slug=slug, user_slug=user.slug, library_key="1", rating_key=i + 1))
            newest = now - timedelta(days=1 if stale is None else stale)
            # Weekly deliveries, so the stretch is unbroken; the second title enters at ``newest``.
            weekly = [now - timedelta(days=d) for d in range(age, 0, -7)] + [now - timedelta(hours=1)]
            for tmdb_id, deliveries in ((1, weekly), (2, [newest, *(d for d in weekly if d > newest)])):
                for created in deliveries:
                    session.add(
                        PickRow(
                            user_id=user.id,
                            tmdb_id=tmdb_id,
                            media_type="movie",
                            rating_key=tmdb_id,
                            rank=tmdb_id,
                            collection_slug=slug,
                            created_at=created,
                            watched_at=now - timedelta(days=3) if i < played and tmdb_id == 1 else None,
                        )
                    )
        session.commit()
        return row.id


def check(client: TestClient) -> list[dict]:
    response = client.post("/api/suggestions/check")
    assert response.status_code == 200, response.text
    return response.json()["suggestions"]


def kinds(client: TestClient) -> list[str]:
    return [s["kind"] for s in check(client)]


class FakeCurator:
    can_complete = True
    last_tokens = 120

    def __init__(self, reply: dict | str | None = None):
        self.reply = reply
        self.prompts: list[str] = []

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        self.prompts.append(system + "\n" + user)
        if self.reply is None:
            raise RuntimeError("no answer")
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply)


class Trending:
    def trending(self, media, window="week"):
        return [{"id": i} for i in range(100, 108)] if media is MediaType.MOVIE else []


@pytest.fixture
def ai(client, monkeypatch, tmp_path):
    """Install a scripted model, TMDB trending and a library holding six of the trending films."""
    table = LibraryTable(tmp_path / "trending.db")
    table.replace_section(
        "1", "sig", [TitleRow("1", i, i, MediaType.MOVIE, f"Film {i - 99}", year=2020) for i in range(100, 106)]
    )
    service = client.app.state.run_service
    monkeypatch.setattr(service, "_library_table", table, raising=False)
    monkeypatch.setattr(type(service), "library_table", property(lambda self: table))
    monkeypatch.setattr(service, "build_tmdb_only", lambda: Trending())

    def use(reply=None) -> FakeCurator:
        curator = FakeCurator(reply)
        monkeypatch.setattr(store, "_curator", lambda session, secrets: curator)
        return curator

    return use


def test_the_facts_shown_are_the_counts(client: TestClient):
    seed_row(client, people=10, played=1)

    (only,) = check(client)

    assert only["kind"] == "fewer_people"
    assert only["title"] == "Show Documentaries to fewer people"
    assert only["reason"] == "10 people have this row and 1 played something from it in the last 30 days."


# The eleventh is the account the test server starts with, which was never given a row of its own.
@pytest.mark.parametrize(("build", "people"), [("per_person", 9), ("shared", 11)])
def test_a_paused_person_counts_only_for_a_row_everybody_shares(client: TestClient, build, people):
    """No run builds them a row of their own, and they still see the ones that are the same for all."""
    seed_row(client, people=10, played=1, build=build)
    with client.app.state.sessions() as session:
        session.scalars(select(User).where(User.slug == "perpetua")).one().prefs = {"paused": True}
        session.commit()

    (only,) = check(client)

    assert only["reason"] == f"{people} people have this row and 1 played something from it in the last 30 days."


def test_a_row_nobody_played_is_offered_to_be_turned_off_only(client: TestClient):
    seed_row(client, people=6, played=0, stale=20)

    assert kinds(client) == ["turn_off"]


@pytest.mark.parametrize(("age", "people"), [(20, 10), (30, 4)])
def test_a_young_or_small_row_says_nothing(client: TestClient, age, people):
    seed_row(client, age=age, people=people, played=0)

    assert check(client) == []


def test_a_fifth_of_the_people_playing_is_enough_to_say_nothing(client: TestClient):
    seed_row(client, people=10, played=2)

    assert check(client) == []


def test_unchanged_titles_are_offered_weekly_refresh(client: TestClient):
    seed_row(client, played=5, stale=26, refresh_days=30)

    (only,) = check(client)

    assert (only["kind"], only["title"]) == ("refresh_days", "Refresh Documentaries weekly")
    assert only["reason"] == "Its titles have been the same for 26 days."


@pytest.mark.parametrize(("stale", "refresh_days"), [(10, 30), (26, 7)])
def test_recent_titles_or_a_weekly_row_are_left(client: TestClient, stale, refresh_days):
    seed_row(client, played=5, stale=stale, refresh_days=refresh_days)

    assert check(client) == []


def test_a_row_that_is_off_is_not_suggested(client: TestClient):
    seed_row(client, played=0, enabled=False)

    assert check(client) == []


def test_a_suggestion_that_stops_holding_is_dropped_at_the_next_check(client: TestClient):
    seed_row(client, played=0)
    assert kinds(client) == ["turn_off"]
    with client.app.state.sessions() as session:
        for pick in session.scalars(select(PickRow)):
            pick.watched_at = datetime.now(UTC)
        session.commit()

    assert check(client) == []


def test_declined_stays_away_for_ninety_days(client: TestClient):
    seed_row(client, played=0)
    (first,) = check(client)

    assert client.post(f"/api/suggestions/{first['id']}/decline").status_code == 204
    assert check(client) == []

    with client.app.state.sessions() as session:
        session.get(Suggestion, first["id"]).decided_at = datetime.now(UTC) - timedelta(days=91)
        session.commit()
    assert kinds(client) == ["turn_off"]


def test_a_deleted_row_takes_its_suggestions_with_it(client: TestClient):
    row_id = seed_row(client, played=0)
    check(client)

    assert client.delete(f"/api/collections/{row_id}").status_code == 204

    assert client.get("/api/suggestions").json()["suggestions"] == []


def test_accepting_turn_off_saves_an_ordinary_row_edit(client: TestClient):
    row_id = seed_row(client, played=0)
    (only,) = check(client)

    answer = client.post(f"/api/suggestions/{only['id']}/accept")

    assert answer.status_code == 200, answer.text
    with client.app.state.sessions() as session:
        row = session.get(Collection, row_id)
        assert (row.enabled, row.name) == (False, "Documentaries")
        assert session.get(Suggestion, only["id"]).status == "accepted"
        scopes = set(session.scalars(select(Event.scope)))
    assert "suggestion.accepted" in scopes
    assert client.post(f"/api/suggestions/{only['id']}/accept").status_code == 409


def test_accepting_a_weekly_refresh_sets_seven_days(client: TestClient):
    row_id = seed_row(client, played=5, stale=26, refresh_days=30)
    (only,) = check(client)

    assert client.post(f"/api/suggestions/{only['id']}/accept").status_code == 200

    with client.app.state.sessions() as session:
        assert session.get(Collection, row_id).refresh_days == 7


def test_choosing_people_changes_nothing_and_stays_open(client: TestClient):
    row_id = seed_row(client, played=1)
    (only,) = check(client)

    answer = client.post(f"/api/suggestions/{only['id']}/accept").json()

    assert (answer["kind"], answer["collection_id"], answer["new_row"]) == ("fewer_people", row_id, None)
    with client.app.state.sessions() as session:
        row = session.get(Collection, row_id)
        assert (row.audience, row.enabled) == ("everyone", True)
        assert session.get(Suggestion, only["id"]).status == "open"


def test_a_row_switched_back_on_after_a_break_is_counted_from_its_return(client: TestClient):
    seed_row(client, played=0, age=60)
    with client.app.state.sessions() as session:
        month_ago, week_ago = datetime.now(UTC) - timedelta(days=30), datetime.now(UTC) - timedelta(days=10)
        for pick in session.scalars(select(PickRow)):
            if month_ago < pick.created_at < week_ago:
                session.delete(pick)
        session.commit()

    assert check(client) == []


def test_a_row_not_delivered_for_over_a_week_says_nothing(client: TestClient):
    seed_row(client, played=0, age=60)
    with client.app.state.sessions() as session:
        for pick in session.scalars(select(PickRow)):
            pick.created_at -= timedelta(days=9)
        session.commit()

    assert check(client) == []


def test_accepting_what_no_longer_holds_is_refused(client: TestClient):
    row_id = seed_row(client, played=0)
    (only,) = check(client)
    client.patch(f"/api/collections/{row_id}", json={"name": "Documentaries", "enabled": False})

    assert client.post(f"/api/suggestions/{only['id']}/accept").status_code == 409

    with client.app.state.sessions() as session:
        assert session.get(Suggestion, only["id"]) is None


NEW = {"name": "Award season", "prompt": "Pick the trending films we have."}


def test_the_ai_is_sent_templates_and_titles_and_no_person_or_count(client: TestClient, ai):
    seed_row(client, name="Quillon's documentaries", played=1)
    seed_row(client, slug="yours", name="For {user}", name_template="For {user}", played=1)
    curator = ai(NEW)

    check(client)

    (prompt,) = curator.prompts
    assert "{user}'s documentaries" in prompt and "For {user}" in prompt and "Film 1 (2020)" in prompt
    assert "played" not in prompt and "fewer_people" not in prompt
    for person in [*NAMES, "sarah", "mike"]:
        assert person.casefold() not in prompt.casefold()


@pytest.mark.parametrize(
    ("username", "row", "sent"),
    [
        ("martha.jones", "Martha's horror night", "{user}'s horror night"),
        ("Jo", "Jo's guide to Rome", "{user}'s guide to Rome"),
    ],
)
def test_a_first_name_in_a_row_name_is_masked(client: TestClient, ai, username, row, sent):
    with client.app.state.sessions() as session:
        session.add(User(plex_account_id=9001, username=username, slug="someone"))
        session.commit()
    seed_row(client, name=row, played=1)
    curator = ai(NEW)

    check(client)

    assert sent in curator.prompts[0]


def test_the_rules_words_stay_plain_with_an_ai(client: TestClient, ai):
    seed_row(client, played=1)
    ai(NEW)

    reasons = {s["kind"]: s["reason"] for s in check(client)}

    assert reasons["fewer_people"] == "10 people have this row and 1 played something from it in the last 30 days."


def test_the_ai_may_propose_one_new_agent_row(client: TestClient, ai):
    curator = ai(NEW)

    (only,) = check(client)
    answer = client.post(f"/api/suggestions/{only['id']}/accept").json()

    assert len(curator.prompts) == 1
    assert (only["kind"], only["title"], only["reason"]) == (
        "new_agent_row",
        "Add a row: Award season",
        "You own 6 of the titles trending on TMDB this week.",
    )
    assert answer["new_row"] == {"name": "Award season", "agent_prompt": "Pick the trending films we have."}
    assert [s["id"] for s in client.get("/api/suggestions").json()["suggestions"]] == [only["id"]]


def test_a_proposed_row_is_named_in_the_language_rows_are_named_in(client: TestClient, ai):
    curator = ai(NEW)
    assert client.put("/api/settings", json={"values": {"row.language": "da"}}).status_code == 200

    check(client)

    assert "Write the name in Danish." in curator.prompts[0]


def test_creating_the_proposed_row_drops_the_suggestion(client: TestClient, ai):
    ai(NEW)
    check(client)

    assert client.post("/api/collections", json={"name": "Award season"}).status_code == 201

    assert client.get("/api/suggestions").json()["suggestions"] == []


@pytest.mark.parametrize(
    "reply",
    [
        NEW | {"name": "x" * 41},
        NEW | {"name": "{user} night"},
        NEW | {"name": "Awards \u2014 2026"},
        NEW | {"name": "Awards - now"},
        NEW | {"name": "Documentaries"},
        NEW | {"prompt": "short"},
        "not json",
        None,
    ],
)
def test_a_proposal_that_cannot_be_used_is_dropped(client: TestClient, ai, reply):
    seed_row(client, played=5)
    ai(reply)

    assert check(client) == []


def test_a_declined_new_row_is_not_asked_for_again(client: TestClient, ai):
    curator = ai(NEW)
    (only,) = check(client)
    client.post(f"/api/suggestions/{only['id']}/decline")

    assert check(client) == []
    assert len(curator.prompts) == 1


def test_without_a_provider_no_row_is_proposed(client: TestClient):
    assert check(client) == []


def test_switched_off_means_nothing_is_checked_or_shown(client: TestClient):
    seed_row(client, played=0)
    check(client)
    assert client.put("/api/settings", json={"values": {"rows.suggest_enabled": False}}).status_code == 200

    assert client.get("/api/suggestions").json()["suggestions"] == []
    assert client.post("/api/suggestions/check").status_code == 409
    assert jobs._suggest(client.app.state, {})["skipped"] is True


def test_the_job_checks_and_reports_what_it_found(client: TestClient):
    seed_row(client, played=0)

    assert jobs._suggest(client.app.state, {})["detail"] == "1 suggestion open, 1 new, 0 dropped"


def test_the_weekly_job_is_scheduled(client: TestClient):
    with client.app.state.sessions() as session:
        assert SettingsStore(session).get("rows.suggest_enabled") is True

    trigger = str(build_scheduler(client.app).get_job("rows-suggest").trigger)
    assert "day_of_week='mon'" in trigger or "day_of_week='1'" in trigger, trigger


def test_a_name_they_see_is_masked_in_a_row_name(client: TestClient, ai):
    with client.app.state.sessions() as session:
        session.add(User(plex_account_id=9001, username="someone99", slug="someone", shown_name="Kate"))
        session.commit()
    seed_row(client, name="Kate's horror night", played=1)
    curator = ai(NEW)

    check(client)

    assert "{user}'s horror night" in curator.prompts[0]
