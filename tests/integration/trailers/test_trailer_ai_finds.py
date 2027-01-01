"""`trailers.choose`: an AI looks for titles for whoever has few left, in a row that takes them from an AI."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from shortlist.engine import breaker
from shortlist.engine.curator.base import CuratorError
from shortlist.engine.models import MediaType, RequestConfig, UserProfile, UserType, WatchedItem
from shortlist.engine.picking.ranking import new_from
from shortlist.server.db.models import Collection, MissingPick, PickOffer, RequestCandidate, TrailerChoice, User
from shortlist.server.services.jobs import JobPostponed
from shortlist.server.services.requests import offering
from shortlist.server.services.requests.pool import pool_of
from shortlist.server.services.rows.editing import apply_row_patch
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.services.rows.mutations import delete_row_in_session
from shortlist.server.services.trailers import ask_ai, find
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.ledger import CHANNEL
from tests.integration.trailers.ask_ai_support import THIS_YEAR, FakeAI, held_by, look_for, queued
from tests.integration.trailers.prepare_support import trailer_rows
from tests.unit.engine.agent.support import calls, library_table

#: What the AI names, in the order it likes them: TMDB id -> title.
NAMED = {901: "Heat", 902: "Ran", 903: "Vertigo", 904: "Tampopo"}
FOUND = set(NAMED)
#: A lean towards newer titles, and the first year that counts as new with it.
NEWER = 0.8
CUT = new_from(THIS_YEAR, NEWER)


class FindingAI(FakeAI):
    """Names the same titles for everyone and has no more, then picks from them like `FakeAI`."""

    supports_tools = True

    def __init__(self) -> None:
        super().__init__()
        self.last_tokens = 0
        self.sent: list[str] = []
        self.offered: set[str] = set()
        self.told: list[str] = []
        self.while_finding = lambda: None
        self.breaks = False
        self.tokens = 100
        self.names = list(NAMED.values())
        #: The kinds `search_missing` allowed, per person looked for.
        self.kinds: list[list[str]] = []

    def converse(self, system, conversation, tools, *, max_tokens=8000):
        if len(conversation) > 1:
            self.told.append(conversation[-1][0].text)
            return calls(("suggest_titles", {"titles": []}))
        self.sent.append(str(conversation[0]))
        self.offered |= {tool.name for tool in tools}
        self.kinds += [t.schema["properties"]["kind"]["enum"] for t in tools if t.name == "search_missing"]
        self.while_finding()
        self.last_tokens = 0 if self.breaks else self.tokens
        if self.breaks:
            raise CuratorError("no answer")
        titles = [{"title": title, "year": 1995, "kind": "film", "because": "Ronin (1998)"} for title in self.names]
        return calls(("suggest_titles", {"titles": titles}))


@pytest.fixture
def finder(app, people, tmp_path, monkeypatch) -> FindingAI:
    """An AI that finds titles, for people with none left whose row takes them from an AI alone."""
    fake = FindingAI()
    monkeypatch.setattr(ask_ai, "saved_curator", lambda *_args, **_how: fake)
    tmdb = SimpleNamespace(genre_names=lambda _media: {}, search_all=lambda name, _media: on_tmdb(name))
    service = app.state.run_service
    service.library_table = library_table(tmp_path)
    service.build_requests_context = lambda: (RequestConfig(), tmdb)
    service.profile_with_history = profile
    with app.state.sessions() as session:
        session.query(MissingPick).delete()
        session.commit()
    take_from(app, "ai")
    return fake


def on_tmdb(name: str) -> list[dict]:
    """TMDB's answer. Each title is rated a little lower than the one before it."""
    more = {"release_date": "1995-05-01", "vote_count": 900, "original_language": "en"}
    return [
        {"id": tmdb_id, "title": title, "vote_average": 8.0 - (tmdb_id - 901) / 10, **more}
        for tmdb_id, title in NAMED.items()
        if title == name
    ]


def profile(session, user_id: int) -> UserProfile:
    user = session.get(User, user_id)
    ronin = WatchedItem("Ronin", MediaType.MOVIE, datetime.now(UTC), tmdb_id=8195, year=1998)
    return UserProfile(user.username, user.plex_account_id, UserType.SHARED, slug=user.slug, history=[ronin])


