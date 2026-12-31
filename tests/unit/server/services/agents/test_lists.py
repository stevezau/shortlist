"""Making, saving and scheduling an agent row's list on the server."""

from __future__ import annotations

import threading
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from shortlist.engine.breaker import Breaker
from shortlist.engine.curator.base import CuratorError
from shortlist.engine.models import MediaType, RequestConfig
from shortlist.server.api import agent_rows
from shortlist.server.db.models import (
    AgentRun,
    Collection,
    Event,
    RequestCandidate,
    Theme,
    ThemeHistory,
    User,
    WatchedTitle,
    WatchlistTitle,
)
from shortlist.server.services.agents import lists, records, rotation
from shortlist.server.services.requests import filing
from shortlist.server.settings_store import SettingsStore
from tests.conftest import make_profile, make_watched
from tests.unit.engine.agent.support import SIX, ScriptedCurator, build, calls, library_table, search
from tests.unit.server.services.agents.lists_support import NOW, History, Secrets, deps, good, seed


@pytest.fixture
def sessions(threaded_sessions):
    return threaded_sessions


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
    with sessions() as s:
        [made] = records.last_lists(s, row_id, None, 1)  # Not `NOW`: midnight may have passed since this file loaded.

    assert [o.action for o in rotation.rotate_agent_rows(later, now=made.made_at + timedelta(days=2))] == ["kept"]
    assert [o.action for o in rotation.rotate_agent_rows(later, now=made.made_at + timedelta(days=3))] == [
        "authored_current"
    ]


def test_a_paused_row_that_is_due_is_skipped_without_recording_a_failure(sessions, tmp_path):
    seed(sessions, ai_paused=True)
    curator = good()

    outcomes = rotation.rotate_agent_rows(deps(sessions, tmp_path, curator), now=NOW)

    assert [o.action for o in outcomes] == ["skipped_paused"]
    assert curator.seen == []
    with sessions() as s:
        assert s.query(AgentRun).count() == 0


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

    def nightly(day: int, start=NOW) -> list[str]:
        return [o.action for o in rotation.rotate_agent_rows(failing, now=start + timedelta(days=day))]

    assert [nightly(0), nightly(0), nightly(0)] == [["failed"]] * 3
    with sessions() as s:
        failed = records.failing_since(s, row_id, None)  # Not `NOW`: midnight may have passed since this file loaded.
    assert nightly(0, failed) == nightly(2, failed) == ["kept"]
    with sessions() as s:
        details = [a.message["detail"] for a in s.query(Event).filter(Event.scope == "agent.list").order_by(Event.id)]
    assert "next automatic try is in 3 days" in details[-1] and "in a row" not in details[0]
    assert nightly(3, failed) == ["failed"]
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


@pytest.mark.parametrize("made_by", ["the nightly pass", "a watch", "a claimed run"])
def test_a_row_switched_to_everyone_mid_pass_sends_no_persons_last_list(sessions, tmp_path, monkeypatch, made_by):
    row_id, user_id = seed(sessions, agent_scope="person", build="per_person")
    make(deps(sessions, tmp_path, good()), sessions, row_id, user_id)
    curator = good("Second")
    deps_ = deps(sessions, tmp_path, curator)
    a_month_on = NOW + timedelta(days=30)

    def switch() -> None:
        with sessions() as s:
            s.get(Collection, row_id).agent_scope = "everyone"
            s.commit()

    if made_by == "a claimed run":
        with sessions() as s:
            run_id = records.claim(s, collection_id=row_id, user_id=user_id, cause="owner")
        switch()
        assert lists.make_list(deps_, run_id).error == lists._CHANGED
    elif made_by == "a watch":
        switch()
        assert rotation.attempt_list(deps_, Breaker(), row_id, user_id, cause="event") == ("not_needed", "")
    else:
        targets = rotation.agent_targets(sessions)
        switch()
        monkeypatch.setattr(rotation, "agent_targets", lambda _sessions: targets)
        assert [outcome.action for outcome in rotation.rotate_agent_rows(deps_, now=a_month_on)] == ["kept"]

    assert curator.seen == []


