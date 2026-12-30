"""`trailers.prepare` against the fake server and real folders."""

from __future__ import annotations

import errno
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients.plex_pms import LibraryFile
from shortlist.engine.models import MediaType
from shortlist.engine.pipeline import run as engine_run
from shortlist.server.db.models import (
    Collection,
    CollectionUserOverride,
    Delivery,
    Event,
    Job,
    MissingPick,
    PickOffer,
    TrailerFile,
    TrailerPick,
    User,
    WatchlistTitle,
)
from shortlist.server.db.session import make_engine, run_migrations
from shortlist.server.services import jobs
from shortlist.server.services.trailers import card, check, choose, files, prepare, removal
from shortlist.server.services.trailers import ledger as trailer_ledger
from shortlist.server.services.trailers import state as trailer_state
from tests.db_helpers import disposing_engine
from tests.fakes.fake_plex import FakeMovie
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import clients, roster
from tests.integration.engine.engine_vs_fake_support import fakes as fakes
from tests.integration.trailers.prepare_support import FILM, FILMS, SHOW, TV, build_app


@pytest.fixture
def app(tmp_path, fakes):
    state, pms_url, _ = fakes
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        built = build_app(tmp_path, engine, state, pms_url)
        for root in (built.films, built.tv):
            assert files.set_up(str(root)) == ""
        yield built


def _records(app) -> dict[int, TrailerFile]:
    with app.state.sessions() as session:
        return {r.tmdb_id: r for r in session.query(TrailerFile)}


def _picks(app) -> set[tuple[int, int]]:
    with app.state.sessions() as session:
        return {(p.user_id, p.tmdb_id) for p in session.query(TrailerPick)}


def _age(app, days: int) -> None:
    then = datetime.now(UTC) - timedelta(days=days)
    with app.state.sessions() as session:
        for record in session.query(TrailerFile):
            record.last_used_at = then
        session.commit()


def test_one_clip_per_title_is_written_dated_and_labelled_however_many_people_want_it(app):
    result = app.prepare()

    assert len(app.clips()) == 2, result
    assert len(_picks(app)) == 6
    records = _records(app)
    assert {r.state for r in records.values()} == {"ready"}
    film = app.server.item(records[FILM].rating_key)
    assert film.added_at == prepare.ADDED_AT and film.labels == ["trailer-placeholder"]
    # The show, its season and its episode are each dated; the label goes on the show.
    show = app.server.item(records[SHOW].rating_key)
    assert show.labels == ["trailer-placeholder"]
    dated = [key for key, edit in app.server.item_edits.items() if edit.get("addedAt.locked") == "1"]
    assert len(dated) == 4
    assert set(app.server.scans) == {FILMS, TV}
    with app.state.sessions() as session:
        assert session.query(Event).filter(Event.scope == "trailers.add").count() == 2


def test_a_person_with_their_own_row_size_is_offered_that_many(app):
    """Any person's own setting on any row used to stop every clip from being made."""
    with app.state.sessions() as session:
        row_id = session.query(Collection.id).filter_by(slug="trailers").scalar()
        fewer, same, *_ = [user_id for (user_id,) in session.query(User.id).order_by(User.id)]
        session.add(CollectionUserOverride(collection_id=row_id, user_id=fewer, row_size=1))
        session.add(CollectionUserOverride(collection_id=row_id, user_id=same, recent_count=5))
        session.commit()

    app.prepare()

    held = [user_id for user_id, _tmdb_id in _picks(app)]
    assert held.count(fewer) == 1
    assert held.count(same) == 2


def test_a_second_pass_writes_nothing(app):
    app.prepare()
    app.server.writes.clear()

    app.prepare()

    assert app.server.writes == []


def test_plex_matching_the_wrong_title_removes_the_clip_and_records_why(app):
    app.server.sections[FILMS].scan_matches["Far Away (2024) {tmdb-555001} {edition-Trailer}"] = 12

    result = app.prepare()

    assert "different title" in result["detail"]
    assert _records(app)[FILM].state == "failed"
    assert app.clips() == ["Long Gone (2024) - S00E00.Trailer.mp4"]
    assert not any(item.labels for item in app.server.sections[FILMS].items.values())
    app.server.writes.clear()
    app.server.scans.clear()
    app.prepare()
    assert app.clips() == ["Long Gone (2024) - S00E00.Trailer.mp4"]
    # It is not written again for the people who had chosen it either.
    assert app.server.scans == [] and {tmdb_id for _user, tmdb_id in _picks(app)} == {SHOW}


def test_a_crash_after_the_file_and_before_the_label_is_finished_next_time(app, monkeypatch):
    from shortlist.engine.clients.plex_pms import PlexClient

    def crash(*_args):
        raise RuntimeError("stopped")

    with monkeypatch.context() as patched:
        patched.setattr(PlexClient, "add_item_label", crash)
        with pytest.raises(RuntimeError):
            app.prepare()
    assert [r.state for r in _records(app).values()] == ["new"]

    app.prepare()

    assert {r.state for r in _records(app).values()} == {"ready"}
    assert len(app.clips()) == 2


def test_safe_mode_writes_no_file_and_nothing_on_plex_and_says_what_it_would_do(app):
    app.safe_mode = True
    app.server.writes.clear()

    result = app.prepare()

    assert "Would add 2" in result["detail"] and "Far Away" in result["detail"]
    assert app.clips() == [] and app.server.writes == [] and app.server.scans == []
    assert _records(app) == {} and _picks(app) == set()


