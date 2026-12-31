"""`trailers.prepare` against the fake server and a real media folder."""

from __future__ import annotations

import asyncio
import errno
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import MediaType, RowSpec
from shortlist.engine.pipeline import run as engine_run
from shortlist.server.db.models import (
    Collection,
    CollectionUserOverride,
    Event,
    Job,
    MissingPick,
    PickOffer,
    TrailerFile,
    TrailerPick,
    User,
    WatchlistTitle,
)
from shortlist.server.services import jobs
from shortlist.server.services.trailers import card, files, prepare, removal
from shortlist.server.services.trailers import ledger as trailer_ledger
from shortlist.server.services.trailers import state as trailer_state
from tests.integration.engine.engine_vs_fake_support import clients, roster
from tests.integration.trailers.prepare_support import (
    CLIPS,
    FILM,
    FILMS,
    SHOW,
    TV,
    trailer_rows,
)
from tests.integration.trailers.trailer_support import plays

FILM_CLIP = "Far Away (2024) {tmdb-555001} {edition-Trailer}.mp4"
SHOW_CLIP = "Long Gone (2024) - S00E00.Trailer.mp4"
FILM_FOLDER = "Far Away (2024) {tmdb-555001} {edition-Trailer}"


def _picks(app) -> set[tuple[int, int]]:
    with app.state.sessions() as session:
        return {(p.user_id, p.tmdb_id) for p in session.query(TrailerPick)}


def _age(app, days: int) -> None:
    then = datetime.now(UTC) - timedelta(days=days)
    with app.state.sessions() as session:
        for record in session.query(TrailerFile):
            record.last_used_at = then
        session.commit()


def _rows_off(app) -> None:
    with app.state.sessions() as session:
        session.query(Collection).filter(Collection.trailer_row).update({"enabled": False})
        session.commit()


def _setup(app) -> trailer_state.Setup:
    with app.state.sessions() as session:
        return trailer_state.setup_of(session)


def _make(app, wanted, *, ctx=None):
    """One call of the job's writing step, for titles nobody had to choose."""
    ctx = ctx or app.context()
    outcome = trailer_state.Outcome(dry_run=False)
    ready = prepare._ready_libraries(app.state, ctx, _setup(app), outcome)
    prepare._make(app.state, ctx, _setup(app), ready, wanted, outcome)
    return outcome


def _six_films() -> dict:
    return {("movie", 700 + n): (f"Film {n}", 2024) for n in range(6)}


def test_one_clip_per_title_is_written_dated_and_labelled_however_many_people_want_it(app):
    result = app.prepare()

    assert app.clips() == [FILM_CLIP, SHOW_CLIP], result
    assert len(_picks(app)) == 6
    assert {r.state for r in app.records().values()} == {"ready"}
    film = app.clip_item(FILM)
    assert film.added_at == 946684800 and film.originally_available_at == "" and film.labels == ["trailer-placeholder"]
    # The show, its season and its episode are each dated; the label goes on the show.
    assert app.clip_item(SHOW).labels == ["trailer-placeholder"]
    dated = [key for key, edit in app.server.item_edits.items() if edit.get("addedAt.locked") == "1"]
    assert len(dated) == 4
    film_edits = app.server.item_edits[film.rating_key]
    assert film_edits["originallyAvailableAt.value"] == "1900-01-01" and film_edits["year.value"] == "2024"
    assert film_edits["titleSort.value"] == "zzz Far Away" and film_edits["rating.value"] == ""
    assert app.server.scans == [(FILMS, f"{CLIPS}/films"), (TV, f"{CLIPS}/tv")]
    with app.state.sessions() as session:
        assert session.query(Event).filter(Event.scope == "trailers.add").count() == 2


def test_a_person_with_their_own_row_size_is_offered_that_many(app):
    """Any person's own setting on any row used to stop every clip from being made."""
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        fewer, same, *_ = [user_id for (user_id,) in session.query(User.id).order_by(User.id)]
        session.add(CollectionUserOverride(collection_id=row.id, user_id=fewer, row_size=1))
        session.add(CollectionUserOverride(collection_id=row.id, user_id=same, recent_count=5))
        session.commit()

    app.prepare()

    held = [user_id for user_id, _tmdb_id in _picks(app)]
    assert held.count(fewer) == 1
    assert held.count(same) == 2


