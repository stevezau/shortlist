"""The Titles to ask for row when something goes wrong part way: Plex refuses or its answer is lost, a disk is away, or
the owner changes the same thing."""

from __future__ import annotations

import shutil

import pytest
import requests

from shortlist.engine.clients import plex_clips
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import MediaType
from shortlist.server.db.models import Event, TrailerFile, TrailerPick
from shortlist.server.services.requests.title_state import owned_titles
from shortlist.server.services.trailers import files, folder, prepare, removal
from shortlist.server.services.trailers import state as trailer_state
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


def _denied(*_args, **_kwargs):
    raise PermissionError(13, "denied")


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


@pytest.mark.parametrize("turned_off", [False, True])
def test_clips_whose_folder_was_taken_out_of_plex_by_hand_come_back_or_go(app, turned_off):
    app.server.scans_by_itself = False
    app.prepare()
    keys = {record.rating_key for record in app.records().values()}
    for section in (FILMS, TV):
        app.context().plex.remove_library_folder(section, app.folders(section)[-1])
    assert app.server.sections[FILMS].trashed and app.server.sections[TV].trashed
    if turned_off:
        app.turn_off()

    app.prepare()

    assert not app.server.sections[FILMS].trashed and not app.server.sections[TV].trashed
    listed = {key for key in keys if any(key in section.items for section in app.server.sections.values())}
    assert listed == (set() if turned_off else keys)
    assert {record.state for record in app.records().values()} == {"gone" if turned_off else "ready"}


def test_a_clip_nobody_wants_now_is_no_title_once_its_folder_is_back(app, monkeypatch):
    app.prepare()
    for section in (FILMS, TV):  # Plex scans by itself, so it forgets both clips
        app.context().plex.remove_library_folder(section, app.folders(section)[-1])
        app.context().plex.scan_library(section)
    choose = prepare.choose
    monkeypatch.setattr(prepare, "choose", lambda *a, **k: {x: t for x, t in choose(*a, **k).items() if x[1] != FILM})

    app.prepare()

    assert app.records()[FILM].state == "gone" and app.records()[SHOW].state == "ready"
    assert FILM not in {item.tmdb_id for item in app.server.sections[FILMS].items.values()}
    assert app.records()[SHOW].rating_key in app.context().plex.clips()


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


def test_the_owners_title_a_stopped_pass_never_edited_keeps_its_own_fields(app, monkeypatch):
    """The real show lands beside its clip, and the pass stops at a failed read before it has looked at the item."""
    choose, real = prepare.choose, PlexClient.holds_real_title

    def then_it_arrives(*args, **kwargs):
        wanted = choose(*args, **kwargs)
        app.arrives(TV, "Long Gone", SHOW)
        return wanted

    def holds_real_title(self, item):
        if not item.files:
            _busy()
        return real(self, item)

    with monkeypatch.context() as patched:
        patched.setattr(prepare, "choose", then_it_arrives)
        patched.setattr(PlexClient, "holds_real_title", holds_real_title)
        with pytest.raises(requests.ReadTimeout):
            app.prepare()
    show = next(item for item in app.server.sections[TV].items.values() if item.title == "Long Gone")

    prepare.run_remove(app.state, {"arrived": [["show", SHOW]]})
    app.prepare()

    assert "Long Gone (2024) - S00E00.Trailer.mp4" not in app.clips() and show.leaf_count == 1
    assert show.rating_key not in app.server.item_edits


@pytest.mark.parametrize("stuck", [False, True])
def test_a_clip_plex_took_for_the_owners_film_leaves_that_film_alone(server_app, monkeypatch, stuck):
    app = server_app
    app.arrives(FILMS, "Owned Film", 4242)
    owned = next(item for item in app.server.sections[FILMS].items.values() if item.tmdb_id == 4242)
    app.server.sections[FILMS].scan_matches["Far Away (2024) {tmdb-555001} {edition-Trailer}"] = 4242
    app.turn_on()
    with monkeypatch.context() as patched:
        if stuck:
            patched.setattr(files, "delete", _denied)
        app.prepare()

    record = app.records()[FILM]
    assert (record.state, record.rating_key) == ("new" if stuck else "failed", None)
    assert 4242 in _picked(app)

    app.turn_off()
    app.prepare()

    assert owned.rating_key not in app.server.item_edits and app.clips() == []


@pytest.mark.parametrize("arrived", [False, True])
def test_a_clip_held_back_right_before_a_stop_counts_as_made(app, monkeypatch, arrived):
    real = PlexClient.hold_back

    def stopped(self, *args):
        real(self, *args)
        raise SystemExit  # the container stops right after the edit

    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "hold_back", stopped)
        with pytest.raises(SystemExit):
            app.prepare()
    (key,) = app.server.item_edits
    if arrived:
        app.arrives(FILMS, "Far Away", FILM)

    app.prepare()

    assert app.server.item_edits[key]["titleSort.locked"] == ("0" if arrived else "1")
    assert app.records()[FILM].state == ("gone" if arrived else "ready")


def test_a_clip_never_finished_goes_as_soon_as_nobody_wants_it(app, monkeypatch):
    choose = prepare.choose

    def without_the_film(*args, **kwargs):
        return {key: found for key, found in choose(*args, **kwargs).items() if key[1] != FILM}

    with monkeypatch.context() as patched:
        patched.setattr(prepare, "_note_item", _busy)
        with pytest.raises(requests.ReadTimeout):
            app.prepare()
    assert len(app.clips()) == 1
    monkeypatch.setattr(prepare, "choose", without_the_film)

    app.prepare()

    assert app.records()[FILM].state == "gone"
    assert app.clips() == ["Long Gone (2024) - S00E00.Trailer.mp4"]