def test_a_provider_that_is_down_is_not_asked_for_everyone(sessions, tmp_path):
    row_id, people = agent_people(sessions, 8)
    curator = ScriptedCurator(*[CuratorError("Timeout") for _ in range(8)])

    claimed = claim_all(sessions, row_id, people)
    agent_rows._make_locked(deps(sessions, tmp_path, curator), claimed)

    assert len(curator.seen) == 5
    assert stored(sessions, claimed[-1][0])["error"] == agent_rows.NOT_ANSWERING
    assert not records._ACTIVE


class _Tmdb:
    """Knows four films the library (ids 1-12) does not hold."""

    TITLES: ClassVar = {901: "Heat", 902: "Ran", 903: "Vertigo", 904: "Brazil"}

    def search_all(self, name, media):
        return [{"id": i, "title": t, "release_date": "1995-01-01"} for i, t in self.TITLES.items() if t == name]

    def details(self, tmdb_id, media_type):
        return {"title": self.TITLES[tmdb_id], "release_date": "1995-01-01", "vote_average": 7.0, "vote_count": 500}


def wants(*names: str) -> ScriptedCurator:
    missing = [{"title": n, "year": 1995, "kind": "film", "reason": "Fits."} for n in names]
    arguments = {"name": "Right now", "idea": "An idea.", "titles": [{"id": i} for i in SIX], "missing": missing}
    return ScriptedCurator(search(), calls(("build_row", arguments)))


def asking(sessions, tmp_path, monkeypatch, curator, *, owned=(), requests_on=True):
    """Deps whose saved lists can file titles, with auto-send switched on everywhere it can be."""
    monkeypatch.setattr(filing, "owned_titles", lambda _state, keys: set(owned) & set(keys))
    with sessions() as s:
        store = SettingsStore(s, Secrets())
        store.set("requests.enabled", requests_on)
        store.set("requests.auto_send", True)
        store.set("requests.watchlist_mode", "send_all")
        s.commit()
    cfg = RequestConfig(enabled=True, auto_send=True, auto_user_tag=True) if requests_on else None
    state = SimpleNamespace(
        sessions=sessions,
        secrets=Secrets(),
        run_service=SimpleNamespace(build_requests_context=lambda: (cfg, _Tmdb())),
    )
    made = deps(sessions, tmp_path, curator)
    tools = lists.AgentTools(curator=curator, tmdb=_Tmdb(), file_missing=partial(filing.file_waiting, state))
    return replace(made, tools=lambda: tools)


def requests_filed(sessions) -> list[RequestCandidate]:
    with sessions() as s:
        rows = list(s.scalars(select(RequestCandidate).order_by(RequestCandidate.tmdb_id)))
        s.expunge_all()
        return rows


def test_missing_titles_wait_for_the_owner_even_with_auto_send_on(sessions, tmp_path, monkeypatch):
    row_id, user_id = seed(
        sessions, agent_scope="person", build="per_person", agent_ask_missing=True, req_auto_send=True
    )

    _run, result = make(asking(sessions, tmp_path, monkeypatch, wants("Heat")), sessions, row_id, user_id)

    assert result.status == "ok", result.error
    (filed,) = requests_filed(sessions)
    assert (filed.tmdb_id, filed.status, filed.row_slug, filed.sent_at) == (901, "pending", "agent", None)
    assert (filed.wanters, filed.tags, filed.why[0]["row_slug"]) == (["Zelda Quint"], ["zelda"], "agent")


def test_a_title_people_were_only_shown_waits_for_the_owner_once_a_list_asks_for_it(sessions, tmp_path, monkeypatch):
    row_id, user_id = seed(sessions, agent_scope="person", build="per_person", agent_ask_missing=True)
    with sessions() as s:
        shown = {"title": "Heat", "status": "suggested", "wanters": ["sam"]}
        s.add(RequestCandidate(tmdb_id=901, media_type="movie", **shown))
        s.commit()

    make(asking(sessions, tmp_path, monkeypatch, wants("Heat")), sessions, row_id, user_id)

    (filed,) = requests_filed(sessions)
    assert (filed.status, filed.wanters, filed.row_slug) == ("pending", ["Zelda Quint"], "agent")


