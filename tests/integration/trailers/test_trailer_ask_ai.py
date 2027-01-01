"""`trailers.choose`: the AI picks each person's titles, and the clips job fills the rows from what it picked."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest
from plexapi.exceptions import BadRequest

from shortlist.engine.models import RequestConfig
from shortlist.server.db.models import Collection, Job, MissingPick, RequestCandidate, TrailerChoice, TrailerPick, User
from shortlist.server.services.jobs import JobPostponed
from shortlist.server.services.requests import offering
from shortlist.server.services.rows.editing import apply_row_patch
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.services.runs import context_builder
from shortlist.server.services.trailers import ask_ai
from shortlist.server.services.trailers import state as trailer_state
from tests.integration.trailers.prepare_support import trailer_rows

#: Best score first. The AI below likes them the other way round.
BY_SCORE = [11, 12, 13, 14, 15, 16]
THIS_YEAR = datetime.now(UTC).year


class FakeAI:
    """Picks the titles it is shown last to first."""

    can_complete = True

    def __init__(self) -> None:
        self.asked: list[dict] = []
        self.told: list[str] = []
        self.while_answering = lambda: None
        self.fails = False
        self.within_s = 0.0

    def complete(self, system, user, *, max_tokens=None):
        self.asked.append(json.loads(user))
        self.told.append(system)
        self.while_answering()
        if self.fails:
            raise RuntimeError("no answer")
        ids = [title["id"] for title in self.asked[-1]["titles"]][::-1][: self.asked[-1]["pick"]]
        return json.dumps([{"id": found, "reason": "A quiet one."} for found in ids])


@pytest.fixture
def ai(monkeypatch) -> FakeAI:
    fake = FakeAI()

    def saved(*_args, within_s, **_how):
        fake.within_s = within_s
        return fake

    monkeypatch.setattr(ask_ai, "saved_curator", saved)
    return fake


@pytest.fixture
def people(app) -> list[int]:
    """Everyone's id. Each wants the same six films, and their row holds two."""
    app.set("recommendations.recency", 0.0)
    with app.state.sessions() as session:
        session.query(MissingPick).delete()
        session.query(Job).delete()
        everyone = [user_id for (user_id,) in session.query(User.id).order_by(User.id)]
        for user_id in everyone:
            for place, tmdb_id in enumerate(BY_SCORE):
                want(session, user_id, tmdb_id, score=20.0 - place)
        [row] = trailer_rows(session)
        row.size = 2
        session.commit()
    return everyone


def want(session, user_id: int, tmdb_id: int, *, score: float) -> None:
    session.add(
        MissingPick(
            user_id=user_id,
            tmdb_id=tmdb_id,
            media="movie",
            title=f"Title {tmdb_id}",
            year=THIS_YEAR,
            votes=900,
            score=score,
        )
    )


def queued(app) -> list[tuple[str, dict]]:
    with app.state.sessions() as session:
        return [(job.kind, job.payload) for job in session.query(Job)]


def held_by(app, user_id: int) -> list[int]:
    with app.state.sessions() as session:
        picks = session.query(TrailerPick.tmdb_id).filter_by(user_id=user_id).order_by(TrailerPick.id)
        return [tmdb_id for (tmdb_id,) in picks]


def declined(app, *tmdb_ids: int) -> None:
    with app.state.sessions() as session:
        for tmdb_id in tmdb_ids:
            session.add(RequestCandidate(tmdb_id=tmdb_id, media_type="movie", title="A film", status="rejected"))
        session.commit()


def test_everyones_titles_are_the_ais_however_long_it_takes_over_each_person(app, people, ai):
    app.tick = 200

    result = ask_ai.run_choose(app.state)
    app.tick = 10
    app.prepare()

    assert result["detail"] == f"The AI chose titles for {len(people)} people"
    assert ai.within_s == 45 * 60, "a plan's own calls stop when the pass does"
    assert [held_by(app, user_id) for user_id in people] == [[16, 15]] * len(people)
    with app.state.sessions() as session:
        assert {pick.reason for pick in session.query(TrailerPick)} == {"A quiet one."}