def take_from(app, source: str) -> None:
    """Save where the row's titles come from, as its editor does."""
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        body = CollectionIn(name=row.name, trailer_row=True, titles_from=source, agent_prompt=row.agent_prompt)
        apply_row_patch(session, None, row, body, {"titles_from"}, is_default=False, default_rename_to="")
        session.commit()


def in_pool(app, user_id: int) -> set[int]:
    with app.state.sessions() as session:
        return {title.tmdb_id for title in pool_of(session, user_id)}


def add_titles(app, user_id: int, *tmdb_ids: int, media: str = "movie", year: int | None = None, score=1.0) -> None:
    """Titles a row of theirs found."""
    with app.state.sessions() as session:
        for tmdb_id in tmdb_ids:
            pick = {"tmdb_id": tmdb_id, "media": media, "year": year, "score": score}
            session.add(MissingPick(user_id=user_id, title="F", votes=900, **pick))
        session.commit()


def row_holds(app, size: int) -> None:
    with app.state.sessions() as session:
        trailer_rows(session)[0].size = size
        session.commit()


def choice_of(app, user_id: int) -> tuple[datetime, list]:
    """When the AI last picked for them, and what."""
    with app.state.sessions() as session:
        choice = session.query(TrailerChoice).filter_by(user_id=user_id).one()
        return choice.chosen_at, choice.titles


def test_what_the_ai_finds_fills_everyones_row(app, people, finder):
    result = ask_ai.run_choose(app.state)
    app.prepare()

    count = len(people)
    found, chose = f"The AI found {4 * count} titles for {count} people", f"The AI chose titles for {count} people"
    assert result["detail"] == f"{found}. {chose}"
    assert len(finder.sent) == count
    assert "search_missing" in finder.offered and "search_library" not in finder.offered
    assert [held_by(app, user_id) for user_id in people] == [[904, 903]] * count
    with app.state.sessions() as session:
        assert {pick.seed_title for pick in session.query(MissingPick)} == {"Ronin"}
        assert trailer_rows(session)[0].ai_tokens == 100 * count


def test_one_person_is_one_person_in_what_the_job_says(app, people, finder):
    for user_id in people[1:]:
        add_titles(app, user_id, 11, 12)
        add_titles(app, user_id, 21, 22, media="show")
    take_from(app, "both")
    assert ask_ai.run_choose(app.state)["detail"].startswith("The AI found 4 titles for 1 person.")


def test_a_row_filled_from_the_rows_never_has_the_ai_look(app, people, finder):
    take_from(app, "rows")
    assert ask_ai.run_choose(app.state) == {"detail": "Nobody needed new titles", "quiet": True}
    assert finder.sent == []


def test_with_both_the_ai_looks_only_for_whoever_has_too_few(app, people, finder):
    add_titles(app, people[0], 11, 12)
    add_titles(app, people[0], 11, 12, media="show")
    add_titles(app, people[1], 11, media="show")
    take_from(app, "both")

    ask_ai.run_choose(app.state)

    assert len(finder.sent) == len(people) - 1
    assert in_pool(app, people[0]) == {11, 12}
    assert in_pool(app, people[1]) == {11, *FOUND}


def test_the_one_with_fewest_titles_left_is_looked_for_first(app, people, finder):
    row_holds(app, 4)
    for user_id in people[:-1]:
        add_titles(app, user_id, 11)
    take_from(app, "both")
    finder.while_finding = lambda: setattr(app.state, "shutting_down", True)

    with pytest.raises(JobPostponed):
        ask_ai.run_choose(app.state)

    assert [user_id for user_id in people if in_pool(app, user_id) & FOUND] == [people[-1]]


def test_the_ai_looks_again_after_three_days_for_whoever_still_has_too_few(app, people, finder):
    with app.state.sessions() as session:
        for tmdb_id in list(NAMED)[1:]:
            session.add(RequestCandidate(tmdb_id=tmdb_id, media_type="movie", title="F", status="rejected"))
        session.commit()
    ask_ai.run_choose(app.state)
    assert in_pool(app, people[0]) == {901}, "the owner turned the others down"
    looked = len(finder.sent)

    ask_ai.run_choose(app.state)
    assert len(finder.sent) == looked

    with app.state.sessions() as session:
        long_ago = (datetime.now(UTC) - timedelta(days=4)).isoformat()
        known = trailer_state.searched(session)
        aged = {row: dict.fromkeys(who, long_ago) for row, who in known.items()}
        trailer_state.update_in_transaction(session, searched=aged)
        session.commit()
    ask_ai.run_choose(app.state)
    assert len(finder.sent) == looked * 2


