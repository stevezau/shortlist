"""Which titles a Titles to ask for row holds: its lean on release date, and the titles waiting on the Requests page."""

from __future__ import annotations

import errno
from datetime import UTC, datetime, timedelta

import pytest

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import MediaType, RequestConfig
from shortlist.server.db.models import MissingPick, PickOffer, RequestCandidate, TrailerFile, TrailerPick, User
from shortlist.server.services.jobs import JobPostponed
from shortlist.server.services.requests import offering
from shortlist.server.services.trailers import choose, files, ledger, prepare
from shortlist.server.services.trailers.state import Outcome
from tests.integration.trailers.prepare_support import FILMS, TV, trailer_rows

NEW_YEAR = datetime.now(UTC).year
OLD, MIDDLE, NEW = 11, 12, 13
LIBRARIES = {MediaType.MOVIE: str(FILMS), MediaType.SHOW: str(TV)}


@pytest.fixture
def people(app) -> list[int]:
    """Everyone's id. Each wants an old, a middling and a new film, the older the better its score."""
    app.set("recommendations.recency", 0.0)
    with app.state.sessions() as session:
        session.query(MissingPick).delete()
        everyone = [user_id for (user_id,) in session.query(User.id).order_by(User.id)]
        for user_id in everyone:
            want(session, user_id, OLD, year=1986, score=12.0)
            want(session, user_id, MIDDLE, year=NEW_YEAR - 8, score=11.0)
            want(session, user_id, NEW, year=NEW_YEAR, score=10.0)
        session.commit()
    size(app, 1)
    return everyone


def want(
    session, user_id: int, tmdb_id: int, *, year: int, score: float, media: str = "movie", rating: float = 7.0
) -> None:
    session.add(
        MissingPick(
            user_id=user_id,
            tmdb_id=tmdb_id,
            media=media,
            title=f"Title {tmdb_id}",
            year=year,
            votes=900,
            score=score,
            rating=rating,
        )
    )


def size(app, titles: int, **changes) -> None:
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        for field, value in {"size": titles, **changes}.items():
            setattr(row, field, value)
        session.commit()


def waits(app, tmdb_id: int, status: str = "pending", media: str = "movie") -> None:
    with app.state.sessions() as session:
        session.add(RequestCandidate(tmdb_id=tmdb_id, media_type=media, title=f"Title {tmdb_id}", status=status))
        session.commit()


def offered(app, user_id: int, tmdb_id: int, *, days_ago: int) -> None:
    at = datetime.now(UTC) - timedelta(days=days_ago)
    with app.state.sessions() as session:
        session.add(PickOffer(user_id=user_id, tmdb_id=tmdb_id, media="movie", channel="trailer", offered_at=at))
        session.commit()


def choose_titles(app, *, safe_mode: bool = False, tv: bool = True, unusable: tuple[int, ...] = ()) -> set[int]:
    """One pass, with the TV library ready for clips or not. Every title gets its clip, apart from the ``unusable``.

    Returns the titles that need one.
    """
    libraries = {media: key for media, key in LIBRARIES.items() if tv or media is MediaType.MOVIE}
    held = choose.choose(app.state, app.context(), libraries, set(), Outcome(dry_run=safe_mode))
    if not safe_mode:
        with app.state.sessions() as session:
            session.query(TrailerFile).filter(TrailerFile.tmdb_id.in_([tmdb_id for _media, tmdb_id in held])).delete()
            for media, tmdb_id in held:
                state = "later" if tmdb_id in unusable else "ready"
                clip = TrailerFile(tmdb_id=tmdb_id, media=media, section_key="1", folder=str(tmdb_id), state=state)
                clip.rating_key = tmdb_id
                session.add(clip)
            session.commit()
        choose.let_go(app.state, dry_run=False)
    return {tmdb_id for _media, tmdb_id in held}


def a_day_passes(app) -> None:
    """Long enough for a title whose clip could not be used to be tried again."""
    with app.state.sessions() as session:
        session.query(TrailerFile).update({"last_used_at": datetime.now(UTC) - timedelta(days=2)})
        session.commit()