def test_an_unmounted_folder_stops_that_kind_and_touches_nothing(app):
    app.prepare()
    (app.films / files.MARKER).unlink()
    _age(app, 30)

    result = app.prepare()

    assert "may not be mounted" in result["detail"]
    assert "Far Away" in app.clips()[0] and _records(app)[FILM].state == "ready"
    assert not (app.films / files.MARKER).exists()


def test_someone_the_library_is_not_shared_with_gets_nothing_and_is_counted(app):
    plextv = clients(app.server, app.pms_url)[1]
    outsider = roster(plextv)[-1]
    app.server.users[outsider.plex_account_id].shared_sections = {1, 2}

    app.prepare()

    assert app.user_id(outsider.username) not in {user for user, _ in _picks(app)}
    with app.state.sessions() as session:
        from shortlist.server.services.trailers import state as trailer_state

        assert trailer_state.read(session)["no_access"] == 1


def test_a_title_that_arrives_leaves_the_row_at_once_and_its_clip_the_next_day(app):
    app.prepare()
    app.server.sections[1].items[777] = FakeMovie(777, "Far Away", 2024, 1, FILM, 8.0)

    app.prepare()

    assert FILM not in {tmdb_id for _, tmdb_id in _picks(app)}
    assert len(app.clips()) == 2
    _age(app, 1)
    app.prepare()
    assert app.clips() == ["Long Gone (2024) - S00E00.Trailer.mp4"]
    assert _records(app)[FILM].state == "gone"


def test_a_title_leaves_fourteen_days_after_it_was_offered_and_then_its_clip_goes(app):
    app.prepare()
    long_ago = datetime.now(UTC) - timedelta(days=15)
    with app.state.sessions() as session:
        for pick in session.query(TrailerPick).all():
            session.add(
                PickOffer(
                    user_id=pick.user_id,
                    tmdb_id=pick.tmdb_id,
                    media=pick.media,
                    title=pick.title,
                    channel="trailer",
                    offered_at=long_ago,
                )
            )
        session.commit()

    app.prepare()
    assert _picks(app) == set() and len(app.clips()) == 2
    _age(app, 15)
    app.prepare()

    assert app.clips() == []
    assert not (app.films / "Far Away (2024) {tmdb-555001} {edition-Trailer}").exists()


def test_switching_watchlist_requests_off_empties_the_row(app):
    app.prepare()
    app.set("requests.watchlist_mode", "off")

    app.prepare()

    assert _picks(app) == set()


def test_each_person_gets_only_their_own_trailer_row_and_the_offer_is_recorded_after_delivery(app):
    plextv = clients(app.server, app.pms_url)[1]
    people = roster(plextv)
    with app.state.sessions() as session:
        from shortlist.server.db.models import MissingPick

        # Only the first person wants the show.
        session.query(MissingPick).filter(
            MissingPick.media == "show", MissingPick.user_id != app.user_id(people[0].username)
        ).delete()
        session.commit()
    app.prepare()
    with app.state.sessions() as session:
        assert session.query(PickOffer).count() == 0

    ctx = app.context()
    from shortlist.engine.models import RowSpec

    ctx.config.rows = [
        RowSpec(slug="trailers", name_template="Trailers", size=15, trailer_row=True),
    ]
    ctx.config.rows_defined = True
    ctx.config.min_history = 0
    with app.state.sessions() as session:
        ctx.trailer_ledger = trailer_ledger.load(session)
    users = roster(ctx.plextv)
    for user in users:
        user.slug = user.username

    report = engine_run(ctx, users)

    assert report.ok, [u.error for u in report.users]
    rows = [c for c in app.server.collections.values() if c.section_id in (FILMS, TV)]
    assert [c for c in app.server.collections.values() if c.section_id not in (FILMS, TV)] == []
    assert len([c for c in rows if c.section_id == TV]) == 1
    assert len([c for c in rows if c.section_id == FILMS]) == len(users)
    theirs = next(c for c in rows if c.section_id == TV)
    for other in app.server.users.values():
        if other.id != users[0].plex_account_id and not other.restriction_profile:
            assert not app.server.sees(other, theirs)
    first = next(u for u in report.users if u.slug == users[0].username)
    with app.state.sessions() as session:
        trailer_ledger.record_offers(session, app.user_id(users[0].username), first.picks)
        trailer_ledger.record_offers(session, app.user_id(users[0].username), first.picks)
        session.commit()
        assert {(o.tmdb_id, o.channel) for o in session.query(PickOffer)} == {(FILM, "trailer"), (SHOW, "trailer")}
        assert session.query(PickOffer).count() == 2


class _Seerr:
    def __init__(self, enabled: bool):
        self.enabled = enabled

    def scanned_libraries(self):
        return [{"id": str(FILMS), "name": "Trailers", "enabled": self.enabled}]


def _check(app, *, seerr=None):
    ctx = app.context()
    with app.state.sessions() as session:
        from shortlist.server.settings_store import SettingsStore

        folders = check.folders_of(SettingsStore(session, app.state.secrets))
    from shortlist.engine.models import MediaType

    return check.check_media(ctx.plex, MediaType.MOVIE, folders[MediaType.MOVIE], seerr=seerr, set_up=False)


def test_the_check_refuses_a_library_overseerr_scans(app):
    assert _check(app, seerr=_Seerr(enabled=False)).ok

    refused = _check(app, seerr=_Seerr(enabled=True))

    assert not refused.ok and refused.problem == check.SCANNED