def test_making_the_clips_asks_no_ai(app, people, monkeypatch):
    made = []
    monkeypatch.setattr(context_builder, "make_curator", lambda provider, **_how: made.append(provider) or FakeAI())
    app.set("curator.provider", "anthropic")

    app.prepare()

    assert made == []
    assert held_by(app, people[0]) == [11, 12]
    ask_ai.run_choose(app.state)
    assert made == ["anthropic"], "the AI was there to ask"


def test_the_clips_are_still_queued_when_the_choosing_fails(app, people, monkeypatch, ai):
    def unreadable(*_args):
        raise RuntimeError("The libraries could not be read")

    monkeypatch.setattr(ask_ai, "titles_owned", unreadable)

    with pytest.raises(RuntimeError):
        ask_ai.run_choose(app.state, scheduled=True)

    assert queued(app) == [("trailers.prepare", {"scheduled": True})]


def test_a_row_filled_without_the_ai_is_chosen_again_once_and_keeps_what_the_ai_likes_too(app, people, ai):
    with app.state.sessions() as session:
        session.query(MissingPick).filter(MissingPick.tmdb_id.in_([13, 14, 15])).delete()
        session.commit()
    app.prepare()
    assert held_by(app, people[0]) == [11, 12]

    ask_ai.run_choose(app.state)
    app.prepare()
    assert held_by(app, people[0]) == [12, 16]

    ai.asked.clear()
    ask_ai.run_choose(app.state)
    app.prepare()
    assert ai.asked == []
    assert held_by(app, people[0]) == [12, 16]


def test_a_free_place_is_filled_from_the_ais_picks_and_the_ai_is_asked_again_once_they_run_out(app, people, ai):
    ask_ai.run_choose(app.state)
    app.prepare()
    ai.asked.clear()

    declined(app, 16)
    ask_ai.run_choose(app.state)
    app.prepare()
    assert ai.asked == []
    assert held_by(app, people[0]) == [15, 14]

    declined(app, 15, 14, 13)
    ask_ai.run_choose(app.state)
    app.prepare()
    assert [[title["id"] for title in asked["titles"]] for asked in ai.asked] == [["movie:11", "movie:12"]] * len(
        people
    )
    assert held_by(app, people[0]) == [12, 11]


def test_the_titles_someone_keeps_are_not_put_to_the_ai_again(app, people, ai):
    ask_ai.run_choose(app.state)
    app.prepare()
    ai.asked.clear()

    declined(app, 16, 14, 13)
    ask_ai.run_choose(app.state)

    assert [[title["id"] for title in asked["titles"]] for asked in ai.asked] == [["movie:11", "movie:12"]] * len(
        people
    )


def test_a_changed_lean_has_the_ai_choose_again(app, people, ai):
    ask_ai.run_choose(app.state)
    app.prepare()
    ai.asked.clear()
    app.set("recommendations.recency", 1.0)
    with app.state.sessions() as session:
        want(session, people[0], 21, score=0.1)
        session.commit()

    ask_ai.run_choose(app.state)
    app.prepare()

    assert len(ai.asked) == len(people)
    assert held_by(app, people[0]) == [16, 21]


def look_for(app, words: str) -> None:
    """Save the row with ``words`` for the AI, as its editor does."""
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        body = CollectionIn(name=row.name, trailer_row=True, agent_prompt=words)
        apply_row_patch(session, None, row, body, {"agent_prompt"}, is_default=False, default_rename_to="")
        session.commit()