def test_a_list_for_everyone_files_with_no_person(sessions, tmp_path, monkeypatch):
    row_id, _user = seed(sessions, agent_ask_missing=True)

    make(asking(sessions, tmp_path, monkeypatch, wants("Heat")), sessions, row_id)

    (filed,) = requests_filed(sessions)
    assert (filed.wanters, filed.tags, filed.why[0]["user"]) == ([], [], "")


@pytest.mark.parametrize(
    ("known", "reasons"),
    [
        ({"user": "sam", "row_slug": "thrillers", "account_id": 7}, ["thrillers", "agent"]),
        ({"user": "", "row_slug": "agent"}, ["agent"]),
        ({"user": "", "row_slug": "agent", "account_id": 0}, ["agent"]),
    ],
)
def test_a_list_for_everyone_is_named_once_on_a_title_already_waiting(sessions, tmp_path, monkeypatch, known, reasons):
    row_id, _user = seed(sessions, agent_ask_missing=True)
    with sessions() as s:
        s.add(RequestCandidate(tmdb_id=901, media_type="movie", title="Heat", status="pending", why=[known]))
        s.commit()

    make(asking(sessions, tmp_path, monkeypatch, wants("Heat", "Brazil")), sessions, row_id)

    heat, brazil = requests_filed(sessions)
    assert [why["row_slug"] for why in heat.why] == reasons
    assert brazil.title == "Brazil"


def test_a_try_files_nothing(sessions, tmp_path, monkeypatch):
    row_id, _user = seed(sessions, agent_ask_missing=True)
    made = asking(sessions, tmp_path, monkeypatch, wants("Heat"))
    with sessions() as s:
        brief = lists.brief_of(s, Secrets(), s.get(Collection, row_id))
        run_id = records.claim(s, collection_id=None, user_id=None, cause="try")

    lists.try_it(made, run_id, brief, None)

    assert [m["tmdb_id"] for m in stored(sessions, run_id)["missing"]] == [901]
    assert requests_filed(sessions) == []


def test_owned_declined_and_once_held_titles_are_not_filed(sessions, tmp_path, monkeypatch):
    row_id, user_id = seed(sessions, agent_ask_missing=True)
    with sessions() as s:
        s.add(RequestCandidate(tmdb_id=902, media_type="movie", title="Ran", status="rejected"))
        s.add(
            WatchedTitle(
                user_id=user_id,
                tmdb_id=903,
                media_type="movie",
                title="Vertigo",
                viewed_at=NOW,
                section_key="1",
                rating_key=1,
            )
        )
        s.commit()
    made = asking(sessions, tmp_path, monkeypatch, wants("Heat", "Ran", "Vertigo", "Brazil"), owned={("movie", 901)})

    make(made, sessions, row_id)

    assert [(r.tmdb_id, r.status) for r in requests_filed(sessions)] == [(902, "rejected"), (904, "pending")]


def test_with_requests_off_the_list_is_saved_and_nothing_filed(sessions, tmp_path, monkeypatch):
    row_id, _user = seed(sessions, agent_ask_missing=True)
    made = asking(sessions, tmp_path, monkeypatch, wants("Heat"), requests_on=False)

    _run, result = make(made, sessions, row_id)

    assert result.status == "ok" and requests_filed(sessions) == []


def test_filing_that_fails_keeps_the_saved_list(sessions, tmp_path, monkeypatch):
    row_id, _user = seed(sessions, agent_ask_missing=True)
    made = asking(sessions, tmp_path, monkeypatch, wants("Heat"))

    def broken(**_kwargs):
        raise RuntimeError("down")

    tools = replace(made.tools(), file_missing=broken)
    _run, result = make(replace(made, tools=lambda: tools), sessions, row_id)

    assert result.status == "ok" and row(sessions, row_id)[0] is not None