def test_new_words_drop_what_the_ai_found_and_have_it_look_again(app, people, finder):
    ask_ai.run_choose(app.state)
    finder.sent.clear()

    look_for(app, "Nothing scary.")
    assert in_pool(app, people[0]) == set()
    ask_ai.run_choose(app.state)

    assert len(finder.sent) == len(people)
    assert all("The owner says what to look for: Nothing scary." in sent for sent in finder.sent)


def test_deleting_the_row_drops_what_the_ai_found_and_that_it_looked(app, people, finder):
    ask_ai.run_choose(app.state)
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        assert trailer_state.searched(session).keys() == {str(row.id)}
        delete_row_in_session(session, row.id)
        session.commit()
        # A new row can be given the old one's number, and must not read as looked for already.
        assert trailer_state.searched(session) == {}
    assert in_pool(app, people[0]) == set()


@pytest.mark.parametrize("change", ["words", "source", "off"])
def test_what_it_finds_for_a_row_that_changed_meanwhile_is_not_kept(app, people, finder, change):
    def meanwhile() -> None:
        if change == "words":
            look_for(app, "Nothing scary.")
        elif change == "source":
            take_from(app, "rows")
        else:
            with app.state.sessions() as session:
                session.query(Collection).filter(Collection.trailer_row).update({"enabled": False})
                session.commit()

    finder.while_finding = meanwhile
    ask_ai.run_choose(app.state)

    assert len(finder.sent) == 1, "nobody else is looked for by the old settings"
    assert [in_pool(app, user_id) for user_id in people] == [set()] * len(people)


def test_they_are_not_offered_what_they_were_shown_lately(app, people, finder):
    with app.state.sessions() as session:
        session.add(PickOffer(user_id=people[0], tmdb_id=901, media="movie", title="Heat", year=1995, channel="email"))
        session.commit()

    ask_ai.run_choose(app.state)

    assert in_pool(app, people[0]) == FOUND - {901}
    assert in_pool(app, people[1]) == FOUND
    assert sum("Heat (1995)" in sent for sent in finder.sent) == 1


def test_a_title_the_download_apps_have_or_in_a_language_the_owner_left_out_is_not_kept(
    app, people, finder, monkeypatch
):
    monkeypatch.setattr(
        offering, "drop_what_apps_have", lambda _cfg, _tmdb, titles, _apps: [t for t in titles if t.tmdb_id != 901]
    )
    ask_ai.run_choose(app.state)
    assert in_pool(app, people[0]) == FOUND - {901}

    _cfg, tmdb = app.state.run_service.build_requests_context()
    japanese = RequestConfig(language_mode="only", preferred_languages=("ja",))
    app.state.run_service.build_requests_context = lambda: (japanese, tmdb)
    look_for(app, "Anything.")
    assert ask_ai.run_choose(app.state)["detail"].startswith("The AI found no titles")
    assert in_pool(app, people[0]) == set()
    assert "one of these can be used: ja." in finder.sent[-1]


def test_the_ai_is_told_why_each_title_was_turned_down(app, people, finder, monkeypatch):
    monkeypatch.setattr(
        offering, "drop_what_apps_have", lambda _cfg, _tmdb, titles, _apps: [t for t in titles if t.tmdb_id != 902]
    )
    _cfg, tmdb = app.state.run_service.build_requests_context()
    found = tmdb.search_all
    tmdb.search_all = lambda name, media: [
        hit | ({"original_language": "ja"} if hit["id"] == 904 else {}) for hit in found(name, media)
    ]
    english = RequestConfig(language_mode="only", preferred_languages=("en",))
    app.state.run_service.build_requests_context = lambda: (english, tmdb)
    with app.state.sessions() as session:
        session.add(PickOffer(user_id=people[0], tmdb_id=901, media="movie", title="Heat", year=1995, channel="email"))
        session.commit()

    ask_ai.run_choose(app.state)

    # Nothing more exact than that: the reason can be what someone else here watched or asked for.
    refused = [said.splitlines()[1:-1] for said in finder.told]
    assert refused[0] == ["Can't be offered: Heat; Ran.", "In another language: Tampopo."]
    assert refused[1] == ["Can't be offered: Ran.", "In another language: Tampopo."]