def test_a_second_pass_writes_nothing(app):
    app.prepare()
    app.server.writes.clear()

    result = app.prepare()

    assert app.server.writes == [] and result["quiet"]


def test_plex_matching_the_wrong_title_removes_the_clip_and_records_why(app):
    app.server.sections[FILMS].scan_matches[FILM_FOLDER] = 12

    result = app.prepare()

    assert "different title" in result["detail"]
    assert app.records()[FILM].state == "failed"
    assert app.clips() == [SHOW_CLIP]
    assert not any(item.labels for item in app.server.sections[FILMS].items.values())
    app.server.writes.clear()
    app.server.scans.clear()
    app.prepare()
    assert app.clips() == [SHOW_CLIP]
    # It is not written again for the people who had chosen it either.
    assert app.server.writes == [] and {tmdb_id for _user, tmdb_id in _picks(app)} == {SHOW}


def test_a_title_plex_matched_wrongly_is_left_for_two_weeks(app):
    app.server.sections[FILMS].scan_matches[FILM_FOLDER] = 12
    app.prepare()
    app.server.sections[FILMS].scan_matches.clear()

    _age(app, 2)
    app.prepare()
    assert app.records()[FILM].state == "failed"

    _age(app, 15)
    app.prepare()
    assert app.records()[FILM].state == "ready"


def test_a_title_plex_already_has_is_not_given_a_clip(app):
    app.prepare()
    app.arrives(FILMS, "Third", 555003)

    outcome = _make(app, {("movie", 555003): ("Third", 2024)})

    assert "Plex already has the title" in outcome.problems[0]
    assert app.records()[555003].state == "failed"
    assert "Third (2024) {tmdb-555003} {edition-Trailer}.mp4" not in app.clips()