def test_new_words_for_the_ai_have_it_choose_everyones_titles_again(app, people, ai):
    ask_ai.run_choose(app.state)
    app.prepare()
    assert held_by(app, people[0]) == [16, 15]
    with app.state.sessions() as session:
        want(session, people[0], 21, score=0.1)
        session.commit()
    ai.asked.clear()
    ai.told.clear()

    look_for(app, "  Nothing scary. ")
    ask_ai.run_choose(app.state)
    app.prepare()

    assert len(ai.asked) == len(people)
    assert all("\nNothing scary.\n" in told for told in ai.told)
    assert held_by(app, people[0]) == [16, 21]

    look_for(app, "Nothing scary.")
    ask_ai.run_choose(app.state)
    assert len(ai.asked) == len(people), "the same words ask for nothing new"


def test_the_ais_picks_are_kept_however_many_titles_wait_for_the_owner(app, people, ai):
    waiting = range(100, 140)
    with app.state.sessions() as session:
        for tmdb_id in waiting:
            want(session, people[0], tmdb_id, score=50.0)
            session.add(RequestCandidate(tmdb_id=tmdb_id, media_type="movie", title="A film", status="pending"))
        session.commit()
    look_for(app, "Nothing scary.")

    ask_ai.run_choose(app.state)

    with app.state.sessions() as session:
        choice = session.query(TrailerChoice).filter_by(user_id=people[0]).one()
        picked = [title["id"] for title in ai.asked[0]["titles"]][::-1][:4]
        assert {f"{media}:{tmdb_id}" for media, tmdb_id, _reason in choice.titles} == set(picked)
        assert 16 in [tmdb_id for _media, tmdb_id, _reason in choice.titles], "one that waits for nobody"


def test_an_answer_to_the_old_words_is_not_kept(app, people, ai):
    ai.while_answering = lambda: look_for(app, "Nothing scary.")

    ask_ai.run_choose(app.state)

    with app.state.sessions() as session:
        assert session.query(TrailerChoice).count() == 0


def test_a_new_limit_asks_the_ai_only_for_whom_its_last_picks_no_longer_fill_the_row(app, people, ai):
    with app.state.sessions() as session:
        theirs = session.query(MissingPick).filter_by(user_id=people[0])
        theirs.filter(MissingPick.tmdb_id != 11).update({"year": 1999})
        session.commit()
    ask_ai.run_choose(app.state)
    app.prepare()
    assert held_by(app, people[0]) == [16, 15]
    ai.asked.clear()

    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        row.min_year = THIS_YEAR
        session.commit()
    ask_ai.run_choose(app.state)
    app.prepare()

    assert [[title["id"] for title in asked["titles"]] for asked in ai.asked] == [["movie:11"]]
    assert held_by(app, people[0]) == [11]
    assert [held_by(app, user_id) for user_id in people[1:]] == [[16, 15]] * (len(people) - 1)


def test_a_changed_lean_the_ai_did_not_answer_for_is_put_to_it_again(app, people, ai):
    ask_ai.run_choose(app.state)
    app.prepare()
    app.set("recommendations.recency", 1.0)
    ai.fails = True
    ask_ai.run_choose(app.state)
    app.prepare()
    assert held_by(app, people[0]) == [11, 12]

    ai.fails = False
    ask_ai.run_choose(app.state)
    app.prepare()

    assert held_by(app, people[0]) == [16, 15]


def test_when_the_ai_does_not_answer_the_row_is_filled_by_score_and_put_right_next_time(app, people, ai):
    ai.fails = True
    result = ask_ai.run_choose(app.state)
    app.prepare()
    assert result == {
        "detail": f"Best matches for {len(people)} people the AI didn't get to",
        "quiet": False,
    }
    assert held_by(app, people[0]) == [11, 12]

    ai.fails = False
    ask_ai.run_choose(app.state)
    app.prepare()

    assert held_by(app, people[0]) == [16, 15]


def test_titles_the_download_apps_have_are_not_put_to_the_ai(app, people, ai, monkeypatch):
    app.state.run_service.build_requests_context = lambda: (RequestConfig(), None)
    monkeypatch.setattr(offering, "drop_what_apps_have", lambda *_args: [])

    assert ask_ai.run_choose(app.state) == {"detail": "Nobody needed new titles", "quiet": True}
    assert ai.asked == []