@pytest.mark.parametrize(("use_ratings", "compared"), [(True, [1]), (False, [1, 2])])
def test_a_persons_searches_start_from_what_they_watched_and_did_not_rate_low(
    sessions, tmp_path, use_ratings, compared
):
    with sessions() as s:
        SettingsStore(s, Secrets()).set("recommendations.use_plex_ratings", use_ratings)
        s.commit()
    row_id, user_id = seed(sessions, agent_scope="person", build="per_person")
    watched = [make_watched("Film 1", tmdb_id=1), make_watched("Film 2", tmdb_id=2, user_rating=1.0)]
    similar = MagicMock()
    similar.nearest.return_value = []
    curator = ScriptedCurator(search(), build([f"m{i}" for i in range(3, 9)]))
    made = deps(sessions, tmp_path, curator, history=lambda *_: make_profile(history=watched))

    make(replace(made, similar_titles=similar), sessions, row_id, user_id)

    [asked] = similar.nearest.call_args_list
    assert [row.tmdb_id for row in asked.args[0]] == compared


def test_a_persons_list_reads_their_history_to_the_rows_length_and_their_watchlist(sessions, tmp_path):
    row_id, user_id = seed(
        sessions, agent_scope="person", build="per_person", agent_history=10, agent_tools=["watchlist"]
    )
    with sessions() as s:
        other = User(plex_account_id=2, username="Ivo Marsh", slug="ivo", enabled=True)
        s.add(other)
        s.flush()
        for owner, tmdb_id, days in ((user_id, 7, 2), (user_id, 8, 1), (other.id, 9, 1)):
            s.add(WatchlistTitle(user_id=owner, tmdb_id=tmdb_id, media="movie", first_seen_at=NOW - timedelta(days)))
        s.add(WatchlistTitle(user_id=user_id, tmdb_id=10, media="movie", first_seen_at=NOW, gone_at=NOW))
        s.commit()
    curator = ScriptedCurator(calls(("person_taste", {}), ("their_watchlist", {})), search(), build(SIX))
    films = [make_watched(f"Seen {i}", tmdb_id=800 + i, days_ago=i) for i in range(1, 31)]

    def history(_session, _user_id):
        return make_profile(history=films)

    _run, result = make(deps(sessions, tmp_path, curator, history), sessions, row_id, user_id)

    assert result.status == "ok", result.error
    taste, watchlist = (answer.text for answer in curator.seen[1][1][-1])
    assert taste.count("\n- ") == 10
    assert [line.split(" | ")[0] for line in watchlist.splitlines()[1:]] == ["m8", "m7"]


@pytest.mark.parametrize(
    ("row_share", "server_share", "offered"), [(None, 0.0, False), (None, 0.5, True), (0.0, 0.5, False)]
)
def test_the_rows_share_of_watched_titles_else_the_servers(sessions, tmp_path, row_share, server_share, offered):
    row_id, user_id = seed(sessions, agent_scope="person", build="per_person", watched_pct=row_share)
    with sessions() as s:
        SettingsStore(s, Secrets()).set("recommendations.watched_pct", server_share)
        s.commit()
    curator = ScriptedCurator(search(), build(SIX))

    def profile(session, _user_id):
        return make_profile(history=[make_watched("Film 12", tmdb_id=12)])

    make(deps(sessions, tmp_path, curator, profile), sessions, row_id, user_id)

    assert ("m12 |" in curator.seen[1][1][-1][0].text) is offered


def test_the_next_list_is_told_the_last_five_names(sessions, tmp_path):
    row_id, _user = seed(sessions)
    for n in range(7):
        make(deps(sessions, tmp_path, good(f"List {n}")), sessions, row_id)
    curator = good("Next")

    make(deps(sessions, tmp_path, curator), sessions, row_id)

    message = curator.seen[0][1][0].text
    assert "Last time's row was List 6" in message and "List 2" in message and "List 1" not in message
    # Its titles with their years, so a row that is only brought up to date can change some.
    assert "Its titles were: Film 1 (2001); Film 2 (2002);" in message