def test_the_check_refuses_a_library_that_holds_anything_else(app):
    app.server.sections[FILMS].items[55] = FakeMovie(55, "Real", 2000, 1, 9, 7.0, file="/data/trailers/Real/Real.mkv")

    assert "holds other files" in _check(app).problem


def test_the_check_notes_a_missing_plex_pass_and_the_recently_added_shelf(app):
    app.server.plex_pass = False

    result = _check(app)

    assert result.ok and len(result.notes) == 2
    app.server.plex_pass, app.server.sections[FILMS].recently_added = True, False
    assert _check(app).notes == []


def test_overseerr_switching_the_library_on_later_stops_new_clips(app, monkeypatch):
    monkeypatch.setattr(prepare, "seerr_client", lambda _state: _Seerr(enabled=True))

    result = app.prepare()

    assert check.SCANNED in result["detail"]
    assert [clip for clip in app.clips() if clip.startswith("Far Away")] == []


def _move_films(app, tmp_path):
    """The owner points films at a second trailer library with a folder of its own."""
    new = tmp_path / "films-2"
    new.mkdir()
    section = app.server.add_section(9, "movie", "Trailers 2")
    section.locations, section.disk = ["/data/trailers-2"], str(new)
    app.set("trailers.movie_path", str(new))
    app.set("trailers.movie_plex_path", "/data/trailers-2")
    return new


def test_changing_the_folder_takes_the_old_clips_away_and_makes_them_in_the_new_one(app, tmp_path):
    app.prepare()
    new = _move_films(app, tmp_path)

    # The owner's Check sets the new folder up although clips are still recorded in the old one.
    assert prepare.check(app.state, app.context(), by_owner=True)[MediaType.MOVIE].ok
    app.prepare()

    assert list(app.films.rglob("*.mp4")) == []
    assert len(list(new.rglob("*.mp4"))) == 1
    record = _records(app)[FILM]
    assert (record.root, record.section_key, record.state) == (str(new), "9", "ready")
    assert not app.server.sections[FILMS].items
    with app.state.sessions() as session:
        assert trailer_state.library_keys(session) == {"9", str(TV)}


def test_an_old_folder_that_is_gone_keeps_its_library_a_trailer_library_until_plex_drops_it(app, tmp_path):
    app.prepare()
    _move_films(app, tmp_path)
    prepare.check(app.state, app.context(), by_owner=True)
    (app.films / files.MARKER).unlink()

    result = app.prepare()

    assert "Far Away" in result["detail"] and "may not be mounted" in result["detail"]
    with app.state.sessions() as session:
        assert str(FILMS) in trailer_state.library_keys(session)

    del app.server.sections[FILMS]
    app.prepare()

    assert _records(app)[FILM].section_key == "9" and _records(app)[FILM].state == "ready"


def test_the_same_folder_mounted_at_another_path_keeps_its_clips(app, tmp_path):
    app.prepare()
    moved = tmp_path / "remounted"
    app.films.rename(moved)
    app.server.sections[FILMS].disk = str(moved)
    app.set("trailers.movie_path", str(moved))
    app.server.writes.clear()

    app.prepare()

    assert len(list(moved.rglob("*.mp4"))) == 1 and app.server.writes == []
    assert _records(app)[FILM].root == str(moved)


def test_clearing_the_folders_makes_an_empty_library_an_ordinary_one_again(app):
    prepare.check(app.state, app.context(), by_owner=True)
    app.set("trailers.movie_plex_path", "")

    with app.state.sessions() as session:
        assert trailer_state.library_keys(session) == {str(TV)}


def test_safe_mode_marks_no_clip_for_removal_when_the_folder_is_full(app):
    app.prepare()
    app.set("trailers.max_titles", 1)
    with app.state.sessions() as session:
        session.query(TrailerPick).delete()
        session.query(TrailerFile).filter_by(tmdb_id=SHOW).delete()
        session.commit()
    kept = _records(app)[FILM].last_used_at
    with app.state.sessions() as session:
        choose._room(session, {("movie", FILM)}, {}, 1, dry_run=True)
        session.commit()

    assert _records(app)[FILM].last_used_at == kept


def test_a_title_someone_added_to_their_watchlist_leaves_their_row_and_nobody_elses(app):
    app.prepare()
    person = app.user_id(sorted(u.username for u in roster(clients(app.server, app.pms_url)[1]))[0])
    with app.state.sessions() as session:
        session.add(WatchlistTitle(user_id=person, tmdb_id=FILM, media="movie", title="Far Away"))
        session.commit()
    before = _picks(app)

    app.prepare()

    assert before - _picks(app) == {(person, FILM)}


def test_a_plex_that_lists_no_new_file_ends_the_pass_after_three_clips(app, monkeypatch):
    waited = []
    monkeypatch.setattr(prepare, "_wait_for", lambda *args: waited.append(args[3]))
    wanted = {("movie", 700 + n): (f"Film {n}", 2024) for n in range(6)}
    outcome = trailer_state.Outcome(dry_run=False)
    ctx = app.context()

    prepare._make(app.state, ctx, prepare.check(app.state, ctx, by_owner=False), wanted, outcome)

    assert len(waited) == 3
    assert "3 in a row failed" in outcome.problems[-1]
    assert app.clips() == []