def shown_to(app, user_id: int) -> list[int]:
    """The titles a run would put in this person's row."""
    with app.state.sessions() as session:
        return [title.tmdb_id for title in ledger.load(session).get(session.get(User, user_id).plex_account_id, [])]


def _disk_full(*_args, **_kwargs):
    raise OSError(errno.ENOSPC, "No space left on device")


def held_by(app, user_id: int) -> list[int]:
    with app.state.sessions() as session:
        picks = session.query(TrailerPick.tmdb_id).filter_by(user_id=user_id).order_by(TrailerPick.id)
        return [tmdb_id for (tmdb_id,) in picks]


@pytest.mark.parametrize(
    ("server", "own", "first"),
    [(0.0, None, OLD), (1.0, None, NEW), (1.0, 0.0, OLD), (0.0, 1.0, NEW), (1.0, -1.0, OLD)],
    ids=["age ignored", "server's lean", "row ignores age", "row leans newer", "row leans older"],
)
def test_the_rows_lean_on_release_date_or_else_the_servers_decides_who_gets_what(app, people, server, own, first):
    app.set("recommendations.recency", server)
    size(app, 1, recency=own)

    choose_titles(app)

    assert [held_by(app, user_id) for user_id in people] == [[first]] * len(people)


@pytest.mark.parametrize("where", ["server", "row"])
def test_a_changed_lean_chooses_again_and_keeps_what_is_still_among_the_best(app, people, where):
    size(app, 2)
    choose_titles(app)
    assert held_by(app, people[0]) == [OLD, MIDDLE]
    for tmdb_id in (OLD, MIDDLE):
        offered(app, people[0], tmdb_id, days_ago=3)

    if where == "server":
        app.set("recommendations.recency", 1.0)
    else:
        size(app, 2, recency=1.0)
    choose_titles(app)

    assert held_by(app, people[0]) == [MIDDLE, NEW]


def test_a_title_they_hold_stays_when_there_are_too_few_better_ones(app, people):
    size(app, 3)
    choose_titles(app)
    with app.state.sessions() as session:
        session.query(MissingPick).filter(MissingPick.tmdb_id != NEW).delete()
        session.commit()

    app.set("recommendations.recency", 1.0)
    choose_titles(app)

    assert set(held_by(app, people[0])) == {OLD, MIDDLE, NEW}


def test_while_the_lean_stays_the_same_a_better_title_waits_for_a_free_place(app, people):
    choose_titles(app)
    with app.state.sessions() as session:
        want(session, people[0], 14, year=1986, score=99.0)
        session.commit()

    choose_titles(app)

    assert held_by(app, people[0]) == [OLD]


def rated(app, tmdb_id: int, rating: float) -> None:
    with app.state.sessions() as session:
        session.query(MissingPick).filter_by(tmdb_id=tmdb_id).update({"rating": rating})
        session.commit()


@pytest.mark.parametrize(
    ("limits", "left"),
    [
        ({"min_year": NEW_YEAR - 10}, [MIDDLE, NEW]),
        ({"max_year": NEW_YEAR - 1}, [OLD, MIDDLE]),
        ({"min_rating": 7.0}, [OLD, NEW]),
    ],
    ids=["from a year", "up to a year", "rated"],
)
def test_a_title_outside_the_rows_new_limits_leaves_and_one_inside_them_takes_its_place(app, people, limits, left):
    rated(app, MIDDLE, 6.0)
    size(app, 2)
    choose_titles(app)
    assert held_by(app, people[0]) == [OLD, MIDDLE]

    size(app, 2, **limits)
    choose_titles(app)

    assert [sorted(held_by(app, user_id)) for user_id in people] == [left] * len(people)


def test_nothing_outside_the_limits_fills_a_place_that_stays_empty(app, people):
    size(app, 3, min_year=NEW_YEAR)
    waits(app, OLD)

    choose_titles(app)

    assert held_by(app, people[0]) == [NEW]


def test_safe_mode_leaves_a_title_outside_the_limits_where_it_is(app, people):
    choose_titles(app)
    size(app, 1, min_year=NEW_YEAR)

    choose_titles(app, safe_mode=True)

    assert held_by(app, people[0]) == [OLD]


