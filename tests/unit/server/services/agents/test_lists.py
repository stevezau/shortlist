"""Making, saving and scheduling an agent row's list on the server."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shortlist.engine.curator.base import CuratorError
from shortlist.engine.models import MediaType
from shortlist.server.api import agent_rows
from shortlist.server.db.models import AgentRun, Collection, Event, Theme, ThemeHistory, User
from shortlist.server.services.agents import lists, records, rotation
from tests.conftest import make_profile, make_watched
from tests.unit.engine.agent.support import SIX, ScriptedCurator, build, library_table, search

NOW = datetime.now(UTC)


@pytest.fixture
def sessions(threaded_sessions):
    return threaded_sessions


class History:
    """The history source. Records who was read."""

    def __init__(self) -> None:
        self.asked: list[int] = []

    def __call__(self, session, user_id: int):
        self.asked.append(user_id)
        return make_profile("Zelda Quint", nickname="Zed", history=[make_watched("Heat", tmdb_id=900)])


class Secrets:
    def encrypt(self, value):
        return value

    def decrypt(self, value):
        return value


def deps(sessions, tmp_path, curator, history=None) -> lists.AgentDeps:
    return lists.AgentDeps(
        sessions=sessions,
        secrets=Secrets(),
        tools=lambda: lists.AgentTools(curator=curator),
        library=library_table(tmp_path),
        profile_for=history or History(),
    )


def seed(sessions, **row) -> tuple[int, int]:
    with sessions() as s:
        user = User(plex_account_id=1, username="Zelda Quint", slug="zelda", enabled=True, user_type="shared")
        fields = {
            "slug": "agent",
            "name": "✨ {theme}",
            "theme_mode": "agent",
            "agent_prompt": "What people are talking about.",
            "build": "shared",
            "media": "movie",
            "enabled": True,
        }
        collection = Collection(**(fields | row))
        s.add_all([user, collection])
        s.commit()
        return collection.id, user.id


def good(name: str = "Right now") -> ScriptedCurator:
    return ScriptedCurator(search(), build(SIX, name=name))


def make(deps_, sessions, row_id, user_id=None, cause="owner"):
    with sessions() as s:
        run_id = records.claim(s, collection_id=row_id, user_id=user_id, cause=cause)
    return run_id, lists.make_list(deps_, run_id)


def row(sessions, row_id) -> tuple[int | None, int]:
    with sessions() as s:
        collection = s.get(Collection, row_id)
        return collection.theme_id, collection.ai_tokens


def stored(sessions, run_id) -> dict:
    with sessions() as s:
        return records.view(s, s.get(AgentRun, run_id))


def test_a_list_for_everyone_is_saved_as_the_rows_theme_without_reading_anyones_history(sessions, tmp_path):
    row_id, _user = seed(sessions)
    history = History()

    run_id, result = make(deps(sessions, tmp_path, good(), history), sessions, row_id)

    assert result.status == "ok", result.error
    assert history.asked == []
    theme_id, tokens = row(sessions, row_id)
    with sessions() as s:
        theme = s.get(Theme, theme_id)
        assert (theme.name, theme.origin, len(theme.picks)) == ("Right now", "ai", 6)
    assert tokens == 200
    assert stored(sessions, run_id)["name"] == "Right now"


def test_the_next_list_rewrites_the_same_theme_and_is_told_what_came_before(sessions, tmp_path):
    row_id, _user = seed(sessions, agent_changes=[{"text": "Shorter films", "added_at": "x"}])
    make(deps(sessions, tmp_path, good()), sessions, row_id)
    first, _ = row(sessions, row_id)
    curator = good("Next week")

    make(deps(sessions, tmp_path, curator), sessions, row_id)

    assert row(sessions, row_id) == (first, 400)
    message = curator.seen[0][1][0].text
    assert "Shorter films" in message and "Last time's row was Right now" in message
    with sessions() as s:
        assert s.query(Theme).count() == 1


def test_a_persons_list_goes_to_their_history_and_sends_no_name(sessions, tmp_path):
    row_id, user_id = seed(sessions, agent_scope="person", build="per_person")
    curator = ScriptedCurator(*[search()], build(SIX))
    history = History()

    _run, result = make(deps(sessions, tmp_path, curator, history), sessions, row_id, user_id)

    assert result.status == "ok", result.error
    assert history.asked == [user_id]
    sent = repr(curator.seen)
    assert not any(name in sent for name in ("Zelda", "Quint", "Zed", "zelda"))
    with sessions() as s:
        entry = s.scalars(select(ThemeHistory)).one()
        assert (entry.user_id, entry.state) == (user_id, "current")
        assert s.get(Collection, row_id).theme_id is None


@pytest.mark.parametrize(
    "script",
    [(search(), build(["m1"]), build(["m1"])), (CuratorError("Timeout"),)],
    ids=["under-six-twice", "provider-down"],
)
def test_a_failed_run_keeps_the_last_list_and_charges_its_tokens(sessions, tmp_path, script):
    row_id, _user = seed(sessions)
    make(deps(sessions, tmp_path, good()), sessions, row_id)
    before, spent = row(sessions, row_id)
    curator = ScriptedCurator(*script)

    run_id, result = make(deps(sessions, tmp_path, curator), sessions, row_id)

    assert result.status == "failed"
    assert row(sessions, row_id) == (before, spent + result.tokens)
    assert stored(sessions, run_id)["error"] == result.error
    with sessions() as s:
        assert len(s.get(Theme, before).picks) == 6


def test_a_paused_row_makes_no_call_and_says_why(sessions, tmp_path):
    row_id, _user = seed(sessions, ai_paused=True)
    curator = good()

    run_id, _result = make(deps(sessions, tmp_path, curator), sessions, row_id)

    assert curator.seen == []
    assert stored(sessions, run_id)["error"] == lists.PAUSED


def test_a_try_writes_only_its_own_run(sessions, tmp_path):
    row_id, _user = seed(sessions)
    brief = lists.Brief("A prompt long enough", "everyone", (), 10, 150_000, "movie", (), 10)
    with sessions() as s:
        run_id = records.claim(s, collection_id=None, user_id=None, cause="try")

    lists.try_it(deps(sessions, tmp_path, good()), run_id, brief, None)

    run = stored(sessions, run_id)
    assert (run["status"], run["cause"], len(run["picks"]), run["tokens"]) == ("ok", "try", 6, 200)
    assert row(sessions, row_id) == (None, 0)
    with sessions() as s:
        assert s.query(Theme).count() == 0


def test_a_run_shows_what_it_has_looked_up_while_it_is_still_working(sessions, tmp_path):
    seed(sessions)
    brief = lists.Brief("A prompt long enough", "everyone", (), 10, 150_000, "movie", (), 10)
    with sessions() as s:
        run_id = records.claim(s, collection_id=None, user_id=None, cause="try")
    seen = []

    class Watched(ScriptedCurator):
        def converse(self, *args, **kwargs):
            seen.append(stored(sessions, run_id))
            return super().converse(*args, **kwargs)

    lists.try_it(deps(sessions, tmp_path, Watched(search(), build(SIX))), run_id, brief, None)

    assert [(run["status"], len(run["steps"])) for run in seen] == [("running", 0), ("running", 1)]
    assert seen[1]["tokens"] == 100


def test_a_pick_carries_its_plex_key_for_the_poster(sessions, tmp_path):
    seed(sessions)
    brief = lists.Brief("A prompt long enough", "everyone", (), 10, 150_000, "movie", (), 10)
    with sessions() as s:
        run_id = records.claim(s, collection_id=None, user_id=None, cause="try")
    table = library_table(tmp_path)

    lists.try_it(deps(sessions, tmp_path, good()), run_id, brief, None)

    for pick in stored(sessions, run_id)["picks"]:
        [title] = table.by_tmdb(MediaType.MOVIE, [pick["tmdb_id"]])
        assert pick["rating_key"] == title.rating_key


def test_an_unindexed_library_is_said_before_any_call(sessions, tmp_path):
    row_id, _user = seed(sessions)
    curator = good()
    bare = lists.AgentDeps(sessions, Secrets(), lambda: lists.AgentTools(curator=curator), None, History())

    run_id, _result = make(bare, sessions, row_id)

    assert stored(sessions, run_id)["error"] == lists.NOT_INDEXED
    assert curator.seen == []


def test_a_second_list_for_a_row_is_refused_while_one_is_running(sessions, tmp_path):
    row_id, _user = seed(sessions)
    with sessions() as s:
        run_id = records.claim(s, collection_id=row_id, user_id=None, cause="owner")
        with pytest.raises(records.Busy):
            records.claim(s, collection_id=row_id, user_id=None, cause="owner")
    records.release(run_id)


def test_two_overlapping_passes_make_one_list(sessions, tmp_path):
    seed(sessions)
    curator = good()
    shared = deps(sessions, tmp_path, curator)
    outcomes: list = []
    passes = [
        threading.Thread(target=lambda: outcomes.extend(rotation.rotate_agent_rows(shared, now=NOW))) for _ in range(2)
    ]

    for thread in passes:
        thread.start()
    for thread in passes:
        thread.join(timeout=30)

    assert sorted(o.action for o in outcomes) == ["authored_current", "kept"]
    assert len(curator.seen) == 2


def test_a_list_is_due_again_after_the_rows_days(sessions, tmp_path):
    row_id, _user = seed(sessions, theme_days=3)
    make(deps(sessions, tmp_path, good()), sessions, row_id, cause="schedule")
    later = deps(sessions, tmp_path, good("Later"))

    assert [o.action for o in rotation.rotate_agent_rows(later, now=NOW + timedelta(days=2))] == ["kept"]
    assert [o.action for o in rotation.rotate_agent_rows(later, now=NOW + timedelta(days=3))] == ["authored_current"]


def test_a_dry_run_asks_nothing(sessions, tmp_path):
    seed(sessions)
    curator = good()

    outcomes = rotation.rotate_agent_rows(deps(sessions, tmp_path, curator), now=NOW, dry_run=True)

    assert [o.action for o in outcomes] == ["authored_current"]
    assert curator.seen == []
    with sessions() as s:
        assert s.query(AgentRun).count() == 0


def test_the_newest_ten_runs_of_each_row_and_person_are_kept_and_the_last_good_one(sessions, tmp_path):
    row_id, user_id = seed(sessions)
    with sessions() as s:
        s.add(AgentRun(collection_id=row_id, user_id=user_id, status="ok", cause="schedule"))
        s.add_all(AgentRun(collection_id=row_id, user_id=user_id, status="failed", cause="owner") for _ in range(12))
        s.add_all(AgentRun(collection_id=row_id, status="ok", cause="owner") for _ in range(10))
        s.add_all(AgentRun(collection_id=None, user_id=u, status="ok", cause="try") for u in (user_id, None) * 6)
        s.commit()

        assert records.prune_agent_runs(s) == 4
        kept = s.query(AgentRun).filter(AgentRun.user_id == user_id, AgentRun.collection_id == row_id).all()
        assert [r.status for r in kept].count("ok") == 1 and len(kept) == 11


def test_a_row_that_keeps_failing_waits_out_its_days_and_an_owner_can_still_ask(sessions, tmp_path):
    row_id, _user = seed(sessions, theme_days=3)
    failing = deps(sessions, tmp_path, ScriptedCurator(*[t for _ in range(5) for t in bad_turns()]))

    def nightly(day: int) -> list[str]:
        return [o.action for o in rotation.rotate_agent_rows(failing, now=NOW + timedelta(days=day))]

    # Runs are stamped with the real clock, so "days later" is counted from today.
    assert [nightly(0), nightly(0), nightly(0)] == [["failed"]] * 3
    assert nightly(0) == nightly(2) == ["kept"]
    with sessions() as s:
        details = [a.message["detail"] for a in s.query(Event).filter(Event.scope == "agent.list").order_by(Event.id)]
    assert "next automatic try is in 3 days" in details[-1] and "in a row" not in details[0]
    assert nightly(3) == ["failed"]
    assert make(deps(sessions, tmp_path, good()), sessions, row_id)[1].status == "ok"


def bad_turns():
    return (search(), build(["m1"]), build(["m1"]))


def agent_people(sessions, count: int) -> tuple[int, list[int]]:
    row_id, first = seed(sessions, agent_scope="person", build="per_person")
    with sessions() as s:
        more = [
            User(plex_account_id=i, username=f"p{i}", slug=f"p{i}", enabled=True, user_type="shared")
            for i in range(2, count + 1)
        ]
        s.add_all(more)
        s.commit()
        return row_id, [first, *(u.id for u in more)]


def claim_all(sessions, row_id, people):
    with sessions() as s:
        return agent_rows._claim_each(s, row_id, people)


def test_people_already_being_made_are_skipped_and_nobody_left_is_refused(sessions, tmp_path):
    row_id, people = agent_people(sessions, 3)
    first = claim_all(sessions, row_id, people[2:])

    rest = claim_all(sessions, row_id, people)

    assert [user for _run, _row, user in rest] == people[:2]
    with pytest.raises(HTTPException) as refused:
        claim_all(sessions, row_id, people)
    assert refused.value.status_code == 409
    for run_id, _row, _user in first + rest:
        records.release(run_id)


def test_a_claim_that_fails_releases_the_ones_before_it(sessions, tmp_path, monkeypatch):
    row_id, people = agent_people(sessions, 2)
    real = records.claim

    def claim(session, *, user_id, **kwargs):
        if user_id == people[1]:
            raise OSError("disk full")
        return real(session, user_id=user_id, **kwargs)

    monkeypatch.setattr(records, "claim", claim)
    with pytest.raises(OSError):
        claim_all(sessions, row_id, people)

    monkeypatch.setattr(records, "claim", real)
    for run_id, _row, _user in claim_all(sessions, row_id, people):
        records.release(run_id)


def test_one_list_that_raises_is_recorded_and_the_rest_are_made(sessions, tmp_path, monkeypatch):
    row_id, people = agent_people(sessions, 3)
    claimed = claim_all(sessions, row_id, people)
    real = lists.make_list

    def make_list(deps_, run_id):
        if run_id == claimed[0][0]:
            raise OSError("boom")
        return real(deps_, run_id)

    monkeypatch.setattr(lists, "make_list", make_list)
    agent_rows._make_locked(
        deps(sessions, tmp_path, ScriptedCurator(search(), build(SIX), search(), build(SIX))), claimed
    )

    assert [stored(sessions, run_id)["status"] for run_id, _r, _u in claimed] == ["failed", "ok", "ok"]
    assert stored(sessions, claimed[0][0])["error"] == agent_rows.STOPPED
    assert not records._ACTIVE


def test_a_provider_that_is_down_is_not_asked_for_everyone(sessions, tmp_path):
    row_id, people = agent_people(sessions, 8)
    curator = ScriptedCurator(*[CuratorError("Timeout") for _ in range(8)])

    claimed = claim_all(sessions, row_id, people)
    agent_rows._make_locked(deps(sessions, tmp_path, curator), claimed)

    assert len(curator.seen) == 5
    assert stored(sessions, claimed[-1][0])["error"] == agent_rows.NOT_ANSWERING
    assert not records._ACTIVE