def test_an_uninstall_deletes_every_clip_and_a_preview_deletes_none(app):
    app.prepare()
    app.safe_mode = True
    assert sorted(removal.remove_all(app.state, app.context()).removed) == ["Far Away", "Long Gone"]
    assert len(app.clips()) == 2

    app.safe_mode = False
    outcome = removal.remove_all(app.state, app.context())

    assert len(outcome.removed) == 2 and outcome.problems == []
    assert app.clips() == []
    assert {r.state for r in _records(app).values()} == {"gone"}


def test_plex_is_asked_to_scan_once_a_library_after_the_last_delete(app, monkeypatch):
    """A scan between two deletes in one second leaves the second clip listed for good (measured on PMS 1.43.6)."""
    app.prepare()
    with app.state.sessions() as session:
        film = session.query(TrailerFile).filter_by(tmdb_id=FILM).one()
        copied = {c.name: getattr(film, c.name) for c in TrailerFile.__table__.columns if c.name != "id"}
        for tmdb_id in (901, 902):
            session.add(TrailerFile(**copied | {"tmdb_id": tmdb_id}))
        session.commit()
    done = []
    monkeypatch.setattr(removal.files, "delete", lambda *_: done.append("delete"))
    ctx = app.context()
    monkeypatch.setattr(ctx.plex, "scan_library", lambda key: done.append(f"scan {key}"))

    removal.remove_all(app.state, ctx)

    scans = [n for n, what in enumerate(done) if what.startswith("scan")]
    assert sorted(done[n] for n in scans) == sorted(f"scan {key}" for key in (FILMS, TV))
    # Each library is scanned straight after its own last clip, so one that hangs costs no other its scan.
    first, last = done[: scans[0]], done[scans[0] + 1 : scans[1]]
    assert {len(first), len(last)} == {1, 3} and set(first + last) == {"delete"}


def test_a_library_still_losing_clips_is_not_scanned_until_its_last_one(app, monkeypatch):
    app.prepare()
    ctx, done = app.context(), []
    monkeypatch.setattr(removal.files, "delete", lambda *_: done.append("delete"))
    monkeypatch.setattr(ctx.plex, "scan_library", lambda key: done.append(f"scan {key}"))
    owed = trailer_state.Outcome(dry_run=False, unscanned={str(FILMS), str(TV)})  # from earlier in the same pass

    removal.remove_all(app.state, ctx, owed)

    first, last = sorted((str(FILMS), str(TV)))
    assert done == [f"scan {last}", "delete", f"scan {first}", "delete", f"scan {last}"]


def _wait_a_day(app) -> None:
    _age(app, 2)


def test_a_title_plex_was_too_slow_to_list_is_tried_again_two_days_later(app, monkeypatch):
    with monkeypatch.context() as slow:
        slow.setattr(prepare, "_wait_for", lambda *_args: None)
        app.prepare()
    assert {r.state for r in _records(app).values()} == {"later"} and app.clips() == []
    app.prepare()
    assert app.clips() == []

    _wait_a_day(app)
    app.prepare()

    assert len(app.clips()) == 2


def test_a_title_plex_matched_wrongly_is_left_for_two_weeks(app):
    app.server.sections[FILMS].scan_matches["Far Away (2024) {tmdb-555001} {edition-Trailer}"] = 12
    app.prepare()
    app.server.sections[FILMS].scan_matches.clear()

    _wait_a_day(app)
    app.prepare()
    assert _records(app)[FILM].state == "failed"

    _age(app, 15)
    app.prepare()
    assert _records(app)[FILM].state == "ready"


def test_a_folder_named_the_windows_way_is_the_same_folder(app):
    app.set("trailers.movie_plex_path", "\\data\\trailers\\")

    app.prepare()

    assert _records(app)[FILM].state == "ready"


def test_a_library_that_fails_its_check_says_nothing_about_who_can_open_it(app):
    for root in (app.films, app.tv):
        (root / files.MARKER).unlink()

    app.prepare()

    with app.state.sessions() as session:
        assert trailer_state.read(session)["no_access"] == 0


def test_a_full_folder_takes_no_new_title_while_every_clip_is_held(app):
    app.set("trailers.max_titles", 1)

    app.prepare()

    assert len(app.clips()) == 1
    assert len({tmdb_id for _user, tmdb_id in _picks(app)}) == 1


def test_a_lower_maximum_gives_up_clips_nobody_holds_until_a_new_one_fits(app):
    app.prepare()
    with app.state.sessions() as session:
        session.query(TrailerPick).delete()
        session.query(MissingPick).delete()
        for user in session.query(User):
            session.add(
                MissingPick(
                    user_id=user.id,
                    tmdb_id=555003,
                    media="movie",
                    title="Third",
                    year=2024,
                    rating=8.0,
                    votes=1000,
                    score=1.0,
                    seen_at=datetime.now(UTC),
                )
            )
        session.commit()
    app.set("trailers.max_titles", 1)

    app.prepare()

    assert app.clips() == ["Third (2024) {tmdb-555003} {edition-Trailer}.mp4"]


def test_plex_matching_nothing_ends_the_pass_early_and_condemns_no_title(app, monkeypatch):
    waited = []

    def listed_unmatched(_ctx, _section, _media, plex_file):
        waited.append(plex_file)
        return LibraryFile(plex_file, None, 900, ((1, 900),))

    monkeypatch.setattr(prepare, "_wait_for", listed_unmatched)
    wanted = {("movie", 700 + n): (f"Film {n}", 2024) for n in range(6)}
    ctx = app.context()

    prepare._make(app.state, ctx, prepare.check(app.state, ctx, by_owner=False), wanted, trailer_state.Outcome(False))

    assert len(waited) == 3
    assert {r.state for r in _records(app).values()} == {"later"}


