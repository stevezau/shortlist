"""Which rows a finished playback refreshes, and when the run for them starts."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from shortlist.server.db.models import AgentRun, Collection, CollectionUserOverride, Job, RowRefresh, Run, User
from shortlist.server.services.runs.pick_outcomes import session_finished
from shortlist.server.services.watching import refresh

FILM = {"section_key": "1", "tmdb_id": 9001, "title": "Heat", "year": 1995, "genres": "Crime\nThriller"}
ON_FILM = [{"event": "finished_film", "genres": [], "libraries": []}]


class _Library:
    def get(self, keys):
        return [SimpleNamespace(**FILM)]


@pytest.fixture
def state(threaded_sessions):
    service = SimpleNamespace(library_table=_Library(), start_run=AsyncMock(return_value=7))
    with threaded_sessions() as session:
        for account, name in ((201, "sarah"), (202, "mike")):
            session.add(User(plex_account_id=account, username=name, slug=name, user_type="shared", enabled=True))
        session.commit()
    return SimpleNamespace(sessions=threaded_sessions, run_service=service, secrets=None, scheduler=None)


def add_row(state, slug: str, triggers=ON_FILM, **fields) -> int:
    with state.sessions() as session:
        row = Collection(slug=slug, name=slug, enabled=True, triggers=triggers, **fields)
        session.add(row)
        session.commit()
        return row.id


def finish(state, account: int = 201, *, ago: timedelta = timedelta(minutes=2), media: str = "movie") -> str:
    return refresh.decide(
        state,
        {
            "account_id": account,
            "rating_key": 101,
            "show_rating_key": None,
            "media_type": media,
            "at": (datetime.now(UTC) - ago).isoformat(),
        },
    )


def entries(state) -> list[tuple]:
    with state.sessions() as session:
        return [
            (e.collection_id, e.user_id, e.status, e.cause.get("reason", ""))
            for e in session.query(RowRefresh).order_by(RowRefresh.id)
        ]


def tick(state) -> None:
    asyncio.run(refresh.tick(state))


@pytest.mark.parametrize(
    ("trigger", "owed"),
    [
        ({"event": "finished_film", "genres": ["crime"], "libraries": ["1"]}, 1),
        ({"event": "finished_film", "genres": ["Comedy"], "libraries": []}, 0),
        ({"event": "finished_film", "genres": [], "libraries": ["2"]}, 0),
        ({"event": "finished_episode", "genres": [], "libraries": []}, 0),
    ],
    ids=["genre-and-library", "other-genre", "other-library", "other-event"],
)
def test_a_trigger_matches_on_event_genre_and_library(state, trigger, owed):
    add_row(state, "r", [trigger])

    finish(state)

    assert len(entries(state)) == owed


@pytest.mark.parametrize(("section", "owed"), [("1", 1), ("3", 0)])
def test_playing_a_trailer_clip_to_its_end_refreshes_nothing(state, section, owed):
    """No stand-in is in the searchable library copy, so its facts come from Plex, under the real title's TMDB id."""
    facts = {"tmdb_id": 5, "title": "Far Away", "year": 2024, "section_key": section, "genres": []}
    plex = SimpleNamespace(title_facts=lambda _key: facts, trailer_library_keys=frozenset({"3"}))
    state.run_service.library_table = None
    state.run_service.build_context = lambda **_kwargs: SimpleNamespace(plex=plex)
    add_row(state, "r")

    finish(state)

    assert len(entries(state)) == owed


def test_a_muted_person_and_a_row_without_triggers_owe_nothing(state):
    muted = add_row(state, "muted")
    add_row(state, "plain", [])
    with state.sessions() as session:
        sarah = session.query(User).filter_by(slug="sarah").one()
        session.add(CollectionUserOverride(collection_id=muted, user_id=sarah.id, muted=True))
        session.commit()

    finish(state)

    assert entries(state) == []


def test_two_people_finishing_share_one_run(state):
    row = add_row(state, "r")
    finish(state, 201)
    finish(state, 202)

    tick(state)

    state.run_service.start_run.assert_awaited_once()
    call = state.run_service.start_run.await_args.kwargs
    assert (call["trigger"], call["collection_ids"], len(call["user_ids"])) == ("watch", [row], 2)
    assert [e[2] for e in entries(state)] == ["running", "running"]


def test_a_finish_waits_until_it_has_settled(state):
    add_row(state, "r")
    finish(state, ago=timedelta(seconds=5))

    tick(state)

    state.run_service.start_run.assert_not_awaited()
    assert entries(state)[0][2] == "waiting"


def test_nothing_starts_while_a_run_is_going(state):
    add_row(state, "r")
    finish(state)
    with state.sessions() as session:
        session.add(Run(trigger="schedule", status="running"))
        session.commit()

    tick(state)

    state.run_service.start_run.assert_not_awaited()
    assert entries(state)[0][2] == "waiting"


def test_a_finish_inside_the_gap_is_kept_and_used_when_it_ends(state):
    row = add_row(state, "r", trigger_gap_minutes=30)
    with state.sessions() as session:
        session.add(RowRefresh(collection_id=row, user_id=1, status="done", cause={"ran": True}))
        session.commit()
    finish(state)

    tick(state)
    state.run_service.start_run.assert_not_awaited()

    with state.sessions() as session:
        session.query(RowRefresh).filter_by(status="done").one().at = datetime.now(UTC) - timedelta(minutes=31)
        session.commit()
    tick(state)
    state.run_service.start_run.assert_awaited_once()