def test_a_changed_lean_waits_while_no_library_can_take_clips(app, people):
    choose_titles(app)
    app.set("recommendations.recency", 1.0)

    choose.choose(app.state, app.context(), {}, set(), Outcome(dry_run=False))
    assert held_by(app, people[0]) == [OLD]
    choose_titles(app)

    assert held_by(app, people[0]) == [NEW]


def test_a_person_whose_libraries_could_not_be_read_is_chosen_for_again_next_time_and_nobody_else(
    app, people, monkeypatch
):
    choose_titles(app)
    app.set("recommendations.recency", 1.0)
    read = choose.library_keys
    monkeypatch.setattr(choose, "library_keys", lambda ctx, user: None if user.id == people[0] else read(ctx, user))
    choose_titles(app)
    assert [held_by(app, user_id) for user_id in people[:2]] == [[OLD], [NEW]]
    with app.state.sessions() as session:
        want(session, people[1], 14, year=NEW_YEAR, score=99.0)
        session.commit()

    monkeypatch.setattr(choose, "library_keys", read)
    choose_titles(app)

    assert [held_by(app, user_id) for user_id in people[:2]] == [[NEW], [NEW]]


def test_while_the_tv_library_is_out_of_reach_nobodys_shows_make_room(app, people):
    with app.state.sessions() as session:
        want(session, people[0], 31, year=1986, score=99.0, media="show")
        session.commit()
    choose_titles(app)
    assert held_by(app, people[0]) == [31]

    app.set("recommendations.recency", 1.0)
    waits(app, MIDDLE)
    choose_titles(app, tv=False)
    assert held_by(app, people[0]) == [31]
    choose_titles(app)

    assert held_by(app, people[0]) == [MIDDLE]


def test_someone_who_holds_a_show_is_chosen_for_again_once_the_tv_library_is_back(app, people):
    with app.state.sessions() as session:
        want(session, people[0], 31, year=1986, score=99.0, media="show")
        session.commit()
    choose_titles(app)
    app.set("recommendations.recency", 1.0)
    choose_titles(app, tv=False)
    assert held_by(app, people[0]) == [31]

    choose_titles(app)

    assert held_by(app, people[0]) == [NEW]


def test_a_changed_lean_still_reaches_those_who_hold_nothing_from_a_library_that_is_gone(app, people):
    choose_titles(app)
    app.set("recommendations.recency", 1.0)

    choose_titles(app, tv=False)

    assert held_by(app, people[0]) == [NEW]


def test_safe_mode_says_what_a_changed_lean_would_choose_and_changes_nothing(app, people):
    choose_titles(app)
    app.set("recommendations.recency", 1.0)

    assert choose_titles(app, safe_mode=True) == {OLD, NEW}
    assert held_by(app, people[0]) == [OLD]
    choose_titles(app)

    assert held_by(app, people[0]) == [NEW]


@pytest.mark.parametrize(
    ("owner", "method", "broken"),
    [(files, "write", _disk_full), (PlexClient, "scan_folder", lambda *_: None)],
    ids=["disk full", "Plex lists nothing"],
)
def test_everyone_keeps_their_row_until_the_better_titles_have_clips(app, people, monkeypatch, owner, method, broken):
    app.prepare()
    assert [shown_to(app, user_id) for user_id in people] == [[OLD]] * len(people)

    app.set("recommendations.recency", 1.0)
    with monkeypatch.context() as patched:
        patched.setattr(owner, method, broken)
        app.prepare()
        assert [shown_to(app, user_id) for user_id in people] == [[OLD]] * len(people)
        a_day_passes(app)
        app.prepare()
    assert [shown_to(app, user_id) for user_id in people] == [[OLD]] * len(people)

    a_day_passes(app)
    app.prepare()

    assert [shown_to(app, user_id) for user_id in people] == [[NEW]] * len(people)
    assert [held_by(app, user_id) for user_id in people] == [[NEW]] * len(people)