def test_with_no_time_for_everyone_whoever_was_left_out_goes_first_next_time(app, people, ai, monkeypatch):
    monkeypatch.setattr(ask_ai, "_ASK_FOR_S", 15.0)
    ask_ai.run_choose(app.state)
    with app.state.sessions() as session:
        [first] = session.query(TrailerChoice).all()
        first.titles = []  # they need titles again too
        served = first.user_id
        session.commit()

    ask_ai.run_choose(app.state)

    with app.state.sessions() as session:
        [second] = [choice.user_id for choice in session.query(TrailerChoice) if choice.titles]
    assert second != served


def turn_off(app) -> None:
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        row.size = 5  # the fewest a row may hold when it is saved
        session.commit()
    app.turn_off()


def while_the_ai_answers(ai, happens) -> None:
    """Have ``happens`` take place while the AI picks for the first person."""
    answer = ai.complete

    def complete(*args, **kwargs):
        if not ai.asked:
            happens()
        return answer(*args, **kwargs)

    ai.complete = complete


def test_turning_the_row_off_stops_the_asking(app, people, ai):
    while_the_ai_answers(ai, lambda: turn_off(app))

    ask_ai.run_choose(app.state)

    assert len(ai.asked) == 1


@pytest.mark.parametrize("change", [{"enabled": False}, {"restriction_profile": "little_kid"}])
def test_someone_the_row_is_not_for_any_more_is_not_put_to_the_ai(app, people, ai, change):
    def change_the_last() -> None:
        with app.state.sessions() as session:
            session.query(User).filter_by(id=people[-1]).update(change)
            session.commit()

    while_the_ai_answers(ai, change_the_last)

    result = ask_ai.run_choose(app.state)

    assert len(ai.asked) == len(people) - 1
    assert result["detail"] == f"The AI chose titles for {len(people) - 1} people"


def test_a_row_deleted_meanwhile_ends_the_asking_and_the_clips_still_come_next(app, people, ai):
    def delete_the_row() -> None:
        with app.state.sessions() as session:
            [row] = trailer_rows(session)
            session.delete(row)
            session.commit()

    while_the_ai_answers(ai, delete_the_row)

    assert ask_ai.run_choose(app.state)["detail"] == "Nobody needed new titles"
    assert len(ai.asked) == 1
    assert [kind for kind, _payload in queued(app)] == ["trailers.prepare"]


def test_closing_shortlist_stops_the_asking_and_leaves_the_rest_for_when_it_is_back(app, people, ai):
    while_the_ai_answers(ai, lambda: setattr(app.state, "shutting_down", True))
    with pytest.raises(JobPostponed):
        ask_ai.run_choose(app.state)
    assert len(ai.asked) == 1

    app.state.shutting_down = False
    ask_ai.run_choose(app.state)

    assert len(ai.asked) == len(people)


def test_someone_who_leaves_the_row_leaves_nothing_the_ai_picked_behind(app, people, ai):
    ask_ai.run_choose(app.state)
    with app.state.sessions() as session:
        session.get(User, people[0]).enabled = False
        session.commit()

    app.prepare()

    with app.state.sessions() as session:
        assert {user_id for (user_id,) in session.query(TrailerChoice.user_id)} == set(people[1:])


@pytest.mark.parametrize("scheduled", [True, False])
def test_the_clips_come_next_once(app, people, ai, scheduled):
    ask_ai.run_choose(app.state, scheduled=scheduled)
    ask_ai.run_choose(app.state, scheduled=scheduled)

    assert queued(app) == [("trailers.prepare", {"scheduled": True} if scheduled else {})]


