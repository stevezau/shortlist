"""A real title arrives: its clip goes at once, and the item Plex put the title in gets its fields back."""

from __future__ import annotations

import pytest

from shortlist.server.db.models import Event, Job, RequestCandidate, TrailerFile, TrailerPick
from shortlist.server.services import jobs
from shortlist.server.services.trailers import prepare
from shortlist.server.services.trailers import state as trailer_state
from tests.fakes.fake_plex import FakeMovie
from tests.integration.trailers.prepare_support import FILM, FILMS, SHOW, TV


def _queued(app) -> list[dict]:
    with app.state.sessions() as session:
        return [job.payload for job in session.query(Job).filter_by(kind="trailers.remove")]


def _events(app, scope: str) -> list[int]:
    with app.state.sessions() as session:
        return [e.message["tmdb_id"] for e in session.query(Event).filter_by(scope=scope)]


@pytest.mark.parametrize(("section", "title", "tmdb_id"), [(FILMS, "Far Away", FILM), (TV, "Long Gone", SHOW)])
def test_a_title_landing_in_the_clips_item_removes_the_clip_and_unlocks_the_item(app, section, title, tmdb_id):
    app.prepare()
    record = app.records()[tmdb_id]
    item = app.clip_item(tmdb_id)
    assert item.labels == ["trailer-placeholder"] and item.added_at == 946684800
    real = app.arrives(section, title, tmdb_id)
    assert app.server.item(record.rating_key) is item  # Plex put it in the clip's own item

    jobs._HANDLERS["library.update"](app.state, {"sections": {str(section): [record.rating_key]}})
    [payload] = _queued(app)
    jobs._HANDLERS["trailers.remove"](app.state, payload)

    assert len(app.clips()) == 1
    assert real.is_file()
    assert app.server.item(record.rating_key) is item and item.labels == []
    assert item.added_at > 946684800
    edits = app.server.item_edits[record.rating_key]
    assert {edits[f"{name}.locked"] for name in ("addedAt", "titleSort", "rating", "label", "year")} == {"0"}
    refreshed = [
        path for _, _, path, _ in app.server.writes if path == f"/library/metadata/{record.rating_key}/refresh"
    ]
    assert len(refreshed) == 1
    assert app.records()[tmdb_id].state == "gone" and app.records()[tmdb_id].rating_key is None
    assert _events(app, "trailers.remove") == [tmdb_id] and _events(app, "trailers.release") == [tmdb_id]


def test_a_title_in_an_item_of_its_own_removes_the_clip_too(app):
    """With Plex Pass the real film is a second item."""
    app.prepare()
    key = app.records()[FILM].rating_key
    app.server.add_item(FILMS, FakeMovie(777, "Far Away", 2024, 1_800_000_000, FILM, 8.0))

    jobs._HANDLERS["library.update"](app.state, {"sections": {str(FILMS): [777]}})
    jobs._HANDLERS["trailers.remove"](app.state, _queued(app)[0])

    assert app.clips() == ["Long Gone (2024) - S00E00.Trailer.mp4"]
    assert app.server.item(key) is None and app.server.item(777) is not None
    assert _events(app, "trailers.release") == []


def test_nothing_is_queued_while_no_clips_title_has_arrived(app):
    app.prepare()

    jobs._HANDLERS["library.update"](app.state, {"sections": {str(FILMS): [app.records()[FILM].rating_key]}})

    assert _queued(app) == []


def test_nothing_is_queued_while_shortlist_is_paused(app):
    app.prepare()
    app.arrives(FILMS, "Far Away", FILM)
    app.set("paused_all", True)

    prepare.queue_arrivals(app.state)

    assert _queued(app) == []


def test_a_removal_queued_before_a_pause_waits_for_the_next_preparation(app):
    app.prepare()
    app.arrives(FILMS, "Far Away", FILM)
    app.set("paused_all", True)
    app.server.writes.clear()

    prepare.run_remove(app.state, {"arrived": [["movie", FILM]]})
    assert len(app.clips()) == 2 and app.server.writes == []

    app.set("paused_all", False)
    app.prepare()
    assert app.records()[FILM].state == "gone"


@pytest.mark.parametrize(("status", "clips"), [("rejected", 1), ("pending", 2)])
def test_a_rejected_title_leaves_every_row_unless_it_was_allowed_again(app, status, clips):
    app.prepare()
    with app.state.sessions() as session:
        session.add(RequestCandidate(tmdb_id=FILM, media_type="movie", title="Far Away", status=status))
        session.commit()

    prepare.run_remove(app.state, {"rejected": [["movie", FILM]]})

    with app.state.sessions() as session:
        held = session.query(TrailerPick).filter_by(tmdb_id=FILM).count()
    assert (len(app.clips()), bool(held)) == (clips, status == "pending")


def test_no_clip_is_made_for_a_title_rejected_since_it_was_chosen(app, monkeypatch):
    make_video = prepare._video

    def reject_meanwhile(*args):
        with app.state.sessions() as session:
            session.add(RequestCandidate(tmdb_id=FILM, media_type="movie", title="Far Away", status="rejected"))
            session.commit()
        return make_video(*args)

    monkeypatch.setattr(prepare, "_video", reject_meanwhile)

    app.prepare()

    assert app.clips() == ["Long Gone (2024) - S00E00.Trailer.mp4"]
    assert FILM not in app.records()


def test_safe_mode_takes_no_clip_away(app):
    app.prepare()
    app.arrives(FILMS, "Far Away", FILM)
    app.safe_mode = True
    app.server.writes.clear()

    result = prepare.run_remove(app.state, {"arrived": [["movie", FILM]]})

    assert "remove 1" in result["detail"]
    assert len(app.clips()) == 2 and app.server.writes == []
    assert app.records()[FILM].state == "ready"


@pytest.mark.parametrize("keyed", [False, True])
def test_a_clip_read_before_it_was_known_is_never_taken_for_the_real_title(app, monkeypatch, keyed):
    """The library Shortlist keeps can hold a clip Plex matched while the library was being listed."""
    app.prepare()
    app.clip_item(FILM).labels = []
    with app.state.sessions() as session:
        record = session.query(TrailerFile).filter_by(tmdb_id=FILM).one()
        record.state = "new"
        record.rating_key = record.rating_key if keyed else None
        session.commit()
    with monkeypatch.context() as unknown:
        unknown.setattr(trailer_state, "clip_keys", lambda _session: frozenset())
        owned = prepare.owned_titles(app.state, [("movie", FILM)])
    assert owned == {("movie", FILM)}

    result = prepare.run_remove(app.state, {"arrived": [["movie", FILM]]})

    assert result["quiet"]
    assert len(app.clips()) == 2
    assert prepare.confirm_owned(app.state, app.context(), owned) == set()


def test_a_real_title_is_still_owned_once_confirmed(app):
    app.prepare()
    app.arrives(FILMS, "Far Away", FILM)

    assert prepare.confirm_owned(app.state, app.context(), {("movie", FILM), ("show", SHOW)}) == {("movie", FILM)}