def test_the_old_titles_go_when_a_later_pass_finds_the_clips_plex_was_slow_to_list(app, people, monkeypatch):
    app.prepare()
    app.set("recommendations.recency", 1.0)
    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "scan_folder", lambda *_: None)
        patched.setattr(prepare, "_COLLECT_FOR_S", 0.0)
        with pytest.raises(JobPostponed):
            app.prepare()
    assert shown_to(app, people[0]) == [OLD]

    app.prepare()

    assert shown_to(app, people[0]) == [NEW]


def test_in_safe_mode_a_later_pass_takes_no_title_away(app, people, monkeypatch):
    app.prepare()
    app.set("recommendations.recency", 1.0)
    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "scan_folder", lambda *_: None)
        patched.setattr(prepare, "_COLLECT_FOR_S", 0.0)
        with pytest.raises(JobPostponed):
            app.prepare()
    with app.state.sessions() as session:
        session.query(TrailerFile).update({"state": "ready", "rating_key": TrailerFile.id + 90_000})
        session.commit()

    app.safe_mode = True
    app.prepare()

    assert held_by(app, people[0]) == [OLD, NEW]


def test_two_changes_before_any_new_clip_is_ready_leave_the_row_as_it_was(app, people):
    choose_titles(app)
    for lean in (1.0, 0.05):
        app.set("recommendations.recency", lean)
        choose.choose(app.state, app.context(), LIBRARIES, set(), Outcome(dry_run=False))
        choose.let_go(app.state, dry_run=False)
        assert shown_to(app, people[0]) == [OLD]

    choose_titles(app)

    assert shown_to(app, people[0]) == [MIDDLE]


def test_a_title_on_its_way_out_is_held_until_plex_has_listed_its_clip(app, people):
    choose_titles(app)
    app.set("recommendations.recency", 1.0)
    choose.choose(app.state, app.context(), LIBRARIES, set(), Outcome(dry_run=False))
    with app.state.sessions() as session:
        session.add(TrailerFile(tmdb_id=NEW, media="movie", section_key="1", folder="new", state="new"))
        session.commit()

    app.set("recommendations.recency", 0.05)
    choose.choose(app.state, app.context(), LIBRARIES, set(), Outcome(dry_run=False))
    choose.let_go(app.state, dry_run=False)
    assert held_by(app, people[0]) == [OLD, NEW, MIDDLE]
    choose_titles(app)

    assert held_by(app, people[0]) == [MIDDLE]