def test_a_film_library_that_matches_nothing_does_not_stop_the_tv_trailers(app, monkeypatch):
    wait_for = prepare._wait_for
    monkeypatch.setattr(
        prepare,
        "_wait_for",
        lambda ctx, section, media, file: None if media is MediaType.MOVIE else wait_for(ctx, section, media, file),
    )
    wanted = {("movie", 700 + n): (f"Film {n}", 2024) for n in range(6)} | {("show", SHOW): ("Long Gone", 2024)}
    ctx, outcome = app.context(), trailer_state.Outcome(dry_run=False)

    prepare._make(app.state, ctx, prepare.check(app.state, ctx, by_owner=False), wanted, outcome)

    assert outcome.added == ["Long Gone"]


def test_nothing_is_said_to_wait_when_every_clip_is_ready(app):
    app.prepare()
    ctx = app.context()
    ticks = iter(range(0, 1_000_000, 700))
    ctx.clock = lambda: next(ticks)
    outcome = trailer_state.Outcome(dry_run=False)
    wanted = {("movie", FILM): ("Far Away", 2024), ("show", SHOW): ("Long Gone", 2024)}

    prepare._make(app.state, ctx, prepare.check(app.state, ctx, by_owner=False), wanted, outcome)

    assert (outcome.problems, outcome.added) == ([], [])


def test_no_clip_is_started_once_the_pass_has_run_its_time(app):
    ctx = app.context()
    ticks = iter(range(0, 1_000_000, 400))
    ctx.clock = lambda: next(ticks)
    wanted = {("movie", 700 + n): (f"Film {n}", 2024) for n in range(6)}
    outcome = trailer_state.Outcome(dry_run=False)

    prepare._make(app.state, ctx, prepare.check(app.state, ctx, by_owner=False), wanted, outcome)

    assert len(outcome.added) == 1 and "the rest wait" in outcome.problems[-1]


def test_the_ai_is_asked_for_a_limited_time_since_it_holds_up_every_plex_write(app, monkeypatch):
    ctx, clock, given = app.context(), [1000.0], {}
    ctx.clock = lambda: clock[0]
    monkeypatch.setattr(choose, "saved_curator", lambda _state, **how: given.update(how))

    outcome = trailer_state.Outcome(dry_run=False)
    choose.choose(app.state, ctx, prepare.check(app.state, ctx, by_owner=False), set(), outcome)

    assert given["wait_s"] == 300
    assert not given["cancelled"]()
    clock[0] += choose._ASK_AI_FOR_S
    assert given["cancelled"]()


def test_a_trailer_library_that_is_given_real_films_is_an_ordinary_one_again(app):
    app.set("requests.watchlist_mode", "off")  # nobody is offered anything, so no clip is ever made
    app.prepare()
    with app.state.sessions() as session:
        assert str(FILMS) in trailer_state.library_keys(session)
    app.server.sections[FILMS].items[777] = FakeMovie(
        777, "A Real Film", 2020, 1, 4242, 8.0, file="/data/trailers/Real/Real.mkv"
    )

    app.prepare()

    with app.state.sessions() as session:
        assert trailer_state.library_keys(session) == {str(TV)}


def _queued_removals(app) -> list[dict]:
    with app.state.sessions() as session:
        return [job.payload for job in session.query(Job).filter_by(kind="row.reconcile")]


def test_real_films_in_a_working_trailer_library_empty_it_and_hand_it_back(app):
    app.prepare()
    assert len(app.clips()) == 2
    (app.films / "Real").mkdir()
    (app.films / "Real" / "Real.mkv").write_bytes(b"a real film")
    app.server.sections[FILMS].items[777] = FakeMovie(
        777, "A Real Film", 2020, 1, 4242, 8.0, file="/data/trailers/Real/Real.mkv"
    )

    result = app.prepare()

    assert "holds other files" in result["detail"]
    assert app.clips() == ["Long Gone (2024) - S00E00.Trailer.mp4"]
    with app.state.sessions() as session:
        assert trailer_state.library_keys(session) == {str(TV)}
        assert {pick.media for pick in session.query(TrailerPick)} == {"show"}
    # No run looks in that library for a trailer row again, so what is there is removed on its own.
    [removal_job] = _queued_removals(app)
    assert removal_job["slug"] == "trailers"
    assert jobs._removals_still_owed(app.state, removal_job) == [(None, {str(FILMS)})]  # everyone's, there only


def test_a_library_that_becomes_a_trailer_library_loses_the_rows_others_built_in_it(app):
    with app.state.sessions() as session:
        for slug, library in (("cosy", FILMS), ("elsewhere", 1)):
            session.add(Collection(slug=slug, name=slug, enabled=True))
            session.add(Delivery(collection_slug=slug, user_slug="alex", library_key=str(library), rating_key=library))
        session.commit()

    app.prepare()
    app.prepare()

    [removal_job] = _queued_removals(app)
    assert removal_job["slug"] == "cosy"
    assert jobs._removals_still_owed(app.state, removal_job)[-1][1] == {str(FILMS)}


def test_one_reason_that_stops_many_clips_is_told_once(app):
    outcome = trailer_state.Outcome(dry_run=False)
    for title in ("Up", "Heat", "Alien"):
        outcome.could_not(title, "Shortlist can't write to this folder.")
    outcome.could_not("Up", "Plex could not match it")

    assert outcome.detail() == (
        "Added 0 and removed 0 clips. Up and 2 more: Shortlist can't write to this folder. Up: Plex could not match it"
    )


