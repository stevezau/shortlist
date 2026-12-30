"""Row in Plex when something goes wrong part way: Plex refuses or its answer is lost, a disk is away, or the owner
changes the same thing."""

from __future__ import annotations

import shutil

import pytest
import requests

from shortlist.engine.clients import plex_clips
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import MediaType
from shortlist.server.db.models import Event, TrailerFile, TrailerPick
from shortlist.server.services.requests.title_state import owned_titles
from shortlist.server.services.trailers import folder, prepare, removal
from tests.fakes.fake_plex import FakeMovie
from tests.integration.trailers.prepare_support import CLIPS, FILM, FILMS, SHOW, TV, add_missing

BOTH = [("movie", FILM), ("show", SHOW)]


def _events(app, scope: str) -> list[dict]:
    with app.state.sessions() as session:
        return [event.message for event in session.query(Event).filter_by(scope=scope).order_by(Event.id)]


def _lost(real):
    """Plex makes the change, and its answer never comes."""

    def write(self, *args, **kwargs):
        real(self, *args, **kwargs)
        raise requests.ReadTimeout("slow")

    return write


def _busy(*_args, **_kwargs):
    raise requests.ReadTimeout("busy")


def _picked(app) -> list[int]:
    """The films any other row could pick."""
    plex = app.context().plex
    return [tmdb_id for section in plex.sections() for tmdb_id in plex.build_library_index(section)]


@pytest.mark.parametrize("lost", [False, True])
def test_a_clip_plex_would_not_hold_back_is_removed_and_made_again_and_the_others_are_kept(app, monkeypatch, lost):
    with app.state.sessions() as session:
        add_missing(session, app.user_id("sarah"), 555003, "movie", "Third")
        session.commit()
    real = PlexClient.hold_back
    broken = _lost(real) if lost else _busy

    def hold_back(self, section_key, item, title, year):
        (broken if title == "Far Away" else real)(self, section_key, item, title, year)

    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "hold_back", hold_back)
        result = app.prepare()

    assert "Far Away: " in result["detail"]
    assert {key: record.state for key, record in app.records().items()} == {
        FILM: "gone",
        SHOW: "ready",
        555003: "ready",
    }
    assert "Far Away" not in [item.title for item in app.server.sections[FILMS].items.values()]
    assert [event["verified"] for event in _events(app, "trailers.add") if event["title"] == "Far Away"] == [False]

    app.prepare()
    assert app.records()[FILM].state == "ready"


def test_a_clip_that_could_be_neither_held_back_nor_deleted_is_still_no_title(app, monkeypatch):
    monkeypatch.setattr(PlexClient, "hold_back", _busy)
    monkeypatch.setattr(removal.files, "delete", lambda *_: (_ for _ in ()).throw(PermissionError()))

    app.prepare()

    assert len(app.clips()) == 2 and app.clip_item(FILM).labels == []
    assert owned_titles(app.state, BOTH) == set()
    assert not {FILM, SHOW} & set(_picked(app))


def test_clips_plex_matched_since_the_last_look_are_no_titles(app, monkeypatch):
    """The job stopped before it could write down which items they are."""
    app.prepare()
    with app.state.sessions() as session:
        for record in session.query(TrailerFile):
            record.state, record.rating_key = "new", None
        session.commit()
    now = int(max(record.made_at for record in app.records().values()).timestamp())
    for section in (FILMS, TV):
        for item in app.server.sections[section].items.values():
            if CLIPS in (item.file or ""):
                item.labels, item.added_at = [], now
    for show in app.server.sections[TV].items.values():
        show.labels = []

    assert owned_titles(app.state, BOTH) == set()
    assert not {FILM, SHOW} & set(_picked(app))


def test_a_folder_the_owner_adds_meanwhile_is_kept(server_app, monkeypatch):
    app = server_app
    app.turn_on()
    (app.media / "New" / "Real (2020) {tmdb-42}").mkdir(parents=True)
    (app.media / "New" / "Real (2020) {tmdb-42}" / "Real.mkv").write_bytes(b"x")
    looked = PlexClient._sees

    def sees(self, path):
        if path.endswith("Movies") and "/plexmedia/New" not in app.folders(FILMS):
            app.folders(FILMS).append("/plexmedia/New")
        return looked(self, path)

    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "_sees", sees)
        result = app.prepare()

    assert "were being changed in Plex" in result["detail"]
    assert app.folders(FILMS) == ["/plexmedia/Movies", "/plexmedia/New"]
    assert _events(app, "trailers.folder") == [
        {"added": f"{CLIPS}/tv", "section": "2", "library": "TV Shows", "dry_run": False}
    ]

    app.prepare()
    assert app.folders(FILMS) == ["/plexmedia/Movies", "/plexmedia/New", f"{CLIPS}/films"]
    assert 42 in {item.tmdb_id for item in app.server.sections[FILMS].items.values()}


