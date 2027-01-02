"""Turning the Titles to ask for row on and off: the folder it finds, the libraries it changes and what is left."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from shortlist.engine.models import MediaType
from shortlist.server.db.models import Collection, Event, Job
from shortlist.server.services.trailers import files, folder, setup
from shortlist.server.services.trailers.folder import SharedFolder
from tests.fakes.fake_plex import FakeMovie
from tests.integration.trailers.prepare_support import CLIPS, FILM, FILMS, SHOW, TV, trailer_rows


def _jobs(app) -> list[str]:
    with app.state.sessions() as session:
        return [kind for (kind,) in session.query(Job.kind).filter(Job.kind.like("trailers.%"))]


def test_turning_on_finds_the_folder_switches_on_what_the_row_needs_and_queues_the_clips(server_app):
    app = server_app

    app.turn_on()

    assert app.saved()["folder"] == {"local": str(app.media / folder.NAME), "plex": CLIPS}
    assert app.saved()["libraries"] == {"movie": str(FILMS), "show": str(TV)}
    assert app.saved()["names"] == {"movie": "Movies", "show": "TV Shows"}
    assert app.saved()["on"] is True and app.saved()["first"] is True
    assert app.get("requests.enabled") is True and app.get("requests.watchlist_mode") == "wait"
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        assert row.enabled
    assert _jobs(app) == ["trailers.choose"]
    # The folder is proved and set up; Plex's libraries are the job's to change.
    assert sorted(p.name for p in (app.media / folder.NAME).iterdir()) == ["films", "tv"]
    assert (app.films / files.MARKER).is_file() and (app.tv / files.MARKER).is_file()
    assert app.server.writes == []


@pytest.mark.parametrize("before", ["off", "send_all"])
def test_nothing_is_sent_without_the_owner_when_turning_on_also_starts_requests(server_app, before):
    app = server_app
    app.set("requests.auto_send", True)
    app.set("requests.watchlist_mode", before)

    app.turn_on()

    assert app.get("requests.enabled") is True
    assert (app.get("requests.auto_send"), app.get("requests.watchlist_mode")) == (False, "wait")


def test_turning_on_keeps_a_watchlist_mode_already_chosen_and_switches_the_row_back_on(server_app):
    app = server_app
    app.set("requests.enabled", True)
    app.set("requests.watchlist_mode", "request")
    with app.state.sessions() as session:
        session.add(Collection(slug="mine", name="Mine", size=5, trailer_row=True, media="both", enabled=False))
        session.commit()

    app.turn_on()

    assert app.get("requests.watchlist_mode") == "request"
    with app.state.sessions() as session:
        assert [(row.slug, row.enabled) for row in trailer_rows(session)] == [("mine", True)]


def _no_shared_folder(app, monkeypatch):
    monkeypatch.setattr(folder, "mounted", list)


def _keeps_trash(app, monkeypatch):
    app.server.empties_trash = False


def _safe_mode(app, monkeypatch):
    app.safe_mode = True


@pytest.mark.parametrize(
    ("arrange", "said"),
    [
        (_no_shared_folder, "no folder they can both open"),
        (_keeps_trash, "Empty trash"),
        (_safe_mode, "Safe mode"),
    ],
)
def test_turning_on_is_refused_with_the_reason_and_nothing_changes(server_app, monkeypatch, arrange, said):
    app = server_app
    arrange(app, monkeypatch)

    with pytest.raises(setup.NotReady, match=said):
        app.turn_on()

    assert app.saved() == {}
    assert app.get("requests.enabled") is False and app.get("requests.watchlist_mode") == "off"
    assert _jobs(app) == []
    with app.state.sessions() as session:
        assert trailer_rows(session) == []
    assert not (app.media / folder.NAME).exists()
    assert app.server.writes == []


def test_a_folder_that_cannot_be_made_is_said_and_nothing_is_turned_on(server_app, monkeypatch):
    def full(_root):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(setup.files, "set_up", full)

    with pytest.raises(setup.NotReady, match="couldn't set up the clips folder"):
        server_app.turn_on()

    assert not server_app.saved().get("on") and server_app.server.writes == []


def test_with_no_library_chosen_nothing_is_turned_on(server_app):
    with pytest.raises(setup.NotReady, match="Choose a library"):
        server_app.turn_on({})


def test_every_folder_of_the_same_name_is_tried_until_plex_sees_what_was_put_in_one(server_app, monkeypatch, tmp_path):
    app = server_app
    decoy = tmp_path / "another-disk"
    for name in ("Movies", "TV"):
        (decoy / name).mkdir(parents=True)
    monkeypatch.setattr(folder, "mounted", lambda: [str(decoy), str(app.media)])

    app.turn_on()

    assert app.saved()["folder"]["local"] == str(app.media / folder.NAME)
    assert sorted(p.name for p in decoy.iterdir()) == ["Movies", "TV"]


@pytest.fixture
def clips_only(server_app, monkeypatch, tmp_path):
    """A folder made for the clips, away from every library, that Shortlist and Plex open by the same path."""
    own = tmp_path / "apart" / "clips-only"
    own.mkdir(parents=True)
    server_app.server.mounts[str(own.parent)] = str(own.parent)
    monkeypatch.setattr(folder, "mounted", lambda: [str(own)])
    return own


@pytest.mark.parametrize("given", ["", "typed"])
def test_a_folder_away_from_the_libraries_is_used_when_both_open_it_by_the_same_path(server_app, clips_only, given):
    app = server_app
    given = given and f"{clips_only}/"

    assert setup.look(app.state, app.context(), given=given).shared == [SharedFolder(str(clips_only), str(clips_only))]

    app.turn_on(given=given)
    app.prepare()

    clips = clips_only / folder.NAME
    assert app.saved()["folder"] == {"local": str(clips), "plex": str(clips)}
    assert app.folders(FILMS) == ["/plexmedia/Movies", f"{clips}/films"]
    assert list((clips / "films").rglob("*.mp4"))


def test_a_folder_next_to_the_libraries_comes_before_one_away_from_them(server_app, clips_only, monkeypatch):
    app = server_app
    monkeypatch.setattr(folder, "mounted", lambda: [str(clips_only), str(app.media)])

    found = setup.look(app.state, app.context()).shared

    assert [shared.local for shared in found] == [str(app.media), str(clips_only)]


def test_a_folder_plex_has_under_the_same_path_with_other_things_in_it_is_not_used(server_app, clips_only, tmp_path):
    (tmp_path / "plex-side" / "clips-only" / "Holiday").mkdir(parents=True)
    server_app.server.mounts[str(clips_only.parent)] = str(tmp_path / "plex-side")

    assert setup.look(server_app.state, server_app.context()).shared == []


def test_an_earlier_installs_clips_folder_is_never_offered_as_the_folder_to_share(server_app, monkeypatch):
    app = server_app
    (app.media / folder.NAME / "films").mkdir(parents=True)
    app.folders(FILMS).insert(0, f"{CLIPS}/films")
    monkeypatch.setattr(folder, "mounted", list)

    found = setup.look(app.state, app.context())

    assert found.shared == []
    assert found.to_share == "/plexmedia"


def test_clips_an_earlier_install_left_are_removed_when_the_row_is_turned_on(server_app):
    app = server_app
    files.set_up(str(app.films))
    old = files.folder_name(MediaType.MOVIE, "Old", 2001, 9)
    files.write(str(app.films), MediaType.MOVIE, old)
    theirs = app.films / "Mine" / "Mine.mkv"
    theirs.parent.mkdir()
    theirs.write_bytes(b"mine")

    app.turn_on()

    assert not (app.films / old).exists()
    assert theirs.read_bytes() == b"mine"


def _two_folders(app) -> list[str]:
    (app.media / "More").mkdir()
    app.folders(FILMS).append("/plexmedia/More")
    return ["/plexmedia/Movies", "/plexmedia/More"]


def test_the_owners_own_library_folders_survive_the_clips_folder_coming_and_going(server_app):
    app = server_app
    own = _two_folders(app)
    app.turn_on()

    app.prepare()
    assert app.folders(FILMS) == [*own, f"{CLIPS}/films"]
    assert app.folders(TV) == ["/plexmedia/TV", f"{CLIPS}/tv"]

    app.turn_off()
    app.prepare()

    assert app.folders(FILMS) == own and app.folders(TV) == ["/plexmedia/TV"]
    with app.state.sessions() as session:
        changes = [e.message for e in session.query(Event).filter_by(scope="trailers.folder")]
    assert {c.get("added") or c.get("removed") for c in changes} == {f"{CLIPS}/films", f"{CLIPS}/tv"}
    assert len(changes) == 4


def test_the_clips_folder_is_not_added_while_plex_cannot_open_one_of_the_librarys_folders(server_app):
    app = server_app
    own = _two_folders(app)
    app.turn_on()
    (app.media / "More").rmdir()

    result = app.prepare()

    assert "Plex can't open /plexmedia/More" in result["detail"]
    assert app.folders(FILMS) == own
    assert app.clips() == ["Long Gone (2024) - S00E00.Trailer.mp4"]


def test_the_clips_folder_is_not_taken_out_while_plex_cannot_open_one_of_the_librarys_folders(server_app):
    app = server_app
    own = _two_folders(app)
    app.turn_on()
    app.prepare()
    (app.media / "More").rmdir()
    app.turn_off()

    result = app.prepare()

    assert "Plex can't open /plexmedia/More" in result["detail"]
    assert app.folders(FILMS) == [*own, f"{CLIPS}/films"]
    assert app.clips() == [] and app.films.is_dir()
    assert app.saved()["folder"]


def test_a_change_plex_does_not_take_is_said(app):
    app.server.sections[FILMS].refuses_folders = True

    result = app.prepare()

    assert "Plex didn't take the change" in result["detail"]
    sent = [query["location"] for _, _, path, query in app.server.writes if path == f"/library/sections/{FILMS}"]
    assert sent == [f"{CLIPS}/films"]  # no folder was lost, so there is nothing to put back
    assert app.folders(FILMS) == ["/plexmedia/Movies"]


def test_a_library_that_holds_nothing_is_scanned_whole(server_app):
    app = server_app
    app.server.sections[FILMS].items.clear()
    app.turn_on()

    app.prepare()

    assert app.server.scans.count((FILMS, "")) == 1
    assert (TV, "") not in app.server.scans
    assert app.records()[FILM].state == "ready"


def test_a_library_with_titles_is_never_scanned_whole_however_slow_plex_is(server_app):
    app = server_app
    app.turn_on()
    app.server.sections[FILMS].match_delay = 10**6

    app.prepare()

    assert (FILMS, "") not in app.server.scans


def test_choosing_another_library_moves_the_clips_into_it(app):
    app.prepare()
    kids = app.server.add_section(7, "movie", "Kids")
    (app.media / "Kids").mkdir()
    kids.locations = ["/plexmedia/Kids"]
    kids.items[800] = FakeMovie(800, "A Film", 2020, 1, 4242, 7.0)

    app.turn_on({MediaType.MOVIE: "7", MediaType.SHOW: str(TV)})
    app.prepare()

    assert app.folders(FILMS) == ["/plexmedia/Movies"]
    assert app.folders(7) == ["/plexmedia/Kids", f"{CLIPS}/films"]
    record = app.records()[FILM]
    assert (record.section_key, record.state) == ("7", "ready")
    assert record.rating_key in app.server.sections[7].items
    assert len(app.clips()) == 2
    assert [item.title for item in app.server.sections[FILMS].items.values() if item.file] == []


@pytest.mark.parametrize("deleted", [False, True])
def test_changing_the_libraries_leaves_a_row_the_owner_switched_off_or_deleted_alone(app, deleted):
    with app.state.sessions() as session:
        for row in trailer_rows(session):
            row.enabled = False
            if deleted:
                session.delete(row)
        session.commit()

    app.turn_on({MediaType.MOVIE: str(FILMS)})

    assert app.saved()["libraries"] == {"movie": str(FILMS)}
    with app.state.sessions() as session:
        assert [row.enabled for row in trailer_rows(session)] == ([] if deleted else [False])


def test_turning_on_again_uses_the_folder_whose_clips_are_still_going(app, monkeypatch, tmp_path):
    app.prepare()
    app.turn_off()
    other = tmp_path / "other"
    for name in ("Movies", "TV"):
        (other / name).mkdir(parents=True)
    shared = setup.find(app.context().plex, ["/plexmedia"])
    monkeypatch.setattr(setup, "find", lambda *_args, **_kwargs: [SharedFolder(str(other), "/plexmedia"), *shared])

    app.turn_on()

    assert app.saved()["folder"]["local"] == str(app.media / folder.NAME)


def test_turning_on_waits_until_the_clips_in_another_folder_are_gone(app, monkeypatch, tmp_path):
    app.prepare()
    app.turn_off()
    monkeypatch.setattr(setup, "find", lambda *_args, **_kwargs: [SharedFolder(str(tmp_path / "other"), "/other")])
    monkeypatch.setattr(setup, "prove", lambda *_: "")

    with pytest.raises(setup.NotReady, match="still being removed"):
        app.turn_on()

    assert app.saved()["on"] is False
    assert app.saved()["folder"]["local"] == str(app.media / folder.NAME)
    assert not (tmp_path / "other").exists()

    app.prepare()
    (tmp_path / "other").mkdir()
    app.turn_on()

    assert app.saved()["folder"]["local"] == str(tmp_path / "other" / folder.NAME)


def test_leaving_tv_out_takes_its_clips_and_its_titles_away(app):
    app.prepare()

    app.turn_on({MediaType.MOVIE: str(FILMS)})
    app.prepare()

    assert app.folders(TV) == ["/plexmedia/TV"]
    assert app.clips() == ["Far Away (2024) {tmdb-555001} {edition-Trailer}.mp4"]
    assert app.records()[SHOW].state == "gone"


def test_turning_off_removes_the_clips_the_library_folders_and_the_clips_folder(app):
    app.prepare()
    film, show = app.records()[FILM].rating_key, app.records()[SHOW].rating_key

    app.turn_off()
    app.prepare()

    assert not (app.media / folder.NAME).exists()
    assert app.folders(FILMS) == ["/plexmedia/Movies"] and app.folders(TV) == ["/plexmedia/TV"]
    assert app.server.item(film) is None and app.server.item(show) is None
    assert {r.state for r in app.records().values()} == {"gone"}
    saved = app.saved()
    assert (saved["on"], saved["folder"], saved["libraries"]) == (False, None, {})
    with app.state.sessions() as session:
        assert [row.enabled for row in trailer_rows(session)] == [False]


def test_turning_off_leaves_a_file_that_is_not_ours_and_says_the_folder_stayed(app):
    app.prepare()
    theirs = app.films / "Mine" / "Mine.mkv"
    theirs.parent.mkdir()
    theirs.write_bytes(b"mine")

    app.turn_off()
    result = app.prepare()

    assert "could not be deleted" in result["detail"]
    assert theirs.read_bytes() == b"mine"
    assert app.clips() == []
    assert app.folders(FILMS) == ["/plexmedia/Movies"]


def test_a_folder_out_of_reach_keeps_its_clips_on_record_while_on_and_still_leaves_the_libraries_when_off(app):
    app.prepare()
    for root in (app.films, app.tv):
        (root / files.MARKER).unlink()

    result = app.prepare()

    assert "may not be connected" in result["detail"]
    assert {r.state for r in app.records().values()} == {"ready"}
    assert app.folders(FILMS)[-1] == f"{CLIPS}/films"

    app.turn_off()
    app.prepare()

    assert app.folders(FILMS) == ["/plexmedia/Movies"] and app.folders(TV) == ["/plexmedia/TV"]
    assert {r.state for r in app.records().values()} == {"gone"}
    assert len(app.clips()) == 2  # out of reach, so not Shortlist's to delete


def test_plex_keeping_deleted_clips_holds_the_folder_back_until_it_lets_go(app):
    app.prepare()
    app.server.empties_trash = False
    app.turn_off()

    app.waited.clear()
    result = app.prepare()

    assert "switch on Empty trash automatically after every scan" in result["detail"]
    assert sum(app.waited) < 10
    assert {r.state for r in app.records().values()} == {"leaving"}
    assert app.folders(FILMS)[-1] == f"{CLIPS}/films" and app.films.is_dir()

    app.server.empties_trash = True
    app.prepare()

    assert {r.state for r in app.records().values()} == {"gone"}
    assert app.folders(FILMS) == ["/plexmedia/Movies"] and not (app.media / folder.NAME).exists()


def test_turning_on_can_switch_on_the_emails_about_requests_and_never_switches_them_off(server_app):
    app = server_app
    for key, value in {"email.server": "127.0.0.1", "email.from_address": "films@example.org"}.items():
        app.set(key, value)

    app.turn_on(emails=True)
    assert app.get("email.on_request") and app.get("email.on_ready") and not app.get("email.enabled")

    app.turn_on({MediaType.MOVIE: str(FILMS)})
    assert app.get("email.on_request") and app.get("email.on_ready")


def test_asking_for_the_emails_without_an_email_account_turns_nothing_on(server_app):
    app = server_app

    with pytest.raises(HTTPException, match="Connect your email account first") as refused:
        app.turn_on(emails=True)

    assert refused.value.status_code == 422
    assert not app.saved().get("on") and not app.get("email.on_request") and not app.get("email.on_ready")
    assert not app.get("requests.enabled") and _jobs(app) == []

    app.turn_on()
    assert app.saved()["on"] is True