def test_a_clip_two_steps_could_not_remove_is_counted_once(app, monkeypatch):
    app.prepare()
    record = _records(app)[FILM]
    clip = files.file_in(MediaType.MOVIE, record.folder)
    (app.films / clip).write_bytes(b"the owner's own file")
    # Another file in the library fails its check, so it is left; with no row on, the clip is also idle.
    _film_library_lists(app, monkeypatch, [f"{record.plex_root}/{clip}", f"{record.plex_root}/family.mp4"])
    with app.state.sessions() as session:
        session.query(Collection).update({"enabled": False})
        trailer_state.update_in_transaction(session, leaving=[str(FILMS)])
        session.commit()

    detail = app.prepare()["detail"]

    assert "Far Away: The file there is not a Shortlist clip" in detail
    assert "and 1 more" not in detail


@pytest.mark.parametrize(
    ("code", "said"),
    [
        (errno.ENOSPC, "The clips folder's disk is full"),
        (errno.EROFS, "The clips folder is read-only"),
        (errno.EACCES, "Shortlist doesn't have permission to change the clips folder"),
    ],
)
def test_what_the_disk_said_is_told_in_plain_words(code, said):
    outcome = trailer_state.Outcome(dry_run=False)

    outcome.could_not("Up", OSError(code, "raw words"), clip=1)

    assert outcome.problems == [f"Up: {said}"]


def _film_library_lists(app, monkeypatch, listed: list[str]) -> None:
    """Have Plex list these files in the film trailer library, whatever is on disk."""
    context = app.context

    def with_listed(**_kwargs):
        ctx = context()
        read = ctx.plex.library_files
        ctx.plex.library_files = lambda key, media: (
            [LibraryFile(file, None, n, ((1, n),)) for n, file in enumerate(listed, 900)]
            if str(key) == str(FILMS)
            else read(key, media)
        )
        return ctx

    monkeypatch.setattr(app.state.run_service, "build_context", with_listed)


def _clear_film_folders(app) -> None:
    app.set("trailers.movie_path", "")
    app.set("trailers.movie_plex_path", "")


def test_a_scan_that_was_lost_after_the_last_delete_is_asked_for_again(app, monkeypatch):
    app.prepare()
    _clear_film_folders(app)
    context = app.context

    def scans_lost(**_kwargs):
        ctx = context()
        ctx.plex.scan_library = MagicMock(side_effect=RuntimeError("Plex is restarting"))
        return ctx

    with monkeypatch.context() as lost:
        lost.setattr(app.state.run_service, "build_context", scans_lost)
        assert "still lists clips" in app.prepare()["detail"]
    assert list(app.films.rglob("*.mp4")) == [] and app.server.sections[FILMS].items

    app.prepare()

    assert not app.server.sections[FILMS].items
    with app.state.sessions() as session:
        assert trailer_state.library_keys(session) == {str(TV)}


def test_a_library_plex_still_lists_deleted_clips_in_is_kept_back_until_they_go(app, monkeypatch):
    app.prepare()
    _clear_film_folders(app)
    listed = [item.file for item in app.server.sections[FILMS].items.values()]
    _film_library_lists(app, monkeypatch, listed)

    result = app.prepare()

    assert "still lists clips" in result["detail"]
    with app.state.sessions() as session:
        assert str(FILMS) in trailer_state.library_keys(session)
    assert _queued_removals(app) == []

    listed.clear()
    app.prepare()

    with app.state.sessions() as session:
        assert trailer_state.library_keys(session) == {str(TV)}
    assert [job["in_sections"] for job in _queued_removals(app)] == [[str(FILMS)]]


def test_the_owner_hears_of_a_library_kept_back_after_the_last_row_is_gone(app, monkeypatch):
    app.prepare()
    with app.state.sessions() as session:
        session.query(Collection).delete()
        session.query(TrailerFile).update({"state": "gone"})
        session.query(TrailerPick).delete()
        session.commit()

    result = app.prepare()  # the fake server still lists both clips, as Plex does until its trash is emptied

    assert "'Trailers' still lists clips" in result["detail"] and not result["quiet"]
    with app.state.sessions() as session:
        assert trailer_state.library_keys(session) == {str(FILMS), str(TV)}


def test_another_tools_trailers_do_not_keep_a_library_back(app, monkeypatch):
    app.prepare()
    _clear_film_folders(app)
    name = "Old Film {tmdb-9} {edition-Trailer}"
    _film_library_lists(app, monkeypatch, [f"/data/other/{name}/{name}.mp4"])

    app.prepare()

    with app.state.sessions() as session:
        assert trailer_state.library_keys(session) == {str(TV)}


def test_a_clip_with_no_record_is_named_to_the_owner_and_not_waited_for(app):
    app.prepare()
    _clear_film_folders(app)
    with app.state.sessions() as session:
        session.query(TrailerFile).filter_by(tmdb_id=FILM).delete()  # a database restored from before the clip
        session.commit()
    waited = []
    context = app.context
    app.state.run_service.build_context = lambda **_kwargs: _with_sleep(context(), waited)

    result = app.prepare()

    assert "still lists clips such as 'Far Away (2024) {tmdb-555001}" in result["detail"]
    assert waited == [] and "Far Away (2024) {tmdb-555001} {edition-Trailer}.mp4" in app.clips()


