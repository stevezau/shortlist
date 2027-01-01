"""The titles people are shown in Plex and by email, listed on the Requests page as suggestions."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from shortlist.engine.clients.tmdb import CardText
from shortlist.engine.models import MediaType, RequestConfig
from shortlist.server.db.assistant_models import AssistantRequestDispatch
from shortlist.server.db.models import (
    Collection,
    MissingPick,
    PickOffer,
    RequestCandidate,
    TrailerFile,
    TrailerPick,
    User,
    WatchlistTitle,
)
from shortlist.server.services.requests import suggestions
from shortlist.server.settings_store import SettingsStore


class _Tmdb:
    def __init__(self) -> None:
        self.down = False
        self.asked: list[tuple[int, str]] = []
        self.meanwhile = lambda: None  # what somebody else does while TMDB answers

    def card_text(self, tmdb_id, media_type, language):
        self.asked.append((tmdb_id, language))
        self.meanwhile()
        if self.down:
            raise RuntimeError("no answer")
        return CardText(f"Titel {tmdb_id}", "Ein Film.", "/de.jpg")

    def details(self, tmdb_id, media_type):
        return {
            "title": f"Film {tmdb_id}",
            "release_date": "2001-01-01",
            "vote_average": 7.0,
            "vote_count": 500,
            "original_language": "sv",
            "imdb_id": "tt7",
        }


@pytest.fixture
def world(threaded_sessions, secrets, monkeypatch):
    """Alex and Sam, each with one row that holds clips, and a library that holds nothing."""
    sessions = threaded_sessions  # TMDB is asked from worker threads, where `meanwhile` writes
    with sessions() as session:
        for account, name in ((101, "alex"), (102, "sam")):
            session.add(User(plex_account_id=account, username=name, slug=name, enabled=True))
        session.add(Collection(slug="get_more", name="Get More", media="both", enabled=True, trailer_row=True))
        session.add(Collection(slug="thrillers", name="Thrillers", media="both", enabled=True))
        store = SettingsStore(session, secrets)
        store.set("requests.enabled", True)
        store.set("requests.watchlist_mode", "wait")
        session.commit()
    tmdb, owned, in_apps = _Tmdb(), set(), set()
    cfg = RequestConfig(enabled=True, display_language="de-DE")
    built = SimpleNamespace(cfg=cfg)
    state = SimpleNamespace(
        sessions=sessions,
        secrets=secrets,
        run_service=SimpleNamespace(
            build_requests_context=lambda: (built.cfg, tmdb), build_context=lambda **_: SimpleNamespace()
        ),
    )
    only_clips, excluded, put_right = set(), set(), []
    monkeypatch.setattr(suggestions, "owned_titles", lambda _state, keys, *, refresh: owned & set(keys))
    monkeypatch.setattr(suggestions, "confirm_owned", lambda _state, _ctx, titles: titles - only_clips)

    def drop_what_apps_have(_cfg, _tmdb, titles):
        for title in titles:
            title.excluded = title.tmdb_id in excluded
        # Overseerr reads a clip as the film until it is put right.
        return [t for t in titles if t.tmdb_id not in in_apps and (t.media_type.value, t.tmdb_id) in put_right]

    monkeypatch.setattr(suggestions, "drop_what_apps_have", drop_what_apps_have)
    monkeypatch.setattr(suggestions.overseerr, "put_right", lambda _state, only: put_right.extend(only))
    return SimpleNamespace(
        state=state,
        sessions=sessions,
        tmdb=tmdb,
        owned=owned,
        only_clips=only_clips,
        in_apps=in_apps,
        excluded=excluded,
        built=built,
    )


def put_in_row(world, name: str, tmdb_id: int = 7, *, clip: str = "ready", in_plex: int | None = 1) -> None:
    with world.sessions() as session:
        user = session.query(User).filter_by(username=name).one()
        row = session.query(Collection).filter_by(slug="get_more").one()
        session.add(TrailerPick(collection_id=row.id, user_id=user.id, tmdb_id=tmdb_id, media="movie"))
        if session.query(TrailerFile).filter_by(tmdb_id=tmdb_id).first() is None:
            place = {"section_key": "1", "folder": "f", "rating_key": in_plex}
            session.add(TrailerFile(tmdb_id=tmdb_id, media="movie", state=clip, **place))
        session.commit()


def email(world, name: str, tmdb_id: int = 7, *, days_ago: int = 1) -> None:
    with world.sessions() as session:
        user = session.query(User).filter_by(username=name).one()
        at = datetime.now(UTC) - timedelta(days=days_ago)
        session.add(PickOffer(user_id=user.id, tmdb_id=tmdb_id, media="movie", channel="email", offered_at=at))
        session.commit()


def found_by_run(world, name: str, tmdb_id: int = 7) -> None:
    with world.sessions() as session:
        user = session.query(User).filter_by(username=name).one()
        pick = {"title": "Film", "seed_title": f"{name}'s favourite", "row_slug": "thrillers"}
        session.add(MissingPick(user_id=user.id, tmdb_id=tmdb_id, media="movie", **pick))
        session.commit()


def add(world, *things) -> None:
    with world.sessions() as session:
        session.add_all(things)
        session.commit()


def change(world, model, **values) -> None:
    with world.sessions() as session:
        session.query(model).update(values)
        session.commit()


def listed(world) -> dict[int, RequestCandidate]:
    with world.sessions() as session:
        return {row.tmdb_id: row for row in session.query(RequestCandidate)}


def test_a_title_in_a_row_or_an_email_is_listed_with_who_is_shown_it(world):
    put_in_row(world, "alex")
    email(world, "sam")
    found_by_run(world, "sam")

    suggestions.sync(world.state)

    [row] = listed(world).values()
    assert (row.status, row.wanters, row.demand) == ("suggested", ["alex", "sam"], 2)
    assert [(why["user"], why["row"], why["seed"]) for why in row.why] == [
        ("alex", "Get More", ""),
        ("sam", "their email", "sam's favourite"),
    ]
    # Sent where the row that found it sends its titles.
    assert row.row_slug == "thrillers"


def test_a_title_only_the_ai_found_says_so(world):
    put_in_row(world, "alex")
    put_in_row(world, "sam")
    found_by_run(world, "sam")
    with world.sessions() as session:
        alex, sam = (session.query(User).filter_by(username=name).one() for name in ("alex", "sam"))
        found = {"title": "Film", "seed_title": "Ronin", "ai_row_slug": "get_more", "ai_found_at": datetime.now(UTC)}
        session.add(MissingPick(user_id=alex.id, tmdb_id=7, media="movie", **found))
        session.query(MissingPick).filter_by(user_id=sam.id).update({"ai_row_slug": "get_more"})
        session.commit()

    suggestions.sync(world.state)

    [row] = listed(world).values()
    assert [(why["user"], why["seed"], why["source"]) for why in row.why] == [
        ("alex", "Ronin", "ai"),
        ("sam", "sam's favourite", "suggested"),
    ]


def test_the_card_is_in_the_owners_language_with_the_facts_the_filters_use(world):
    put_in_row(world, "alex")

    suggestions.sync(world.state)

    [row] = listed(world).values()
    assert (row.title, row.overview, row.poster_path) == ("Titel 7", "Ein Film.", "/de.jpg")
    assert (row.year, row.rating, row.vote_count, row.language, row.imdb_id) == (2001, 7.0, 500, "sv", "tt7")
    assert world.tmdb.asked == [(7, "de-DE")]


def test_only_what_people_see_now_is_listed(world):
    put_in_row(world, "alex", 1, clip="failed")
    email(world, "alex", 2, days_ago=61)
    put_in_row(world, "alex", 3)
    world.owned.add(("movie", 3))
    put_in_row(world, "alex", 4)
    world.in_apps.add(4)
    put_in_row(world, "alex", 5)
    world.excluded.add(5)
    put_in_row(world, "alex", 6, in_plex=None)

    suggestions.sync(world.state)

    assert listed(world) == {}


def test_a_clip_the_library_copy_holds_is_not_the_title(world):
    put_in_row(world, "alex")
    world.owned.add(("movie", 7))
    world.only_clips.add(("movie", 7))

    suggestions.sync(world.state)

    assert set(listed(world)) == {7}


@pytest.mark.parametrize("status", ["pending", "sent", "rejected"])
def test_a_title_filed_during_the_lookups_keeps_its_place(world, status):
    put_in_row(world, "alex")
    filed = RequestCandidate(tmdb_id=7, media_type="movie", title="Film 7", status=status)
    world.tmdb.meanwhile = lambda: add(world, filed)

    suggestions.sync(world.state)

    assert listed(world)[7].status == status


def test_the_suggestions_stay_as_they_are_while_shortlist_is_paused(world):
    put_in_row(world, "alex")
    suggestions.sync(world.state)
    with world.sessions() as session:
        SettingsStore(session, world.state.secrets).set("paused_all", True)
    world.in_apps.add(7)  # Overseerr takes our clip for the film, and nothing puts it right during a pause

    suggestions.sync(world.state)

    assert set(listed(world)) == {7}


def test_nothing_is_suggested_when_watchlist_requests_go_off_during_the_lookups(world):
    put_in_row(world, "alex")

    def switch_off():
        with world.sessions() as session:
            SettingsStore(session, world.state.secrets).set("requests.watchlist_mode", "off")

    world.tmdb.meanwhile = switch_off

    suggestions.sync(world.state)

    assert world.tmdb.asked
    assert listed(world) == {}


def test_somebody_switched_off_during_the_lookups_is_not_written_down(world):
    put_in_row(world, "alex", 7)
    put_in_row(world, "alex", 8)
    email(world, "sam", 8)

    def switch_off():
        with world.sessions() as session:
            session.query(User).filter_by(username="alex").update({"enabled": False})
            session.commit()

    world.tmdb.meanwhile = switch_off

    suggestions.sync(world.state)

    assert {tmdb_id: row.wanters for tmdb_id, row in listed(world).items()} == {8: ["sam"]}


@pytest.mark.parametrize(
    ("model", "values"),
    [
        (TrailerPick, {"tmdb_id": 99}),
        (Collection, {"enabled": False}),
        (User, {"enabled": False}),
    ],
)
def test_a_suggestion_goes_once_nobody_is_shown_it(world, model, values):
    put_in_row(world, "alex")
    suggestions.sync(world.state)
    change(world, model, **values)

    suggestions.sync(world.state)

    assert listed(world) == {}


@pytest.mark.parametrize("setting", ["requests.enabled", "requests.watchlist_mode"])
def test_nothing_is_suggested_while_nobody_can_ask(world, setting):
    put_in_row(world, "alex")
    suggestions.sync(world.state)
    with world.sessions() as session:
        SettingsStore(session, world.state.secrets).set(setting, "off" if setting.endswith("mode") else False)
    if setting == "requests.enabled":
        world.built.cfg = None

    suggestions.sync(world.state)

    assert listed(world) == {}


def test_a_suggestion_nothing_changed_about_is_left_alone(world):
    put_in_row(world, "alex")
    suggestions.sync(world.state)
    before = listed(world)[7].updated_at
    world.tmdb.asked.clear()

    suggestions.sync(world.state)

    assert listed(world)[7].updated_at == before
    assert world.tmdb.asked == []


@pytest.mark.parametrize("status", ["pending", "sent", "rejected"])
def test_a_title_already_on_file_keeps_its_place(world, status):
    add(world, RequestCandidate(tmdb_id=7, media_type="movie", title="Film 7", status=status, wanters=["sam"]))
    put_in_row(world, "alex")

    suggestions.sync(world.state)

    [row] = listed(world).values()
    assert (row.status, row.wanters) == (status, ["sam"])


def test_a_suggestion_being_sent_stays_until_the_app_answers(world):
    put_in_row(world, "alex")
    suggestions.sync(world.state)
    title = {"title": {"tmdb_id": 7, "media_type": "movie"}}
    add(
        world,
        AssistantRequestDispatch(origin="manual", destination="d", request_body=title, status="external_started"),
    )
    change(world, TrailerPick, tmdb_id=99)

    suggestions.sync(world.state)

    assert listed(world)[7].status == "suggested"


def test_the_list_stays_as_it_is_when_the_libraries_cannot_be_read(world, monkeypatch):
    put_in_row(world, "alex")
    suggestions.sync(world.state)
    put_in_row(world, "sam", 8)
    monkeypatch.setattr(suggestions, "owned_titles", lambda _state, keys, *, refresh: None)

    suggestions.sync(world.state)

    assert set(listed(world)) == {7}


def test_a_title_tmdb_did_not_answer_for_is_added_the_next_time(world):
    put_in_row(world, "alex")
    world.tmdb.down = True
    suggestions.sync(world.state)
    assert listed(world) == {}

    world.tmdb.down = False
    suggestions.sync(world.state)

    assert set(listed(world)) == {7}


@pytest.mark.parametrize(("tagging", "tags"), [(True, ["alex"]), (False, [])])
def test_people_are_tagged_only_while_the_owner_has_that_on(world, tagging, tags):
    world.built.cfg = replace(world.built.cfg, auto_user_tag=tagging)
    put_in_row(world, "alex")

    suggestions.sync(world.state)

    assert listed(world)[7].tags == tags


@pytest.mark.parametrize(("mode", "waiting"), [("off", {1, 2}), ("wait", {1})])
def test_the_owner_is_told_about_what_people_asked_for_once_they_can_ask(world, mode, waiting):
    with world.sessions() as session:
        SettingsStore(session, world.state.secrets).set("requests.watchlist_mode", mode)
        alex = session.query(User).filter_by(username="alex").one()
        for tmdb_id, status in ((1, "pending"), (2, "pending"), (3, "suggested"), (4, "sent")):
            session.add(RequestCandidate(tmdb_id=tmdb_id, media_type="movie", title="Film", status=status))
        for tmdb_id in (1, 3, 4):
            session.add(WatchlistTitle(user_id=alex.id, tmdb_id=tmdb_id, media="movie"))
        session.commit()

        told = session.query(RequestCandidate).filter(suggestions.needs_the_owner(session))

        assert {row.tmdb_id for row in told} == waiting


def test_who_is_shown_a_title_can_be_asked_for_a_few_titles(world):
    put_in_row(world, "alex", 7)
    put_in_row(world, "alex", 8)

    with world.sessions() as session:
        shown = suggestions.shown_titles(session, [7])

    assert list(shown) == [(MediaType.MOVIE.value, 7)]