@pytest.mark.parametrize(("language", "told"), [("en", False), ("da", True)])
@pytest.mark.parametrize("scope", ["everyone", "person"])
def test_the_ai_is_told_the_language_rows_are_named_in(sessions, tmp_path, scope, language, told):
    row_id, user_id = seed(sessions, agent_scope=scope, build="per_person" if scope == "person" else "shared")
    with sessions() as s:
        SettingsStore(s).set("row.language", language)
        s.commit()
    curator = good()

    _run, result = make(deps(sessions, tmp_path, curator), sessions, row_id, user_id if scope == "person" else None)

    assert result.status == "ok", result.error
    assert ("Write the name in Danish." in curator.seen[0][0]) is told
    assert ("Write the name in" in curator.seen[0][0]) is told


def make_missing(deps_, sessions, row_id, **kwargs):
    return rotation.make_missing_lists(deps_, [row_id], kwargs.pop("user_ids", None), dry_run=False, **kwargs)


def test_a_run_makes_the_first_list_and_leaves_a_row_that_has_one(sessions, tmp_path):
    row_id, _user = seed(sessions)
    assert make_missing(deps(sessions, tmp_path, good()), sessions, row_id) == {}
    before = row(sessions, row_id)
    curator = good("Another")

    assert make_missing(deps(sessions, tmp_path, curator), sessions, row_id) == {}

    assert before[0] is not None
    assert curator.seen == [] and row(sessions, row_id) == before


def test_a_dry_run_makes_no_first_list_and_says_one_would_be(sessions, tmp_path):
    row_id, user_id = seed(sessions, agent_scope="person", build="per_person")
    curator = good()

    notes = rotation.make_missing_lists(deps(sessions, tmp_path, curator), [row_id], [user_id], dry_run=True)

    assert notes == {("zelda", "agent"): rotation.NO_LIST_IN_DRY_RUN}
    assert curator.seen == []
    with sessions() as s:
        assert s.query(AgentRun).count() == 0


def test_a_run_says_why_a_row_still_has_no_list(sessions, tmp_path):
    row_id, _user = seed(sessions)
    curator = ScriptedCurator(CuratorError("Timeout"))

    notes = make_missing(deps(sessions, tmp_path, curator), sessions, row_id)

    with sessions() as s:
        error = s.scalars(select(AgentRun.error)).one()
    assert notes == {("", "agent"): rotation.NO_LIST_MADE.format(error=error)}


def test_a_run_waits_like_the_schedule_on_a_row_that_keeps_failing(sessions, tmp_path):
    row_id, _user = seed(sessions)
    with sessions() as s:
        for _ in range(records.FAILING_AFTER):
            s.add(AgentRun(collection_id=row_id, status="failed", cause="schedule", tokens=5))
        s.commit()
    curator = good()

    notes = make_missing(deps(sessions, tmp_path, curator), sessions, row_id)

    assert notes == {("", "agent"): rotation.NO_LIST_BACKING_OFF}
    assert curator.seen == []


def test_the_nightly_pass_makes_no_list_before_setup_is_finished(sessions, tmp_path, monkeypatch):
    from shortlist.server.services import jobs

    seed(sessions)
    curator = good()
    monkeypatch.setattr(lists, "saved_curator", lambda *_args, **_: curator)
    run_service = SimpleNamespace(
        library_table=library_table(tmp_path),
        profile_with_history=History(),
        similar_titles=lambda: None,
        build_tmdb_only=lambda: None,
    )
    state = SimpleNamespace(sessions=sessions, secrets=Secrets(), run_service=run_service)

    def nightly(finished: bool) -> list[str]:
        with sessions() as s:
            SettingsStore(s).set("setup.completed", finished)
        jobs._HANDLERS["themes.rotate"](state, {})
        with sessions() as s:
            return list(s.scalars(select(AgentRun.status)))

    assert nightly(False) == []
    with sessions() as s:
        assert s.scalar(select(Theme)) is None
    assert nightly(True) == ["ok"]
    with sessions() as s:
        assert s.scalar(select(Theme)) is not None