def test_a_clip_left_in_a_folder_used_before_keeps_the_library_back(app):
    app.prepare()
    with app.state.sessions() as session:
        session.query(TrailerFile).filter_by(tmdb_id=FILM).delete()  # a database restored from before the clip
        session.commit()
    new = app.films / "new"
    new.mkdir()
    (new / files.MARKER).write_text("")
    app.set("trailers.movie_path", str(new))
    app.set("trailers.movie_plex_path", "/data/trailers/new")
    app.prepare()
    _clear_film_folders(app)

    result = app.prepare()

    assert "still lists clips such as 'Far Away" in result["detail"]
    with app.state.sessions() as session:
        assert str(FILMS) in trailer_state.library_keys(session)


def test_the_owner_hears_of_a_library_plex_could_not_read(app, monkeypatch):
    app.prepare()
    _clear_film_folders(app)
    context = app.context

    def failing(**_kwargs):
        ctx = context()
        read = ctx.plex.library_files

        def library_files(key, media):
            if str(key) == str(FILMS):
                raise OSError("Plex answered 500")
            return read(key, media)

        ctx.plex.library_files = library_files
        return ctx

    monkeypatch.setattr(app.state.run_service, "build_context", failing)

    assert "'Trailers' could not be read" in app.prepare()["detail"]
    with app.state.sessions() as session:
        assert str(FILMS) in trailer_state.library_keys(session)


def test_an_uninstall_told_to_stop_starts_no_clip(app):
    app.prepare()
    stop = threading.Event()
    stop.set()

    assert removal.remove_all(app.state, app.context(), stop=stop).removed == []
    assert len(app.clips()) == 2


def _with_sleep(ctx, waited: list):
    ctx.sleep = waited.append
    return ctx


def test_a_slash_at_the_end_of_a_folder_setting_remakes_nothing(app):
    app.prepare()
    app.server.writes.clear()
    app.set("trailers.movie_path", f"{app.films}/")
    app.set("trailers.movie_plex_path", "/data/trailers/")

    app.prepare()

    assert app.server.writes == [] and len(app.clips()) == 2


def test_moving_the_folder_inside_one_library_is_no_reason_to_refuse_it(app):
    app.prepare()
    new = app.films / "new"
    new.mkdir()
    (new / files.MARKER).write_text("")
    app.set("trailers.movie_path", str(new))
    app.set("trailers.movie_plex_path", "/data/trailers/new")

    assert prepare.check(app.state, app.context(), by_owner=False)[MediaType.MOVIE].ok


def test_deleting_the_last_trailer_row_leaves_no_library_marked(app):
    app.set("requests.watchlist_mode", "off")
    app.prepare()
    with app.state.sessions() as session:
        session.query(Collection).delete()
        session.commit()

    app.prepare()

    with app.state.sessions() as session:
        assert trailer_state.library_keys(session) == frozenset()


def test_a_clip_that_was_ready_stays_on_record_when_another_file_joins_it(app):
    app.prepare()
    with app.state.sessions() as session:
        record = session.query(TrailerFile).filter_by(tmdb_id=FILM).one()
        record.state = "new"
        (app.films / record.folder / "Far Away (2024).mkv").write_bytes(b"a real film")
        session.commit()

    result = app.prepare()

    assert "already in the folder" in result["detail"] or "holds other files" in result["detail"]
    assert _records(app)[FILM].state == "new"


def test_a_clip_whose_first_pass_stopped_early_stays_on_record_when_its_next_write_is_refused(app):
    app.prepare()
    with app.state.sessions() as session:
        record = session.query(TrailerFile).filter_by(tmdb_id=FILM).one()
        record.state, record.rating_key = "new", None  # written, but never matched
        (app.films / record.folder / "notes.nfo").write_text("")
        session.commit()

    app.prepare()

    assert _records(app)[FILM].state == "new"


@pytest.mark.parametrize("how", ["switched off", "deleted"])
def test_with_no_trailer_row_on_every_clip_goes_at_once(app, how):
    app.prepare()
    real = app.films / "A Real Film (2020)"
    real.mkdir()
    (real / "A Real Film (2020).mkv").write_bytes(b"a real film")
    with app.state.sessions() as session:
        rows = session.query(Collection)
        rows.delete() if how == "deleted" else rows.update({"enabled": False})
        session.commit()

    app.prepare()

    assert app.clips() == []
    assert (real / "A Real Film (2020).mkv").read_bytes() == b"a real film"
    assert {r.state for r in _records(app).values()} == {"gone"}


def test_in_safe_mode_switching_the_last_trailer_row_off_deletes_no_clip(app):
    app.prepare()
    with app.state.sessions() as session:
        session.query(Collection).update({"enabled": False})
        session.commit()
    app.safe_mode = True

    result = app.prepare()

    assert len(app.clips()) == 2 and "Would add 0 and remove 2" in result["detail"]


def test_while_another_trailer_row_is_on_a_clip_is_kept_for_fourteen_days(app):
    app.prepare()
    with app.state.sessions() as session:
        session.query(Collection).update({"enabled": False})
        session.add(Collection(slug="trailers2", name="More trailers", size=15, trailer_row=True, media="both"))
        session.commit()
        session.query(MissingPick).delete()
        session.commit()

    app.prepare()

    assert len(app.clips()) == 2


def _rewordings(app) -> list[tuple[str, bool]]:
    with app.state.sessions() as session:
        events = session.query(Event).filter_by(scope="trailers.reword").all()
        return sorted((event.message["title"], event.message["dry_run"]) for event in events)