def test_a_pass_that_stops_part_way_leaves_nobody_a_title_too_many(app, people, monkeypatch):
    size(app, 2)
    choose_titles(app)
    waits(app, NEW)
    real, asked = choose.offers_for, []

    def stops_at_the_second(session, user, *args, **kwargs):
        asked.append(user.id)
        if len(asked) == 2:
            raise RuntimeError("stopped")
        return real(session, user, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(choose, "offers_for", stops_at_the_second)
        with pytest.raises(RuntimeError, match="stopped"):
            choose_titles(app)

    choose_titles(app)

    assert [held_by(app, user_id) for user_id in people] == [[MIDDLE, NEW]] * len(people)


def test_as_many_old_titles_go_as_new_ones_have_a_clip(app, people):
    size(app, 2)
    choose_titles(app)
    with app.state.sessions() as session:
        want(session, people[0], 14, year=NEW_YEAR, score=12.0)
        session.commit()

    app.set("recommendations.recency", 1.0)
    choose_titles(app, unusable=(14,))
    assert shown_to(app, people[0]) == [MIDDLE, NEW]
    a_day_passes(app)
    choose_titles(app)

    assert shown_to(app, people[0]) == [14, NEW]


def test_a_waiting_title_whose_clip_keeps_failing_makes_one_title_go_at_most(app, people):
    choose_titles(app)
    waits(app, NEW)
    choose_titles(app, unusable=(NEW,))
    assert shown_to(app, people[0]) == [OLD]
    choose_titles(app)
    assert shown_to(app, people[0]) == [MIDDLE]

    for _ in range(3):
        a_day_passes(app)
        with app.state.sessions() as session:
            session.query(TrailerFile).filter_by(tmdb_id=NEW).update({"state": "later"})
            session.commit()
        choose_titles(app, unusable=(NEW,))

    assert shown_to(app, people[0]) == [MIDDLE]


def test_a_title_waiting_on_the_requests_page_goes_first_for_the_people_whose_rows_wanted_it(app, people):
    waits(app, 21)
    with app.state.sessions() as session:
        want(session, people[0], 21, year=1950, score=0.1)
        session.commit()

    choose_titles(app)

    assert held_by(app, people[0]) == [21]
    assert held_by(app, people[1]) == [OLD]


def test_a_waiting_title_takes_the_place_of_the_one_held_longest(app, people):
    size(app, 2)
    choose_titles(app)

    waits(app, NEW)
    choose_titles(app)
    assert held_by(app, people[0]) == [MIDDLE, NEW]
    choose_titles(app)

    assert held_by(app, people[0]) == [MIDDLE, NEW]


def test_waiting_shows_leave_the_places_to_films_for_someone_who_can_only_open_films(app, people):
    for tmdb_id in (31, 32):
        waits(app, tmdb_id, media="show")
        with app.state.sessions() as session:
            want(session, people[0], tmdb_id, year=NEW_YEAR, score=1.0, media="show")
            session.commit()

    choose_titles(app, tv=False)

    assert held_by(app, people[0]) == [OLD]


def test_a_waiting_title_the_download_app_has_is_asked_about_once_a_pass(app, people, monkeypatch):
    choose_titles(app)
    waits(app, NEW)
    asked = []

    def all_but_the_new_one(_cfg, _tmdb, titles, _apps):
        asked.append(len(titles))
        return [title for title in titles if title.tmdb_id != NEW]

    monkeypatch.setattr(offering, "drop_what_apps_have", all_but_the_new_one)
    app.state.run_service.build_requests_context = lambda: (RequestConfig(), None)

    choose_titles(app)

    assert len(asked) == 1
    assert [held_by(app, user_id) for user_id in people] == [[OLD]] * len(people)


def test_a_waiting_title_there_was_no_room_to_ask_about_is_still_asked_about_for_the_next_person(app, people):
    choose_titles(app)
    for tmdb_id in (21, 22, 23):
        waits(app, tmdb_id)
        with app.state.sessions() as session:
            want(session, people[0], tmdb_id, year=NEW_YEAR, score=100.0 - tmdb_id)
            session.commit()
    with app.state.sessions() as session:
        want(session, people[1], 23, year=NEW_YEAR, score=1.0)
        session.commit()

    choose_titles(app)

    assert [held_by(app, user_id) for user_id in people[:2]] == [[21], [23]]


def test_a_row_full_of_waiting_titles_keeps_them_and_asks_no_download_app(app, people, monkeypatch):
    waits(app, OLD)
    choose_titles(app)

    waits(app, NEW)
    monkeypatch.setattr(offering, "drop_what_apps_have", lambda *_: pytest.fail("a download app was asked"))
    app.state.run_service.build_requests_context = lambda: (RequestConfig(), None)
    choose_titles(app)

    assert held_by(app, people[0]) == [OLD]


@pytest.mark.parametrize("status", ["sent", "rejected"])
def test_a_title_the_owner_decided_on_takes_no_place(app, people, status):
    choose_titles(app)
    waits(app, NEW, status)

    choose_titles(app)

    assert held_by(app, people[0]) == [OLD]


def test_a_waiting_title_they_were_offered_lately_does_not_come_back(app, people):
    choose_titles(app)
    waits(app, NEW)
    offered(app, people[0], NEW, days_ago=20)

    choose_titles(app)

    assert held_by(app, people[0]) == [OLD]
    assert held_by(app, people[1]) == [NEW]


def wants_shows(app, user_id: int, *tmdb_ids: int) -> None:
    """Shows that suit this person less than every film they want."""
    with app.state.sessions() as session:
        for tmdb_id in tmdb_ids:
            want(session, user_id, tmdb_id, year=NEW_YEAR, score=1.0, media="show")
        session.commit()


def wants_films(app, user_id: int, count: int) -> None:
    with app.state.sessions() as session:
        for n in range(count):
            want(session, user_id, 100 + n, year=1986, score=50.0 - n)
        session.commit()


@pytest.mark.parametrize(
    ("fewest", "held"), [(None, [100, 101, 102, 103]), (2, [100, 101, 31, 32])], ids=["off", "two of each"]
)
def test_each_library_gets_its_fewest_titles_before_the_best_of_either_fill_the_rest(app, people, fewest, held):
    size(app, 4, min_titles=fewest)
    wants_films(app, people[0], 5)
    wants_shows(app, people[0], 31, 32, 33)

    choose_titles(app)

    assert sorted(held_by(app, people[0])) == sorted(held)


def test_shows_ranked_behind_more_films_than_are_looked_through_still_get_their_places(app, people):
    size(app, 4, min_titles=2)
    wants_films(app, people[0], 40)
    wants_shows(app, people[0], 31, 32)

    choose_titles(app)

    assert sorted(held_by(app, people[0])) == [31, 32, 100, 101]


def test_in_a_full_row_the_films_held_longest_make_room_for_the_shows_it_is_short_of_once(app, people):
    size(app, 4, min_titles=2)
    wants_films(app, people[0], 6)
    choose_titles(app)
    assert held_by(app, people[0]) == [100, 101, 102, 103]
    wants_shows(app, people[0], 31, 32, 33)

    choose_titles(app)
    assert held_by(app, people[0]) == [102, 103, 31, 32]
    choose_titles(app)

    assert held_by(app, people[0]) == [102, 103, 31, 32]


def test_films_keep_their_places_until_the_shows_have_clips(app, people):
    size(app, 4, min_titles=2)
    wants_films(app, people[0], 4)
    choose_titles(app)
    wants_shows(app, people[0], 31, 32)

    choose_titles(app, unusable=(31, 32))

    assert shown_to(app, people[0]) == [100, 101, 102, 103]


def test_shows_take_no_place_when_there_are_too_few_for_the_row_to_show_there(app, people):
    size(app, 4, min_titles=2)
    wants_films(app, people[0], 4)
    wants_shows(app, people[0], 31)

    choose_titles(app)

    assert held_by(app, people[0]) == [100, 101, 102, 103]


@pytest.mark.parametrize(("titles", "tv"), [(3, True), (4, False)], ids=["too small for both", "only films"])
def test_a_row_that_cannot_hold_the_fewest_of_both_goes_by_the_best(app, people, titles, tv):
    size(app, titles, min_titles=2)
    wants_films(app, people[0], 4)
    wants_shows(app, people[0], 31, 32)

    choose_titles(app, tv=tv)

    assert held_by(app, people[0]) == [100, 101, 102, 103][:titles]


def test_a_row_chosen_again_still_holds_the_fewest_of_each(app, people):
    size(app, 4, min_titles=2)
    wants_films(app, people[0], 4)
    wants_shows(app, people[0], 31, 32)
    choose_titles(app)

    size(app, 4, min_titles=2, recency=-1.0)
    choose_titles(app)

    assert {31, 32} < set(held_by(app, people[0]))


def test_a_waiting_film_takes_a_films_place_when_the_shows_are_down_to_the_fewest(app, people):
    size(app, 4, min_titles=2)
    wants_shows(app, people[0], 31, 32)
    with app.state.sessions() as session:
        session.query(MissingPick).filter_by(user_id=people[0], media="movie").delete()
        session.commit()
    choose_titles(app)
    wants_films(app, people[0], 3)
    choose_titles(app)
    assert held_by(app, people[0]) == [31, 32, 100, 101]

    waits(app, 102)
    choose_titles(app)

    assert held_by(app, people[0]) == [31, 32, 101, 102]


def test_a_show_may_go_when_the_ones_waiting_for_the_owner_are_the_fewest_already(app, people):
    size(app, 4, min_titles=2)
    with app.state.sessions() as session:
        session.query(MissingPick).filter_by(user_id=people[0], media="movie").delete()
        session.commit()
    wants_shows(app, people[0], 31, 32, 33, 34)
    choose_titles(app)
    for tmdb_id in (33, 34):
        waits(app, tmdb_id, media="show")
    wants_films(app, people[0], 2)

    choose_titles(app)

    assert sorted(held_by(app, people[0])) == [33, 34, 100, 101]