@pytest.mark.parametrize("why", ["restricted", "paused"])
def test_nobody_a_run_skips_gets_a_list(sessions, why):
    _row_id, user_id = seed(sessions, agent_scope="person", build="per_person")
    with sessions() as s:
        user = s.get(User, user_id)
        if why == "paused":
            user.prefs = {"paused": True}
        else:
            user.restricted, user.restriction_profile = True, "little_kid"
        s.commit()

    assert rotation.agent_targets(sessions) == []


def test_a_try_of_a_saved_row_counts_its_tokens_and_is_not_its_list(sessions, tmp_path):
    row_id, _user = seed(sessions)
    brief = lists.Brief("A prompt long enough", "everyone", (), 10, 150_000, "movie", (), 10)
    with sessions() as s:
        run_id = records.claim(s, collection_id=row_id, user_id=None, cause="try")
        # A try in progress never refuses a new list for the row.
        records.release(records.claim(s, collection_id=row_id, user_id=None, cause="owner"))

    lists.try_it(deps(sessions, tmp_path, good()), run_id, brief, None)

    assert row(sessions, row_id) == (None, 200)
    with sessions() as s:
        assert records.last_lists(s, row_id, None) == []
        assert records.saved_films(s, row_id) == ()
        assert records.saved_film_titles(s, row_id) == []
        assert records.failing_since(s, row_id, None) is None


def test_tries_never_push_a_rows_lists_out_of_its_records(sessions):
    row_id, _user = seed(sessions)
    with sessions() as s:
        s.add(AgentRun(collection_id=row_id, status="failed", cause="schedule"))
        for _ in range(records.RUNS_KEPT + 1):
            s.add(AgentRun(collection_id=row_id, status="ok", cause="try"))
        s.commit()

        records.prune_agent_runs(s)
        s.commit()

        causes = [run.cause for run in s.query(AgentRun)]
    assert causes.count("schedule") == 1 and causes.count("try") == records.RUNS_KEPT


def test_a_try_is_forgotten_after_a_month_and_a_rows_own_list_is_not(sessions):
    """A try for one person names what they watched, so even the newest good one goes."""
    row_id, user_id = seed(sessions)
    today = datetime.now(UTC)
    with sessions() as s:
        for days in (31, 29):
            started = today - timedelta(days=days)
            s.add(AgentRun(collection_id=None, user_id=user_id, status="ok", cause="try", started_at=started))
            s.add(AgentRun(collection_id=row_id, user_id=user_id, status="ok", cause="schedule", started_at=started))
        s.commit()

        assert records.prune_agent_runs(s) == 1
        s.commit()

        kept = [(run.cause, (today - run.started_at).days) for run in s.query(AgentRun).order_by(AgentRun.id)]
    assert kept == [("schedule", 31), ("try", 29), ("schedule", 29)]


def test_a_second_list_asking_for_a_waiting_title_is_added_to_it(sessions, tmp_path, monkeypatch):
    row_id, _user = seed(sessions, agent_scope="person", build="per_person", agent_ask_missing=True)
    with sessions() as s:
        other = User(plex_account_id=2, username="Bo Marsh", slug="bo", enabled=True, user_type="shared")
        s.add(other)
        s.commit()
        other_id = other.id

    for user_id in (_user, other_id, other_id):
        deps_ = asking(sessions, tmp_path, monkeypatch, wants("Heat"))
        result = make(deps_, sessions, row_id, user_id)[1]
        assert result.status == "ok", result.error

    (waiting,) = requests_filed(sessions)
    assert sorted(waiting.wanters) == ["Bo Marsh", "Zelda Quint"]
    assert waiting.demand == 2
    assert [why["user"] for why in waiting.why] == ["Zelda Quint", "Bo Marsh"]


def people(sessions, count: int) -> None:
    with sessions() as s:
        for n in range(count):
            s.add(User(plex_account_id=10 + n, username=f"p{n}", slug=f"p{n}", enabled=True, user_type="shared"))
        s.commit()


def test_a_run_for_some_people_makes_no_list_for_a_row_for_everyone(sessions, tmp_path):
    row_id, user_id = seed(sessions)
    curator = good()

    assert make_missing(deps(sessions, tmp_path, curator), sessions, row_id, user_ids=[user_id]) == {}

    assert curator.seen == []