def test_when_tmdb_stops_answering_nobody_else_is_looked_for_and_all_are_tried_again_next_time(app, people, finder):
    _cfg, tmdb = app.state.run_service.build_requests_context()
    found, asked = tmdb.search_all, []

    def down(name, _media):
        asked.append(name)
        raise RuntimeError("no answer")

    tmdb.search_all = down
    assert ask_ai.run_choose(app.state)["detail"].startswith("The AI found no titles (TMDB didn't answer)")
    assert (len(finder.sent), len(asked)) == (2, breaker.TRIP_AFTER)

    tmdb.search_all = found
    ask_ai.run_choose(app.state)
    assert [in_pool(app, user_id) for user_id in people] == [FOUND] * len(people)


def test_an_owner_who_takes_no_language_at_all_costs_no_search(app, people, finder):
    _cfg, tmdb = app.state.run_service.build_requests_context()
    none = RequestConfig(language_mode="only", preferred_languages=())
    app.state.run_service.build_requests_context = lambda: (none, tmdb)

    ask_ai.run_choose(app.state)

    assert finder.sent == []


def test_an_ai_that_does_not_answer_is_not_asked_for_everyone_and_is_asked_again_next_time(
    app, people, finder, monkeypatch
):
    monkeypatch.setattr(breaker, "TRIP_AFTER", 2)
    finder.breaks = True
    assert ask_ai.run_choose(app.state)["detail"].startswith("The AI found no titles")
    assert len(finder.sent) == 2 < len(people)
    assert [kind for kind, _payload in queued(app)] == ["trailers.prepare"]

    finder.breaks = False
    ask_ai.run_choose(app.state)
    assert in_pool(app, people[0]) == FOUND


def test_an_ai_that_reports_no_tokens_has_still_answered(app, people, finder, monkeypatch):
    monkeypatch.setattr(breaker, "TRIP_AFTER", 1)
    finder.tokens = 0

    ask_ai.run_choose(app.state)

    assert [in_pool(app, user_id) for user_id in people] == [FOUND] * len(people)
    with app.state.sessions() as session:
        [who] = trailer_state.searched(session).values()
    assert set(who) == {str(user_id) for user_id in people}


def test_nobody_can_change_the_row_between_the_last_check_and_the_save(app, people, finder, monkeypatch):
    could_write = []

    def try_to_write() -> bool:
        file = app.state.sessions.kw["bind"].url.database
        with closing(sqlite3.connect(file, timeout=0)) as conn:
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                return False
        return True

    for job in (find, ask_ai):

        def checked(*args, check=job.still_theirs) -> bool:
            still = check(*args)
            could_write.append(try_to_write())
            return still

        monkeypatch.setattr(job, "still_theirs", checked)

    ask_ai.run_choose(app.state)

    before_the_ai, before_the_save = True, False
    assert could_write == [before_the_ai, before_the_save] * (2 * len(people))


def test_finds_in_a_language_the_owner_no_longer_takes_are_dropped_and_looked_for_again(app, people, finder):
    add_titles(app, people[0], 11)
    ask_ai.run_choose(app.state)
    finder.sent.clear()
    _cfg, tmdb = app.state.run_service.build_requests_context()
    french = RequestConfig(language_mode="only", preferred_languages=("fr",))
    app.state.run_service.build_requests_context = lambda: (french, tmdb)
    with app.state.sessions() as session:
        trailer_state.update_in_transaction(session, searched={})
        session.commit()

    ask_ai.run_choose(app.state)

    assert in_pool(app, people[0]) == {11}, "a run judges its own titles"
    assert in_pool(app, people[1]) == set()
    assert len(finder.sent) == len(people)


def test_someone_whose_history_cannot_be_read_does_not_stop_the_others(app, people, finder):
    def unreadable(session, user_id: int) -> UserProfile:
        if user_id == people[0]:
            raise RuntimeError("Plex did not answer")
        return profile(session, user_id)

    app.state.run_service.profile_with_history = unreadable
    ask_ai.run_choose(app.state)

    assert in_pool(app, people[0]) == set()
    assert in_pool(app, people[1]) == FOUND