def test_new_words_reach_the_clips_in_place_without_adding_or_removing_one(app):
    app.prepare()
    before = {tmdb_id: (record.rating_key, record.made_at) for tmdb_id, record in _records(app).items()}
    app.set("trailers.clip_heading", "Not here yet")
    scans = len(app.server.scans)

    result = app.prepare()

    video = card.clip(card.card_from("Not here yet", ""))
    assert [path.read_bytes() == video for root in (app.films, app.tv) for path in root.rglob("*.mp4")] == [True, True]
    assert result["detail"].startswith("Added 0 and removed 0 clips. Changed the words on 2")
    assert not result["quiet"]
    assert {tmdb_id: (record.rating_key, record.made_at) for tmdb_id, record in _records(app).items()} == before
    assert len(app.server.scans) == scans + 2
    assert _rewordings(app) == [("Far Away", False), ("Long Gone", False)]
    assert app.prepare()["quiet"]


def test_safe_mode_leaves_the_words_of_a_clip_as_they_are(app):
    app.prepare()
    app.set("trailers.clip_heading", "Not here yet")
    app.safe_mode = True

    result = app.prepare()

    assert "Would change the words on 2" in result["detail"]
    assert _rewordings(app) == [("Far Away", True), ("Long Gone", True)]
    standard = files.CLIP.read_bytes()
    assert {path.read_bytes() for root in (app.films, app.tv) for path in root.rglob("*.mp4")} == {standard}


def test_a_clip_nobody_was_offered_this_time_gets_the_new_words_too(app):
    app.prepare()
    with app.state.sessions() as session:
        session.query(MissingPick).delete()
        session.query(TrailerPick).delete()
        session.commit()
    app.set("trailers.clip_heading", "Not here yet")

    app.prepare()

    video = card.clip(card.card_from("Not here yet", ""))
    assert [path.read_bytes() == video for root in (app.films, app.tv) for path in root.rglob("*.mp4")] == [True, True]


def test_a_clip_that_cannot_be_made_leaves_the_ones_in_place_alone(app, monkeypatch):
    app.set("trailers.clip_heading", "Not here yet")
    app.prepare()
    monkeypatch.setattr(card, "_encode", MagicMock(side_effect=ValueError("no encoder")))
    card.clip.cache_clear()
    before = {path: path.read_bytes() for root in (app.films, app.tv) for path in root.rglob("*.mp4")}

    result = app.prepare()

    assert "could not be made" in result["detail"]
    assert len(before) == 2 and files.CLIP.read_bytes() not in before.values()
    assert {path: path.read_bytes() for path in before} == before


def test_words_that_cannot_be_made_into_a_clip_use_the_standard_one_and_say_so(app, monkeypatch):
    app.set("trailers.clip_heading", "Not here yet")
    monkeypatch.setattr(card, "_encode", MagicMock(side_effect=ValueError("no encoder")))
    card.clip.cache_clear()

    result = app.prepare()

    assert "could not be made" in result["detail"]
    standard = files.CLIP.read_bytes()
    assert {path.read_bytes() for root in (app.films, app.tv) for path in root.rglob("*.mp4")} == {standard}


@pytest.mark.parametrize("safe_mode", [False, True])
def test_a_clip_on_its_way_out_is_not_given_the_new_words_first(app, safe_mode):
    app.prepare()
    with app.state.sessions() as session:
        session.query(Collection).filter(Collection.trailer_row).update({"enabled": False})
        session.commit()
    app.set("trailers.clip_heading", "Not here yet")
    app.safe_mode = safe_mode

    result = app.prepare()

    assert "remove 2" in result["detail"] or "removed 2" in result["detail"]
    assert "the words" not in result["detail"]
    assert _rewordings(app) == []
    assert len(app.clips()) == (2 if safe_mode else 0)


def test_a_stop_part_way_through_new_words_still_records_the_clips_that_changed(app, monkeypatch):
    app.prepare()
    app.set("trailers.clip_heading", "Not here yet")
    renew, done = files.renew, []

    def stop_at_the_second(*args):
        if done:
            raise RuntimeError("stopped")
        done.append(args)
        return renew(*args)

    with monkeypatch.context() as patched:
        patched.setattr(files, "renew", stop_at_the_second)
        with pytest.raises(RuntimeError):
            app.prepare()
    assert len(_rewordings(app)) == 1

    app.prepare()

    assert _rewordings(app) == [("Far Away", False), ("Long Gone", False)]


def test_half_a_clip_a_failing_share_kept_is_removed_later(app, monkeypatch):
    unlink = Path.unlink

    def full(self, _target):
        raise OSError("No space left on device")

    def stuck(self, missing_ok=False):
        if self.suffix == ".part":
            raise OSError("Stale file handle")
        unlink(self, missing_ok=missing_ok)

    with monkeypatch.context() as patched:
        patched.setattr(Path, "replace", full)
        patched.setattr(Path, "unlink", stuck)
        app.prepare()
    halves = [path for root in (app.films, app.tv) for path in root.rglob("*.part")]
    assert len(halves) == 2
    assert {record.state for record in _records(app).values()} == {"new"}

    with app.state.sessions() as session:
        session.query(Collection).filter(Collection.trailer_row).update({"enabled": False})
        session.commit()
    app.prepare()

    assert [path for root in (app.films, app.tv) for path in root.rglob("*.part")] == []
    assert {record.state for record in _records(app).values()} == {"gone"}