def test_titles_chosen_while_the_last_clips_are_being_finished_get_a_pass_of_their_own(app, people, ai):
    """The pass already in the queue only finishes those clips."""
    with app.state.sessions() as session:
        trailer_state.update_in_transaction(session, waiting=3)
        session.add(Job(kind="trailers.prepare", payload={}))
        session.commit()

    ask_ai.run_choose(app.state)
    ask_ai.run_choose(app.state)

    assert [kind for kind, _payload in queued(app)] == ["trailers.prepare"] * 2


def _no_ai(app, monkeypatch):
    monkeypatch.setattr(ask_ai, "saved_curator", lambda *_args, **_how: None)


def _ai_signed_out(app, monkeypatch):
    def signed_out(*_args, **_how):
        raise RuntimeError("sign in again")

    monkeypatch.setattr(ask_ai, "saved_curator", signed_out)


def _safe_mode(app, monkeypatch):
    app.safe_mode = True


def _row_off(app, monkeypatch):
    turn_off(app)
    with app.state.sessions() as session:
        session.query(Job).delete()
        session.commit()


@pytest.mark.parametrize(
    ("without", "says"),
    [
        (_no_ai, "No AI is connected, so everyone gets their best matches"),
        (_ai_signed_out, "The AI could not be used, so everyone gets their best matches"),
        (_safe_mode, "Safe mode is on, so the AI was not asked"),
        (_row_off, "Row in Plex is off, so nobody needed titles"),
    ],
)
def test_without_an_ai_to_ask_the_clips_still_come_next(app, people, ai, monkeypatch, without, says):
    without(app, monkeypatch)

    assert ask_ai.run_choose(app.state) == {"detail": says, "quiet": True}
    assert ai.asked == []
    assert [kind for kind, _payload in queued(app)] == ["trailers.prepare"]


def test_a_paused_server_asks_nothing_and_queues_nothing(app, people, ai):
    app.set("paused_all", True)

    assert ask_ai.run_choose(app.state)["quiet"] is True

    assert ai.asked == [] and queued(app) == []


def test_someone_the_ai_reached_in_one_row_only_counts_once_as_left_out(app, people, ai, monkeypatch):
    monkeypatch.setattr(ask_ai, "_ASK_FOR_S", 15.0)
    with app.state.sessions() as session:
        session.query(User).filter(User.id != people[0]).update({"enabled": False})
        session.add(
            Collection(slug="more", name="More", size=1, trailer_row=True, media="both", enabled=True, recency=1.0)
        )
        session.commit()

    result = ask_ai.run_choose(app.state)

    assert len(ai.asked) == 1
    assert result["detail"] == "Best matches for 1 person the AI didn't get to"


def test_each_row_has_picks_of_its_own(app, people, ai):
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        session.add(
            Collection(slug="more", name="More", size=1, trailer_row=True, media="both", enabled=True, recency=1.0)
        )
        session.commit()

    result = ask_ai.run_choose(app.state)

    assert result["detail"] == f"The AI chose titles for {len(people)} people"
    with app.state.sessions() as session:
        choices = {(c.collection_id, c.user_id, c.recency) for c in session.query(TrailerChoice)}
        [other] = [found.id for found in trailer_rows(session) if found.id != row.id]
    assert choices == {(row_id, user_id, lean) for row_id, lean in ((row.id, 0.0), (other, 1.0)) for user_id in people}


def test_while_plex_is_down_both_jobs_wait_and_the_choosing_goes_on_when_it_is_back(app, people, ai):
    def down():
        raise BadRequest("(503) service_unavailable; http://plex:32400/ <html></html>")

    up, app.state.run_service.build_plex_reader = app.state.run_service.build_plex_reader, down
    for job in (lambda: ask_ai.run_choose(app.state), app.prepare):
        with pytest.raises(JobPostponed):
            job()
    assert (len(ai.asked), queued(app)) == (0, [])

    app.state.run_service.build_plex_reader = up
    ask_ai.run_choose(app.state)

    assert len(ai.asked) == len(people)