def test_a_title_their_rows_found_is_not_a_new_one(app, people, finder):
    row_holds(app, 4)
    for user_id in people:
        add_titles(app, user_id, 901)
    take_from(app, "both")

    detail = ask_ai.run_choose(app.state)["detail"]

    assert detail.startswith(f"The AI found {3 * len(people)} titles for {len(people)} people")


def test_a_title_found_for_one_row_stays_that_rows(app, people, finder):
    with app.state.sessions() as session:
        other = Collection(slug="other", name="Other", media="both", trailer_row=True, titles_from="ai", enabled=False)
        pick = {"tmdb_id": 901, "media": "movie", "title": "Heat", "votes": 900, "ai_found_at": datetime.now(UTC)}
        session.add_all([other, MissingPick(user_id=people[0], ai_row_slug="other", **pick)])
        session.commit()

    ask_ai.run_choose(app.state)

    with app.state.sessions() as session:
        theirs = session.query(MissingPick.tmdb_id, MissingPick.ai_row_slug).filter_by(user_id=people[0])
        mine = trailer_rows(session)[0].slug
        assert dict(theirs.all()) == {901: "other", 902: mine, 903: mine, 904: mine}
    assert in_pool(app, people[1]) == FOUND


def test_the_search_stops_when_its_time_is_up(app, people, finder, monkeypatch):
    monkeypatch.setattr(find, "FIND_FOR_S", 15.0)
    ask_ai.run_choose(app.state)
    assert len(finder.sent) == 1


def test_an_ai_that_cannot_look_things_up_still_chooses_from_what_there_is(app, people, finder):
    finder.supports_tools = False
    for user_id in people:
        add_titles(app, user_id, 11, 12, 13)
    take_from(app, "both")

    detail = ask_ai.run_choose(app.state)["detail"]

    assert detail == (
        f"This AI can't look things up, so it didn't look for titles. The AI chose titles for {len(people)} people"
    )


def test_with_no_library_read_yet_the_ai_does_not_look(app, people, finder):
    app.state.run_service.library_table = None
    detail = ask_ai.run_choose(app.state)["detail"]
    assert detail == "Shortlist hasn't read your libraries yet, so the AI didn't look for titles"
    assert finder.sent == []


def test_someone_with_films_and_no_shows_is_looked_for_and_only_for_shows(app, people, finder):
    for user_id in people:
        add_titles(app, user_id, 11, 12)
    for user_id in people[1:]:
        add_titles(app, user_id, 21, media="show")
    take_from(app, "both")

    ask_ai.run_choose(app.state)

    assert finder.kinds == [["show"]]


@pytest.mark.parametrize("year", [THIS_YEAR, CUT, None], ids=["this year", "the first new year", "no year"])
def test_with_a_row_that_prefers_newer_titles_someone_with_only_old_ones_is_looked_for(app, people, finder, year):
    app.set("recommendations.recency", NEWER)
    old, *rest = people
    for user_id in people:
        theirs = 1995 if user_id == old else year
        add_titles(app, user_id, 11, 12, year=theirs)
        add_titles(app, user_id, 21, 22, media="show", year=theirs)
    take_from(app, "both")

    ask_ai.run_choose(app.state)

    [sent] = finder.sent
    assert f"Only titles released in {CUT} or later fit this row." in sent
    assert "Strongly prefer newer titles" in sent
    assert not in_pool(app, old) & FOUND, "the AI named films from 1995"
    assert all(not in_pool(app, user_id) & FOUND for user_id in rest)


def test_someone_with_no_titles_at_all_is_searched_for_with_no_year_limit(app, people, finder):
    app.set("recommendations.recency", NEWER)

    ask_ai.run_choose(app.state)

    assert len(finder.sent) == len(people)
    assert not any("or later fit this row" in sent for sent in finder.sent)
    assert all("Strongly prefer newer titles" in sent for sent in finder.sent)
    assert [in_pool(app, user_id) for user_id in people] == [FOUND] * len(people)


def test_a_row_that_takes_nothing_new_enough_looks_only_for_whoever_has_too_few(app, people, finder):
    app.set("recommendations.recency", NEWER)
    with app.state.sessions() as session:
        trailer_rows(session)[0].max_year = CUT - 1
        session.commit()
    for user_id in people:
        add_titles(app, user_id, 11, year=1995)
        add_titles(app, user_id, 21, media="show", year=1995)
    take_from(app, "both")

    ask_ai.run_choose(app.state)

    assert finder.sent == []