def test_a_folder_plex_drops_is_put_back_with_the_rest(server_app):
    app = server_app
    app.turn_on()
    app.server.sections[FILMS].drops_folder = "/plexmedia/Movies"

    result = app.prepare()

    assert "so it was put back" in result["detail"]
    assert sorted(app.folders(FILMS)) == [f"{CLIPS}/films", "/plexmedia/Movies"]
    assert [event.get("verified") for event in _events(app, "trailers.folder")] == [False, None]


def test_a_folder_change_whose_answer_was_lost_is_on_record(server_app, monkeypatch):
    app = server_app
    app.turn_on()
    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "add_library_folder", _lost(PlexClient.add_library_folder))
        with pytest.raises(requests.ReadTimeout):
            app.prepare()

    [event] = _events(app, "trailers.folder")
    assert (event["added"], event["verified"]) == (f"{CLIPS}/films", False)


def test_safe_mode_says_which_folder_and_clips_would_change(app):
    app.safe_mode = True
    app.server.writes.clear()

    app.prepare()

    assert {(event["added"], event["dry_run"]) for event in _events(app, "trailers.folder")} == {
        (f"{CLIPS}/films", True),
        (f"{CLIPS}/tv", True),
    }
    assert app.server.writes == []


def test_clips_on_a_disk_that_was_away_while_turning_off_go_once_it_is_back(app):
    """The owner's own folder is on that disk too, so Plex can't be asked to change the library meanwhile."""
    app.prepare()
    app.turn_off()
    app.media.rename(app.media.with_name("away"))
    app.media.mkdir()

    result = app.prepare()
    assert "Plex can't open /plexmedia/Movies" in result["detail"]
    assert app.folders(FILMS)[-1] == f"{CLIPS}/films"

    app.media.rmdir()
    app.media.with_name("away").rename(app.media)
    app.prepare()

    assert app.clips() == [] and not (app.media / folder.NAME).exists()
    assert app.folders(FILMS) == ["/plexmedia/Movies"] and app.saved()["folder"] is None
    assert {record.state for record in app.records().values()} == {"gone"}


def test_a_clips_folder_deleted_by_hand_still_leaves_the_libraries(app):
    app.prepare()
    shutil.rmtree(app.media / folder.NAME)
    app.turn_off()

    app.prepare()

    assert app.folders(FILMS) == ["/plexmedia/Movies"] and app.folders(TV) == ["/plexmedia/TV"]
    assert app.saved()["folder"] is None
    assert {record.state for record in app.records().values()} == {"gone"}


def test_a_show_plex_drops_between_two_reads_is_gone_in_the_same_pass(app, monkeypatch):
    """Real Plex 1.43.6 did this: the show was in the first read, and its episodes answered 404."""
    app.prepare()
    show = app.records()[SHOW].rating_key
    before = app.context().plex.clip_items([show])
    app.turn_off()
    real, stale = PlexClient.clip_items, []

    def clip_items(self, keys):
        if show in keys and show not in real(self, keys) and not stale:
            stale.append(show)
            return before
        return real(self, keys)

    monkeypatch.setattr(PlexClient, "clip_items", clip_items)

    app.prepare()

    assert stale == [show]
    assert {record.state for record in app.records().values()} == {"gone"}


def test_turning_on_while_the_folder_is_being_taken_away_keeps_the_row_on(app, monkeypatch):
    app.prepare()
    app.turn_off()
    leave = removal.leave_libraries

    def pressed(*args, **kwargs):
        left = leave(*args, **kwargs)
        app.turn_on()
        return left

    with monkeypatch.context() as patched:
        patched.setattr(removal, "leave_libraries", pressed)
        app.prepare()

    assert app.saved()["on"] is True and app.saved()["folder"]
    app.prepare()
    assert len(app.clips()) == 2 and app.records()[FILM].state == "ready"