def test_a_row_whose_ai_is_paused_gets_no_first_list_and_says_so(sessions, tmp_path):
    row_id, _user = seed(sessions, ai_paused=True)
    curator = good()

    assert make_missing(deps(sessions, tmp_path, curator), sessions, row_id) == {("", "agent"): lists.PAUSED}

    assert curator.seen == []


def test_a_prompt_that_fails_for_three_people_is_not_tried_on_the_rest(sessions, tmp_path, monkeypatch):
    row_id, _user = seed(sessions, agent_scope="person", build="per_person")
    people(sessions, 4)
    asked = []

    def fail(deps_, run_id, **_):
        asked.append(run_id)
        lists.record_failure(deps_, run_id, "Nope.")
        records.release(run_id)
        return lists.AgentResult(error="Nope.", status="failed", tokens=500)

    monkeypatch.setattr(lists, "make_list", fail)

    notes = make_missing(deps(sessions, tmp_path, good()), sessions, row_id)

    assert len(asked) == 3
    assert list(notes.values()).count(rotation.NO_LIST_STOPPED) == 2


def test_pausing_all_runs_stops_the_lists_still_to_make(sessions, tmp_path, monkeypatch):
    row_id, _user = seed(sessions, agent_scope="person", build="per_person")
    people(sessions, 2)
    asked = []

    def pause(deps_, run_id, **_):
        asked.append(run_id)
        with sessions() as s:
            SettingsStore(s, deps_.secrets).set("paused_all", True)
        lists.record_failure(deps_, run_id, "Nope.")
        records.release(run_id)
        return lists.AgentResult(error="Nope.", status="failed")

    monkeypatch.setattr(lists, "make_list", pause)

    notes = make_missing(deps(sessions, tmp_path, good()), sessions, row_id)

    assert len(asked) == 1
    assert list(notes.values()).count(rotation.NO_LIST_ALL_PAUSED) == 2


def test_a_cancelled_run_makes_no_list(sessions, tmp_path):
    row_id, _user = seed(sessions)
    curator = good()

    assert make_missing(deps(sessions, tmp_path, curator), sessions, row_id, cancelled=lambda: True) == {}

    assert curator.seen == []


@pytest.mark.parametrize(("own", "expected"), [(None, 0.8), (0.0, 0.0), (-0.4, -0.4)])
def test_brief_inherits_server_recency(sessions, own, expected):
    row_id, _user = seed(sessions, recency=own)
    with sessions() as s:
        SettingsStore(s, Secrets()).set("recommendations.recency", 0.8)

        brief = lists.brief_of(s, Secrets(), s.get(Collection, row_id))

    assert brief.recency == expected


@pytest.mark.parametrize(
    ("fields", "for_person", "told"),
    [
        ({"agent_tools": ["popular"]}, False, True),
        ({"agent_tools": []}, False, False),
        ({"agent_tools": ["popular"], "build": "per_person", "agent_scope": "person"}, True, False),
    ],
)
def test_only_a_list_for_everyone_hears_how_many_people_watched_a_title(sessions, tmp_path, fields, for_person, told):
    row_id, user_id = seed(sessions, **fields)
    with sessions() as s:
        other = User(plex_account_id=2, username="second", slug="second", enabled=True, user_type="shared")
        s.add(other)
        s.flush()
        for watcher, tmdb_id in ((user_id, 3), (other.id, 3), (other.id, 4)):
            s.add(
                WatchedTitle(
                    user_id=watcher,
                    tmdb_id=tmdb_id,
                    media_type="movie",
                    title=f"Film {tmdb_id}",
                    viewed_at=NOW,
                    section_key="1",
                    rating_key=tmdb_id,
                )
            )
        s.commit()
    curator = good()

    _run, result = make(deps(sessions, tmp_path, curator), sessions, row_id, user_id if for_person else None)

    assert result.status == "ok", result.error
    sent = str(curator.seen)
    assert ("watched by 2 here" in sent) is told
    assert "watched by 1 here" not in sent
    assert ("few or none here have watched it" in sent) is told