def test_a_shared_row_runs_for_everyone_and_waits_an_hour(state):
    row = add_row(state, "popular", build="shared")
    finish(state)

    tick(state)

    assert state.run_service.start_run.await_args.kwargs["user_ids"] is None
    assert entries(state)[0][:2] == (row, None)
    with state.sessions() as session:
        assert refresh.gap_of(session.get(Collection, row)) == timedelta(minutes=60)


def test_the_plan_counts_the_finished_title_as_watched(state):
    add_row(state, "r")
    finish(state)

    with state.sessions() as session:
        plan = refresh.plan(session, [e.id for e in session.query(RowRefresh)])

    assert plan.targets == {("sarah", "r")}
    assert [(i.tmdb_id, i.title) for i in plan.just_watched["sarah"]] == [(9001, "Heat")]


def test_safe_mode_queues_and_starts_nothing(state, monkeypatch):
    add_row(state, "r")
    monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")

    queued = refresh.note_finish(
        state.sessions,
        account_id=201,
        rating_key=101,
        show_rating_key=None,
        media_type="movie",
        at=datetime.now(UTC),
    )
    tick(state)

    assert queued is False
    with state.sessions() as session:
        assert session.query(Job).count() == 0


def test_a_server_with_no_triggers_queues_nothing(state):
    add_row(state, "r", [])

    refresh.note_finish(
        state.sessions,
        account_id=201,
        rating_key=101,
        show_rating_key=None,
        media_type="movie",
        at=datetime.now(UTC),
    )

    with state.sessions() as session:
        assert session.query(Job).count() == 0


@pytest.mark.parametrize(("offset", "finished"), [(89_000, False), (90_000, True)])
def test_finished_is_the_pick_credit_threshold(offset, finished):
    assert session_finished(offset, 100_000) is finished


def agent_deps(state) -> SimpleNamespace:
    unused = dict.fromkeys(("secrets", "library", "profile_for"))
    return SimpleNamespace(sessions=state.sessions, tools=lambda: None, **unused)


@pytest.mark.parametrize(("scope", "told"), [("everyone", None), ("person", ("Heat", 1995))])
def test_an_agent_row_gets_a_new_list_first_and_a_row_for_everyone_is_not_told_what(state, monkeypatch, scope, told):
    add_row(
        state, "news", theme_mode="agent", agent_scope=scope, build="shared" if scope == "everyone" else "per_person"
    )
    made = []

    def make_list(deps, run_id, finished=None):
        made.append(finished)
        return SimpleNamespace(status="ok", provider_failed=False, tokens=10, error="")

    monkeypatch.setattr("shortlist.server.services.agents.lists.make_list", make_list)
    monkeypatch.setattr("shortlist.server.services.agents.lists.deps_from", agent_deps)
    finish(state)

    tick(state)

    assert made == [told]
    with state.sessions() as session:
        assert session.query(AgentRun.cause).all() == [("event",)]
    state.run_service.start_run.assert_awaited_once()


def test_three_failures_stop_a_watch_from_spending_again(state, monkeypatch):
    row = add_row(state, "news", theme_mode="agent", agent_scope="person")
    with state.sessions() as session:
        for _ in range(3):
            session.add(AgentRun(collection_id=row, user_id=1, status="failed", cause="event", tokens=5))
        session.commit()
    monkeypatch.setattr("shortlist.server.services.agents.lists.make_list", lambda *a, **k: pytest.fail("it spent"))
    monkeypatch.setattr("shortlist.server.services.agents.lists.deps_from", agent_deps)
    finish(state)

    tick(state)

    with state.sessions() as session:
        assert "failed several times" in session.query(RowRefresh).one().cause["note"]


@pytest.mark.parametrize("kind", ["privacy.sync", "run.promote"])
def test_a_refresh_waits_for_what_a_cut_short_run_left_behind(state, kind):
    add_row(state, "picked")
    finish(state)
    with state.sessions() as session:
        session.add(Job(kind=kind, status="queued", payload={}))
        session.commit()

    asyncio.run(refresh.tick(state))
    state.run_service.start_run.assert_not_awaited()
    assert entries(state)[0][2] == "waiting"

    with state.sessions() as session:
        session.query(Job).delete()
        session.commit()
    asyncio.run(refresh.tick(state))
    state.run_service.start_run.assert_awaited_once()


@pytest.mark.parametrize("left", ["muted", "audience"])
def test_someone_taken_off_an_agent_row_is_not_sent_to_the_ai(state, monkeypatch, left):
    row_id = add_row(state, "agent", theme_mode="agent", agent_scope="person", agent_prompt="Anything good.")
    finish(state)
    with state.sessions() as session:
        sarah = session.query(User).filter_by(slug="sarah").one()
        if left == "muted":
            session.add(CollectionUserOverride(collection_id=row_id, user_id=sarah.id, muted=True))
        else:
            session.get(Collection, row_id).audience = "subset"
        session.commit()
    made = []
    monkeypatch.setattr("shortlist.server.services.agents.lists.make_list", lambda *a, **k: made.append(a))

    asyncio.run(refresh.tick(state))

    assert made == []
    state.run_service.start_run.assert_not_awaited()
    assert entries(state)[0][2:] == ("skipped", "They no longer get this row.")


def _running(state) -> None:
    with state.sessions() as session:
        entry = session.query(RowRefresh).one()
        entry.status = "running"
        entry.cause = {**entry.cause, "run_id": 7}
        session.commit()


@pytest.mark.parametrize(("interrupted", "status"), [(True, "waiting"), (False, "skipped")])
def test_a_refresh_a_restart_cut_short_is_kept(state, interrupted, status):
    add_row(state, "picked")
    finish(state)
    _running(state)
    report = SimpleNamespace(users=[])

    refresh.settle(state.sessions, 7, report, interrupted=interrupted)

    assert entries(state)[0][2] == status