def test_a_clip_is_never_scanned_into_the_library_the_row_moves_to(app, monkeypatch):
    app.prepare()
    kids = app.server.add_section(7, "movie", "Kids")
    (app.media / "Kids").mkdir()
    kids.locations, kids.match_delay = ["/plexmedia/Kids"], 0
    kids.items[800] = FakeMovie(800, "A Film", 2020, 1, 4242, 7.0)
    owned = []
    choose = prepare.choose
    monkeypatch.setattr(
        prepare,
        "choose",
        lambda state, ctx, ready, held, outcome: owned.append(held) or choose(state, ctx, ready, held, outcome),
    )

    app.turn_on({MediaType.MOVIE: "7", MediaType.SHOW: str(TV)})
    app.prepare()

    assert owned == [set()]
    assert [item.labels for item in kids.items.values() if item.file] == [["trailer-placeholder"]]


@pytest.mark.parametrize(("tmdb_id", "section"), [(FILM, FILMS), (SHOW, TV)])
def test_agregarrs_trailer_in_the_same_item_keeps_its_label_and_nothing_else_of_ours(app, tmdb_id, section):
    app.prepare()
    key = app.records()[tmdb_id].rating_key
    theirs = {
        FILMS: "Movies/Far Away (2024) {tmdb-555001} {edition-Trailer}/Far Away.mp4",
        TV: "TV/Long Gone (2024) {tmdb-555002}/Season 00/Long Gone S00E00.Trailer.mp4",
    }[section]
    (app.media / theirs).parent.mkdir(parents=True)
    (app.media / theirs).write_bytes(b"theirs")
    app.context().plex.scan_library(section)
    app.turn_off()

    app.prepare()

    item = app.server.item(key)
    assert item.labels == ["trailer-placeholder"] and item.added_at > 946684800
    assert app.server.item_edits[key]["titleSort.locked"] == "0"
    assert app.records()[tmdb_id].state == "gone" and app.saved()["folder"] is None
    assert (app.media / theirs).read_bytes() == b"theirs"


@pytest.mark.parametrize(("tmdb_id", "section"), [(FILM, FILMS), (SHOW, TV)])
def test_a_title_agregarr_has_a_trailer_for_gets_no_clip_and_its_item_is_not_edited(server_app, tmdb_id, section):
    app = server_app
    theirs = {
        FILMS: "Movies/Far Away (2024) {tmdb-555001} {edition-Trailer}/Far Away.mp4",
        TV: "TV/Long Gone (2024) {tmdb-555002}/Season 00/Long Gone S00E00.Trailer.mp4",
    }[section]
    (app.media / theirs).parent.mkdir(parents=True)
    (app.media / theirs).write_bytes(b"theirs")
    app.context().plex.scan_library(section)
    app.turn_on()

    result = app.prepare()

    assert "already has a trailer" in result["detail"]
    assert (app.records()[tmdb_id].state, app.records()[tmdb_id].rating_key) == ("failed", None)
    [key] = [k for k, item in app.server.sections[section].items.items() if item.tmdb_id == tmdb_id]
    assert key not in app.server.item_edits


def test_a_title_agregarr_has_labelled_is_not_offered_and_plex_is_not_waited_for(server_app):
    app = server_app
    theirs = FakeMovie(777, "Far Away", 2024, 1_800_000_000, FILM, 8.0, labels=["trailer-placeholder"])
    theirs.file = "/plexmedia/Movies/Far Away {edition-Trailer}.mp4"
    app.server.add_item(FILMS, theirs)
    app.turn_on()

    app.prepare()

    assert set(app.records()) == {SHOW}
    with app.state.sessions() as session:
        assert {pick.tmdb_id for pick in session.query(TrailerPick)} == {SHOW}
    assert 777 not in app.server.item_edits


def test_the_put_back_never_drops_a_folder_plex_has_now():
    """The library as Plex lists it after a change that lost one folder and gained the owner's."""
    sent = []
    lists = [("/m/a", "/m/b"), ("/m/b", "/m/theirs", "/clips")]
    before = plex_clips.LibraryFolders("1", "agent", ("/m/a", "/m/b"), False)

    class Reads(plex_clips.ClipReads):
        def library_folders(self, section_key):
            return plex_clips.LibraryFolders("1", "agent", lists.pop(0), False)

        def _write_clips(self, path, params):
            sent.append([value for name, value in params if name == "location"])

    with pytest.raises(plex_clips.LibraryFoldersError, match="put back"):
        Reads()._set_folders(before, before.folders, ["/clips"])

    assert sent == [["/m/a", "/m/b", "/clips"], ["/m/b", "/m/theirs", "/clips", "/m/a"]]