def picked_before_the_ai_looked(app, finder, user_id: int, *shows: int) -> None:
    """The AI picked two of their shows for their row, which is full, and they have no films."""
    for place, tmdb_id in enumerate(shows):
        add_titles(app, user_id, tmdb_id, media="show", score=100.0 - place)
    take_from(app, "both")
    finder.supports_tools = False
    ask_ai.run_choose(app.state)
    app.prepare()
    finder.supports_tools = True
    assert set(held_by(app, user_id)) == set(shows[-2:])


def test_their_row_is_picked_again_in_the_same_job_when_the_ai_finds_enough(app, people, finder):
    picked_before_the_ai_looked(app, finder, people[0], 21, 22, 23)
    _at, before = choice_of(app, people[0])

    ask_ai.run_choose(app.state)
    _at, after = choice_of(app, people[0])
    app.prepare()

    assert ["film"] in finder.kinds, "a show is left, so only films were short"
    assert {tmdb_id for _media, tmdb_id, _reason in before} == {21, 22, 23}
    assert FOUND & {tmdb_id for _media, tmdb_id, _reason in after}
    assert FOUND & set(held_by(app, people[0]))


def test_a_search_that_leaves_them_short_keeps_their_row_and_what_it_found(app, people, finder):
    picked_before_the_ai_looked(app, finder, people[0], 21, 22)
    with app.state.sessions() as session:  # their row has shown them both, so neither is left to offer
        for tmdb_id in (21, 22):
            session.add(PickOffer(user_id=people[0], tmdb_id=tmdb_id, media="show", title="F", channel=CHANNEL))
        session.commit()
    before = choice_of(app, people[0])

    ask_ai.run_choose(app.state)

    assert in_pool(app, people[0]) >= FOUND, "the AI named films only, and they have no show left"
    assert choice_of(app, people[0]) == before


def test_a_search_that_finds_nothing_leaves_what_the_ai_picked(app, people, finder):
    picked_before_the_ai_looked(app, finder, people[0], 21, 22, 23)
    before = choice_of(app, people[0])
    finder.names = []

    ask_ai.run_choose(app.state)

    assert finder.sent, "they were looked for"
    assert choice_of(app, people[0]) == before


def enough_new_titles(app, *user_ids: int) -> None:
    for user_id in user_ids:
        add_titles(app, user_id, 11, 12, year=THIS_YEAR)
        add_titles(app, user_id, 21, 22, media="show", year=THIS_YEAR)


def test_someone_short_of_one_kind_and_of_new_ones_of_the_other_is_searched_for_with_no_year_limit(app, people, finder):
    app.set("recommendations.recency", NEWER)
    mixed, *rest = people
    add_titles(app, mixed, 21, 22, media="show", year=1995)
    enough_new_titles(app, *rest)
    take_from(app, "both")

    ask_ai.run_choose(app.state)

    [sent] = finder.sent
    assert [sorted(kinds) for kinds in finder.kinds] == [["film", "show"]]
    assert "or later fit this row" not in sent
    assert in_pool(app, mixed) >= FOUND, "a film from 1995 fills what they have none of"


def test_someone_short_of_new_ones_of_one_kind_is_searched_for_new_ones_of_that_kind(app, people, finder):
    app.set("recommendations.recency", NEWER)
    old_shows, *rest = people
    add_titles(app, old_shows, 11, 12, year=THIS_YEAR)
    add_titles(app, old_shows, 21, 22, media="show", year=1995)
    enough_new_titles(app, *rest)
    take_from(app, "both")

    ask_ai.run_choose(app.state)

    [sent] = finder.sent
    assert finder.kinds == [["show"]]
    assert f"Only titles released in {CUT} or later fit this row." in sent


def test_of_two_with_none_of_what_is_short_whoever_has_fewer_titles_is_looked_for_first(app, people, finder):
    for user_id in people[:-1]:
        add_titles(app, user_id, 11, 12)
    take_from(app, "both")
    finder.while_finding = lambda: setattr(app.state, "shutting_down", True)

    with pytest.raises(JobPostponed):
        ask_ai.run_choose(app.state)

    assert [user_id for user_id in people if in_pool(app, user_id) & FOUND] == [people[-1]]