def test_a_show_whose_edit_stopped_part_way_is_finished_next_time(app, monkeypatch):
    real = PlexClient._edit_clip

    def edit(self, section_key, plex_type, rating_key, fields):
        if plex_type == 2:
            raise SystemExit  # the container stops with only the episode and season dated
        real(self, section_key, plex_type, rating_key, fields)

    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "_edit_clip", edit)
        with pytest.raises(SystemExit):
            app.prepare()
    stopped = app.records()[SHOW].rating_key
    app.server.sections[TV].scanning = True

    app.prepare()

    assert (app.records()[SHOW].state, app.records()[SHOW].rating_key) == ("ready", stopped)
    assert app.server.item(stopped).labels == [plex_clips.PLACEHOLDER_LABEL]


@pytest.mark.parametrize("release_date", [None, "2024-05-01"])
@pytest.mark.parametrize("refresh_lost", [False, True])
def test_a_clip_somebody_edited_still_gives_the_real_film_its_fields_back(app, monkeypatch, refresh_lost, release_date):
    app.prepare()
    key = app.records()[FILM].rating_key
    app.server.item_edits[key]["titleSort.value"] = "Far Away, The"
    if release_date:
        app.server.item_edits[key]["originallyAvailableAt.value"] = release_date
    app.arrives(FILMS, "Far Away", FILM)

    if refresh_lost:
        real = PlexClient._write_clips

        def write(self, path, params):
            if path.endswith("/refresh"):
                _busy()
            real(self, path, params)

        with monkeypatch.context() as patched:
            patched.setattr(PlexClient, "_write_clips", write)
            app.prepare()
        assert app.records()[FILM].state == "leaving"
    app.prepare()

    assert app.records()[FILM].state == "gone"
    edits = app.server.item_edits[key]
    assert (edits["originallyAvailableAt.locked"], edits["titleSort.locked"]) == ("0", "1")
    assert plex_clips.PLACEHOLDER_LABEL not in app.server.item(key).labels


def test_a_trailer_of_another_tool_that_joined_a_stopped_clip_is_not_taken_for_ours(app, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(prepare, "_finish", _busy)
        with pytest.raises(requests.ReadTimeout):
            app.prepare()
    key = app.records()[FILM].rating_key
    app.server.item(key).more_files = ("/plexmedia/Movies/Far Away (2024) {edition-Trailer}/Far Away.mp4",)

    app.prepare()

    assert (app.records()[FILM].state, app.records()[FILM].rating_key) == ("failed", None)
    assert key not in app.context().plex.clips()


def test_a_clip_that_went_before_its_item_was_stored_is_no_title_until_plex_drops_it(app, monkeypatch):
    choose, scan = prepare.choose, PlexClient.scan_folder

    def scan_folder(self, section_key, folder):
        if folder == f"{CLIPS}/films":
            _busy()
        scan(self, section_key, folder)

    with monkeypatch.context() as patched:
        patched.setattr(prepare, "_note_item", _busy)
        with pytest.raises(requests.ReadTimeout):
            app.prepare()
    monkeypatch.setattr(prepare, "choose", lambda *a, **k: {x: t for x, t in choose(*a, **k).items() if x[1] != FILM})
    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "scan_folder", scan_folder)
        app.prepare()

    assert app.records()[FILM].state == "leaving" and FILM not in _picked(app)

    app.prepare()

    assert app.records()[FILM].state == "gone" and FILM not in _picked(app)


def test_a_library_plex_cannot_list_holds_up_no_other_library(app, monkeypatch):
    """One clip has no item on record, so only its library's list says whether it is gone."""
    app.prepare()
    with app.state.sessions() as session:
        session.query(TrailerFile).filter_by(tmdb_id=SHOW).one().rating_key = None
        session.commit()
    app.arrives(FILMS, "Far Away", FILM)
    app.turn_off()
    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "files_added_since", _busy)
        app.prepare()

    assert {key: record.state for key, record in app.records().items()} == {FILM: "gone", SHOW: "leaving"}

    app.prepare()

    assert app.records()[SHOW].state == "gone"


def test_one_title_plex_will_not_release_holds_no_other_back(app, monkeypatch):
    app.prepare()
    app.arrives(FILMS, "Far Away", FILM)
    app.turn_off()
    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "release_item", _busy)
        result = app.prepare()

    assert "Far Away: Plex didn't give its own dates back" in result["detail"]
    assert {key: record.state for key, record in app.records().items()} == {FILM: "leaving", SHOW: "gone"}

    app.prepare()

    assert app.records()[FILM].state == "gone" and app.folders(FILMS) == ["/plexmedia/Movies"]


def test_the_clips_of_an_install_whose_settings_were_lost_are_made_again(app):
    app.prepare()
    with app.state.sessions() as session:
        session.query(TrailerFile).delete()
        trailer_state.update_in_transaction(session, on=False, folder=None, libraries={}, names={})
        session.commit()

    app.turn_on()
    app.prepare()

    assert {record.state for record in app.records().values()} == {"ready"} and len(app.clips()) == 2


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