def test_a_crash_between_the_record_and_the_file_is_finished_next_time(app, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(files, "write", MagicMock(side_effect=RuntimeError("stopped")))
        with pytest.raises(RuntimeError):
            app.prepare()
    assert [r.state for r in app.records().values()] == ["new"] and app.clips() == []

    app.prepare()

    assert {r.state for r in app.records().values()} == {"ready"}
    assert len(app.clips()) == 2


def test_a_crash_after_the_file_and_before_the_label_is_finished_next_time(app, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(prepare, "_finish", MagicMock(side_effect=RuntimeError("stopped")))
        with pytest.raises(RuntimeError):
            app.prepare()
    assert [r.state for r in app.records().values()] == ["new"]
    assert app.records()[FILM].rating_key is not None

    app.prepare()

    assert {r.state for r in app.records().values()} == {"ready"}
    assert app.clip_item(FILM).labels == ["trailer-placeholder"]
    assert len(app.clips()) == 2


def test_safe_mode_writes_no_file_and_nothing_on_plex_and_says_what_it_would_do(app):
    app.safe_mode = True

    result = app.prepare()

    assert "Would add 2" in result["detail"] and "Far Away" in result["detail"]
    assert app.clips() == [] and app.server.writes == [] and app.server.scans == []
    assert app.folders(FILMS) == ["/plexmedia/Movies"]
    assert app.records() == {} and _picks(app) == set()


def test_a_folder_out_of_reach_stops_that_kind_and_touches_nothing(app):
    app.prepare()
    (app.films / files.MARKER).unlink()
    _age(app, 30)

    result = app.prepare()

    assert "may not be connected" in result["detail"]
    assert FILM_CLIP in app.clips() and app.records()[FILM].state == "ready"
    assert not (app.films / files.MARKER).exists()


def test_someone_the_library_is_not_shared_with_gets_nothing_and_is_counted(app):
    plextv = clients(app.server, app.pms_url)[1]
    outsider = roster(plextv)[-1]
    app.server.users[outsider.plex_account_id].shared_sections = {99}

    app.prepare()

    assert app.user_id(outsider.username) not in {user for user, _ in _picks(app)}
    assert app.saved()["no_access"] == 1


def test_a_library_that_is_not_ready_says_nothing_about_who_can_open_it(app):
    for root in (app.films, app.tv):
        (root / files.MARKER).unlink()

    app.prepare()

    assert app.saved()["no_access"] == 0


def test_libraries_that_cannot_be_read_add_and_remove_nothing(app, monkeypatch):
    app.prepare()
    _rows_off(app)
    monkeypatch.setattr(prepare, "owned_titles", lambda *_a, **_k: None)

    with pytest.raises(RuntimeError, match="could not be read"):
        app.prepare()

    assert len(app.clips()) == 2


def test_a_title_that_arrives_leaves_the_row_and_loses_its_clip_at_once(app):
    app.prepare()
    app.arrives(FILMS, "Far Away", FILM)

    app.prepare()

    assert FILM not in {tmdb_id for _, tmdb_id in _picks(app)}
    assert app.clips() == [SHOW_CLIP]
    assert app.records()[FILM].state == "gone"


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
    assert not (app.films / FILM_FOLDER).exists()


def test_switching_watchlist_requests_off_empties_the_row(app):
    app.prepare()
    app.set("requests.watchlist_mode", "off")

    result = app.prepare()

    assert _picks(app) == set()
    assert "the Titles to ask for row is emptied" in result["detail"]


def test_a_title_someone_added_to_their_watchlist_leaves_their_row_and_nobody_elses(app):
    app.prepare()
    person = app.user_id(sorted(u.username for u in roster(clients(app.server, app.pms_url)[1]))[0])
    with app.state.sessions() as session:
        session.add(WatchlistTitle(user_id=person, tmdb_id=FILM, media="movie", title="Far Away"))
        session.commit()
    before = _picks(app)

    app.prepare()

    assert before - _picks(app) == {(person, FILM)}


@pytest.mark.parametrize("order", [{}, {"sorted_by": "plex", "pick_order": "shuffle"}], ids=["shortlist", "plex"])
def test_each_person_gets_only_their_own_trailer_row_and_the_offer_is_recorded_after_delivery(app, order):
    plextv = clients(app.server, app.pms_url)[1]
    people = roster(plextv)
    with app.state.sessions() as session:
        # Only the first person wants the show.
        session.query(MissingPick).filter(
            MissingPick.media == "show", MissingPick.user_id != app.user_id(people[0].username)
        ).delete()
        session.commit()
    app.prepare()
    with app.state.sessions() as session:
        assert session.query(PickOffer).count() == 0

    ctx = app.context()
    with app.state.sessions() as session:
        [row] = trailer_rows(session)
        ctx.trailer_ledger = trailer_ledger.load(session)
    ctx.config.rows = [RowSpec(slug=row.slug, name_template="Trailers", size=15, trailer_row=True, **order)]
    ctx.config.rows_defined = True
    ctx.config.min_history = 0
    users = roster(ctx.plextv)
    for user in users:
        user.slug = user.username

    report = engine_run(ctx, users)

    assert report.ok, [u.error for u in report.users]
    rows = list(app.server.collections.values())
    assert {c.smart_ids is not None for c in rows} == {bool(order)}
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


def _start_rows(app) -> AsyncMock:
    """Run the job the way the queue does."""
    app.state.run_service.start_run = AsyncMock()
    asyncio.run(jobs._HANDLERS["trailers.prepare"](app.state, {}))
    return app.state.run_service.start_run


def test_the_first_clips_start_the_rows_run_and_later_ones_do_not(app):
    with app.state.sessions() as session:
        [row] = trailer_rows(session)

    _start_rows(app).assert_awaited_once_with(trigger="manual", dry_run=False, collection_ids=[row.id])

    assert app.saved()["first"] is False
    _start_rows(app).assert_not_awaited()


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_pass_brings_the_suggestions_up_to_date_once_the_clips_are_ready(app, monkeypatch, dry_run):
    ready: list[set[str]] = []
    monkeypatch.setattr(
        prepare.suggestions, "sync", lambda state: ready.append({r.state for r in app.records().values()})
    )
    app.safe_mode = dry_run

    app.prepare()

    assert ready == ([] if dry_run else [{"ready"}])


def test_suggestions_that_cannot_be_updated_do_not_fail_the_pass(app, monkeypatch):
    monkeypatch.setattr(prepare.suggestions, "sync", MagicMock(side_effect=RuntimeError("database is locked")))

    app.prepare()

    assert app.clips() == [FILM_CLIP, SHOW_CLIP]


def test_a_row_turned_on_before_anything_was_missing_is_made_after_the_next_run(app):
    with app.state.sessions() as session:
        session.query(MissingPick).delete()
        session.query(Job).delete()
        session.commit()

    _start_rows(app).assert_not_awaited()

    assert app.saved()["first"] is True
    prepare.queue_first(app.state)
    with app.state.sessions() as session:
        assert [kind for (kind,) in session.query(Job.kind)] == ["trailers.choose"]
        session.query(Job).delete()
        trailer_state.update_in_transaction(session, first=False)
        session.commit()
    prepare.queue_first(app.state)
    with app.state.sessions() as session:
        assert session.query(Job).count() == 0


def test_a_busy_plex_is_waited_for_and_the_titles_are_not_chosen_again(app, monkeypatch):
    for section in app.server.sections.values():
        section.scanning, section.match_delay = True, 10**6

    with pytest.raises(jobs.JobPostponed, match="has not listed 2 clips"):
        app.prepare()

    assert {r.state for r in app.records().values()} == {"new"} and len(app.clips()) == 2
    assert app.saved()["waiting"] == 2
    for section in app.server.sections.values():
        section.scanning = False
        for item in section.items.values():
            item.unmatched = 0
    monkeypatch.setattr(prepare, "choose", lambda *_: pytest.fail("chose titles again"))

    app.prepare()

    assert {r.state for r in app.records().values()} == {"ready"}
    assert app.saved()["waiting"] == 0 and app.saved()["last"]["added"] == 2


def _never_listed(app, monkeypatch) -> None:
    monkeypatch.setattr(PlexClient, "scan_folder", lambda *_: None)
    monkeypatch.setattr(PlexClient, "scan_library", lambda *_: None)


def test_a_title_plex_was_too_slow_to_list_is_tried_again_two_days_later(app, monkeypatch):
    with monkeypatch.context() as slow:
        _never_listed(app, slow)
        result = app.prepare()
    assert "did not list the title in time" in result["detail"]
    assert {r.state for r in app.records().values()} == {"later"} and app.clips() == []
    app.prepare()
    assert app.clips() == []

    _age(app, 2)
    app.prepare()

    assert len(app.clips()) == 2


def test_plex_matching_nothing_ends_the_wait_and_condemns_no_title(app):
    app.server.sections[FILMS].scan_matches.update(
        {
            files.folder_name(MediaType.MOVIE, name, year, tmdb_id): None
            for (_, tmdb_id), (name, year) in _six_films().items()
        }
    )

    outcome = _make(app, _six_films())

    assert "could not match the title" in outcome.problems[0] and "and 5 more" in outcome.problems[0]
    assert {r.state for r in app.records().values()} == {"later"}
    assert app.clips() == []


def test_a_film_library_that_matches_nothing_does_not_stop_the_tv_clips(app):
    app.server.sections[FILMS].scan_matches[FILM_FOLDER] = None

    outcome = _make(app, {("movie", FILM): ("Far Away", 2024), ("show", SHOW): ("Long Gone", 2024)})

    assert outcome.added == ["Long Gone"]


def test_three_writes_failing_in_a_row_leave_the_rest_of_that_library_for_next_time(app, monkeypatch):
    write = MagicMock(side_effect=OSError(errno.ENOSPC, "No space left on device"))
    monkeypatch.setattr(files, "write", write)

    outcome = _make(app, _six_films())

    assert write.call_count == 3
    assert "3 in a row failed" in outcome.problems[-1]
    assert app.clips() == []


def test_an_uninstall_deletes_every_clip_and_a_preview_deletes_none(app):
    app.prepare()
    app.safe_mode = True
    assert sorted(removal.remove_all(app.state, app.context()).removed) == ["Far Away", "Long Gone"]
    assert len(app.clips()) == 2 and app.folders(FILMS)[-1] == f"{CLIPS}/films"

    app.safe_mode = False
    outcome = removal.remove_all(app.state, app.context())

    assert len(outcome.removed) == 2 and outcome.problems == []
    assert app.clips() == []
    assert {r.state for r in app.records().values()} == {"gone"}
    assert app.folders(FILMS) == ["/plexmedia/Movies"] and app.folders(TV) == ["/plexmedia/TV"]


def test_an_uninstall_told_to_stop_starts_no_clip(app):
    app.prepare()
    stop = threading.Event()
    stop.set()

    assert removal.remove_all(app.state, app.context(), stop=stop).removed == []
    assert len(app.clips()) == 2


def test_each_clips_folder_is_scanned_once_after_the_last_delete(app, monkeypatch):
    """A scan between two deletes in one second leaves the second clip listed for good (measured on PMS 1.43.6)."""
    app.prepare()
    with app.state.sessions() as session:
        film = session.query(TrailerFile).filter_by(tmdb_id=FILM).one()
        copied = {c.name: getattr(film, c.name) for c in TrailerFile.__table__.columns if c.name != "id"}
        for tmdb_id in (901, 902):
            session.add(TrailerFile(**copied | {"tmdb_id": tmdb_id}))
        session.commit()
    done: list = []
    delete = removal.files.delete
    monkeypatch.setattr(removal.files, "delete", lambda *clip: done.append("delete") or delete(*clip))
    ctx = app.context()
    monkeypatch.setattr(ctx.plex, "scan_folder", lambda key, path: done.append((key, path)))
    # A folder already owed a scan by an earlier step is asked once too.
    owed = trailer_state.Outcome(dry_run=False, unscanned={(str(FILMS), f"{CLIPS}/films")})

    removal.remove_all(app.state, ctx, owed)

    assert done == ["delete"] * 4 + [(str(FILMS), f"{CLIPS}/films"), (str(TV), f"{CLIPS}/tv")]


def test_a_scan_that_was_lost_after_the_delete_is_asked_for_again(app, monkeypatch):
    app.prepare()
    _rows_off(app)
    with monkeypatch.context() as lost:
        lost.setattr(PlexClient, "scan_folder", MagicMock(side_effect=RuntimeError("Plex is restarting")))
        assert "still lists its clip" in app.prepare()["detail"]
    assert app.clips() == [] and {r.state for r in app.records().values()} == {"leaving"}

    app.prepare()

    assert {r.state for r in app.records().values()} == {"gone"}


def test_a_library_deleted_in_plex_does_not_keep_an_unreachable_clip_on_record(app):
    app.prepare()
    del app.server.sections[FILMS]
    (app.films / files.MARKER).unlink()
    _rows_off(app)

    result = app.prepare()

    assert "Plex no longer has the library" in result["detail"]
    assert app.records()[FILM].state == "gone"


def test_one_reason_that_stops_many_clips_is_told_once():
    outcome = trailer_state.Outcome(dry_run=False)
    for title in ("Up", "Heat", "Alien"):
        outcome.could_not(title, "Shortlist can't write to this folder.")
    outcome.could_not("Up", "Plex could not match it")

    assert outcome.detail() == (
        "Added 0 and removed 0 clips. Up and 2 more: Shortlist can't write to this folder. Up: Plex could not match it"
    )


def test_a_clip_two_steps_could_not_remove_is_counted_once(app):
    app.prepare()
    record = app.records()[FILM]
    (app.films / files.file_in(MediaType.MOVIE, record.folder)).write_bytes(b"the owner's own file")
    with app.state.sessions() as session:
        # In the wrong library now, and with no row on it is idle too.
        session.query(TrailerFile).filter_by(tmdb_id=FILM).one().section_key = str(TV)
        session.commit()
    _rows_off(app)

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


def test_a_clip_that_was_ready_stays_on_record_when_another_file_joins_it(app):
    app.prepare()
    record = app.records()[FILM]
    del app.server.sections[FILMS].items[record.rating_key]  # so the clip is written again
    (app.films / record.folder / "Far Away (2024).mkv").write_bytes(b"a real film")

    result = app.prepare()

    assert "already in the folder" in result["detail"]
    assert app.records()[FILM].state == "new"


def _stopped(*_args, **_kwargs):
    raise SystemExit


def test_a_clip_whose_first_pass_stopped_early_stays_on_record_when_its_next_write_is_refused(app, monkeypatch):
    with monkeypatch.context() as patched:
        patched.setattr(prepare, "_collect", _stopped)  # written, but never matched
        with pytest.raises(SystemExit):
            app.prepare()
    (app.films / app.records()[FILM].folder / "notes.nfo").write_text("")

    app.prepare()

    assert app.records()[FILM].state == "new"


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
    assert {r.state for r in app.records().values()} == {"gone"}


def test_in_safe_mode_switching_the_last_trailer_row_off_deletes_no_clip(app):
    app.prepare()
    _rows_off(app)
    app.safe_mode = True

    result = app.prepare()

    assert len(app.clips()) == 2 and "Would add 0 and remove 2" in result["detail"]


def test_while_another_trailer_row_is_on_a_clip_is_kept_for_fourteen_days(app):
    app.prepare()
    _rows_off(app)
    with app.state.sessions() as session:
        session.add(Collection(slug="trailers2", name="More trailers", size=15, trailer_row=True, media="both"))
        session.query(MissingPick).delete()
        session.commit()

    app.prepare()

    assert len(app.clips()) == 2


def _rewordings(app) -> list[tuple[str, bool]]:
    with app.state.sessions() as session:
        events = session.query(Event).filter_by(scope="trailers.reword").all()
        return sorted((event.message["title"], event.message["dry_run"]) for event in events)


def _videos(app) -> list[Path]:
    return sorted(app.media.rglob("*.mp4"))


def test_new_words_reach_the_clips_in_place_without_adding_or_removing_one(app):
    app.prepare()
    before = {tmdb_id: (record.rating_key, record.made_at) for tmdb_id, record in app.records().items()}
    app.set("trailers.clip_heading", "Not here yet")
    scans = len(app.server.scans)

    result = app.prepare()

    video = card.clip(card.card_from("Not here yet", ""))
    assert [plays(path, video) for path in _videos(app)] == [True, True]
    assert result["detail"].startswith("Added 0 and removed 0 clips. Changed the words on 2")
    assert not result["quiet"]
    assert {tmdb_id: (record.rating_key, record.made_at) for tmdb_id, record in app.records().items()} == before
    assert len(app.server.scans) == scans + 2
    assert _rewordings(app) == [("Far Away", False), ("Long Gone", False)]
    assert app.prepare()["quiet"]


def test_safe_mode_keeps_the_first_rows_for_when_it_is_off(app):
    app.prepare()
    with app.state.sessions() as session:
        trailer_state.update_in_transaction(session, first=True)
        session.commit()
    app.safe_mode = True

    result = app.prepare()

    assert "start_rows" not in result and app.saved()["first"] is True


def test_safe_mode_leaves_the_words_of_a_clip_as_they_are(app):
    app.prepare()
    app.set("trailers.clip_heading", "Not here yet")
    app.safe_mode = True

    result = app.prepare()

    assert "Would change the words on 2" in result["detail"]
    assert _rewordings(app) == [("Far Away", True), ("Long Gone", True)]
    assert [plays(path, files.CLIP.read_bytes()) for path in _videos(app)] == [True, True]


def test_a_clip_nobody_was_offered_this_time_gets_the_new_words_too(app):
    app.prepare()
    with app.state.sessions() as session:
        session.query(MissingPick).delete()
        session.query(TrailerPick).delete()
        session.commit()
    app.set("trailers.clip_heading", "Not here yet")

    app.prepare()

    video = card.clip(card.card_from("Not here yet", ""))
    assert [plays(path, video) for path in _videos(app)] == [True, True]


def test_a_clip_that_cannot_be_made_leaves_the_ones_in_place_alone(app, monkeypatch):
    app.set("trailers.clip_heading", "Not here yet")
    app.prepare()
    monkeypatch.setattr(card, "_encode", MagicMock(side_effect=ValueError("no encoder")))
    card.clip.cache_clear()
    before = {path: path.read_bytes() for path in _videos(app)}

    result = app.prepare()

    assert "could not be made" in result["detail"]
    assert [plays(path, files.CLIP.read_bytes()) for path in before] == [False, False]
    assert {path: path.read_bytes() for path in before} == before


def test_words_that_cannot_be_made_into_a_clip_use_the_standard_one_and_say_so(app, monkeypatch):
    app.set("trailers.clip_heading", "Not here yet")
    monkeypatch.setattr(card, "_encode", MagicMock(side_effect=ValueError("no encoder")))
    card.clip.cache_clear()

    result = app.prepare()

    assert "could not be made" in result["detail"]
    assert [plays(path, files.CLIP.read_bytes()) for path in _videos(app)] == [True, True]


@pytest.mark.parametrize("safe_mode", [False, True])
def test_a_clip_on_its_way_out_is_not_given_the_new_words_first(app, safe_mode):
    app.prepare()
    _rows_off(app)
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
    assert len(list(app.media.rglob("*.part"))) == 2
    assert {record.state for record in app.records().values()} == {"new"}

    _rows_off(app)
    app.prepare()

    assert list(app.media.rglob("*.part")) == []
    assert {record.state for record in app.records().values()} == {"gone"}


def test_nothing_is_prepared_while_the_row_has_never_been_on(server_app):
    result = server_app.prepare()

    assert result["quiet"] and "off" in result["detail"]
    assert server_app.server.writes == []
