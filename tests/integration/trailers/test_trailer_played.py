"""A played trailer clip is taken back out of the player's watch history, against the fake server."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.models import MediaType
from shortlist.engine.watching.history import ShareTokenWatchSource
from shortlist.server.db.models import Collection, Event, Job, TrailerFile, User, WatchedTitle
from shortlist.server.db.session import make_engine, run_migrations
from shortlist.server.services import jobs
from shortlist.server.services.trailers import files, played
from shortlist.server.services.watching.stream import WatchStream, _Live
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import disposing_engine
from tests.fakes.fake_plex import FakeMovie
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import clients
from tests.integration.engine.engine_vs_fake_support import fakes as fakes
from tests.integration.trailers.prepare_support import FILM, FILMS, SHOW, TV, build_app

REAL_FILM, REAL_SHOW = 700001, 700002
ORDINARY = 700003


@pytest.fixture
def app(tmp_path, fakes):
    state, pms_url, _ = fakes
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        built = build_app(tmp_path, engine, state, pms_url)
        for root in (built.films, built.tv):
            assert files.set_up(str(root)) == ""
        built.prepare()
        for tmdb_id, kind in ((FILM, "movie"), (SHOW, "show")):
            state.item(_clip(built, tmdb_id).rating_key).guid = f"plex://{kind}/{tmdb_id}"
        yield built


def _clip(app, tmdb_id: int) -> TrailerFile:
    with app.state.sessions() as session:
        return session.query(TrailerFile).filter_by(tmdb_id=tmdb_id).one()


def _people(app) -> list[tuple[int, int]]:
    """(user id, plex account id) of everyone, in a stable order."""
    with app.state.sessions() as session:
        return [(u.id, u.plex_account_id) for u in session.query(User).order_by(User.id)]


def _episode(app) -> int:
    return app.server.episodes_of(_clip(app, SHOW).rating_key)[0].rating_key


def _real_film(app) -> None:
    app.server.add_item(
        app.server.section_id,
        FakeMovie(REAL_FILM, "Far Away", 2024, 1_800_000_000, FILM, 7.0, guid=f"plex://movie/{FILM}"),
    )


def _real_show(app) -> None:
    show = FakeMovie(REAL_SHOW, "Long Gone", 2024, 1_800_000_000, SHOW, 7.0, media_type="show", leaf_count=8)
    show.guid = f"plex://show/{SHOW}"
    app.server.add_item(app.server.show_section_id, show)


def _close(app, account_id: int, rating_key: int, show_rating_key: int | None = None) -> None:
    """One 8 second playback, closed by the real listener."""
    stream = WatchStream(app.state.sessions, app.context)
    kind = "episode" if show_rating_key else "movie"
    started = datetime.now(UTC)
    live = _Live("1", account_id, rating_key, show_rating_key, kind, 8000, 8000, started)
    live.last_seen_at = started + timedelta(seconds=8)
    stream._close("1", live, "stopped")


def _queued(app) -> list[dict]:
    with app.state.sessions() as session:
        return [job.payload for job in session.query(Job).filter(Job.kind == played.JOB_KIND)]


def _run_jobs(app) -> None:
    for payload in _queued(app):
        jobs._HANDLERS[played.JOB_KIND](app.state, payload)


def _audits(app) -> list[dict]:
    with app.state.sessions() as session:
        return [e.message for e in session.query(Event).filter(Event.scope == "trailers.unwatch")]


def _watched_before(app, user_id: int, *, section_key: str, rating_key: int) -> None:
    with app.state.sessions() as session:
        session.add(
            WatchedTitle(
                user_id=user_id,
                section_key=section_key,
                rating_key=rating_key,
                tmdb_id=FILM,
                media_type=MediaType.MOVIE.value,
                title="Far Away",
            )
        )
        session.commit()


def test_a_film_clip_played_through_the_listener_leaves_the_real_film_unwatched(app):
    (_, account), (_, other), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    app.server.play(other, clip)

    _close(app, account, clip)
    _run_jobs(app)
    _real_film(app)

    assert app.server.leaf_view(account, REAL_FILM) == (0, 0)
    assert app.server.leaf_view(other, REAL_FILM) == (1, 0), "another person's state is not ours to change"
    [audit] = _audits(app)
    assert (audit["account_id"], audit["tmdb_id"], audit["dry_run"]) == (account, FILM, False)


def test_a_show_clip_is_reset_at_show_level(app):
    (_, account), *_ = _people(app)
    show = _clip(app, SHOW).rating_key
    app.server.play(account, _episode(app))
    assert app.server.leaf_view(account, show)[0] == 1

    _close(app, account, _episode(app), show)
    _run_jobs(app)
    _real_show(app)

    assert app.server.leaf_view(account, show) == (0, 0)
    assert REAL_SHOW not in app.server.watched_now(account)


def test_an_ordinary_title_queues_nothing_and_is_never_touched(app):
    (_, account), *_ = _people(app)
    held = FakeMovie(ORDINARY, "Held Film", 2020, 1_700_000_000, 4242, 7.0)
    app.server.add_item(app.server.section_id, held)
    app.server.play(account, ORDINARY)

    _close(app, account, ORDINARY)
    app.prepare()

    assert _queued(app) == []
    assert app.server.leaf_view(account, ORDINARY) == (1, 0)
    assert _audits(app) == []


def test_nothing_is_written_once_the_server_has_the_title(app):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    _close(app, account, clip)
    _real_film(app)

    _run_jobs(app)

    assert app.server.leaf_view(account, clip) == (1, 0)
    assert _audits(app) == []


def test_a_person_who_had_watched_the_title_before_keeps_their_watch(app):
    (user_id, account), (other_id, other), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    _watched_before(app, user_id, section_key=str(app.server.section_id), rating_key=REAL_FILM)
    # A row read off the clip itself is not an earlier watch.
    _watched_before(app, other_id, section_key=str(FILMS), rating_key=clip)
    for who in (account, other):
        app.server.play(who, clip)
        _close(app, who, clip)

    _run_jobs(app)

    assert app.server.leaf_view(account, clip) == (1, 0)
    assert app.server.leaf_view(other, clip) == (0, 0)


def test_safe_mode_writes_nothing_and_records_what_it_would_do(app):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    _close(app, account, clip)
    app.safe_mode = True

    _run_jobs(app)

    assert app.server.leaf_view(account, clip) == (1, 0)
    assert [audit["dry_run"] for audit in _audits(app)] == [True]


def test_the_daily_pass_resets_the_plays_the_listener_missed(app):
    (_, account), (_, other), *_ = _people(app)
    clip, show = _clip(app, FILM).rating_key, _clip(app, SHOW).rating_key
    app.server.play(account, clip)
    app.server.play(other, _episode(app))

    app.prepare()

    assert app.server.leaf_view(account, clip) == (0, 0)
    assert app.server.leaf_view(other, show) == (0, 0)
    assert sorted(audit["account_id"] for audit in _audits(app)) == sorted([account, other])


def test_a_trailer_library_deleted_in_plex_does_not_stop_the_other_ones_plays(app):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    del app.server.sections[TV]
    ctx = app.context()

    played.sweep(app.state, ctx, set())

    assert app.server.leaf_view(account, clip) == (0, 0)


def test_the_daily_pass_also_resets_the_play_of_someone_who_is_paused(app):
    (user_id, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    with app.state.sessions() as session:
        user = session.get(User, user_id)
        user.prefs = {**(user.prefs or {}), "paused": True}
        session.commit()

    app.prepare()

    assert app.server.leaf_view(account, clip) == (0, 0)


def test_a_missed_play_is_reset_before_switching_the_last_row_off_deletes_the_clips(app):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    with app.state.sessions() as session:
        for row in session.query(Collection).filter(Collection.trailer_row):
            row.enabled = False
        session.commit()

    app.prepare()

    assert [audit["account_id"] for audit in _audits(app)] == [account]


def test_one_person_who_cannot_be_read_does_not_stop_the_others(app, monkeypatch):
    (_, account), (_, other), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    app.server.play(other, clip)
    real = ShareTokenWatchSource.server_token_for

    def token_for(source, profile):
        if profile.plex_account_id == account:
            raise RuntimeError("plex.tv said no")
        return real(source, profile)

    monkeypatch.setattr(ShareTokenWatchSource, "server_token_for", token_for)

    app.prepare()

    assert app.server.leaf_view(account, clip) == (1, 0)
    assert app.server.leaf_view(other, clip) == (0, 0)


def test_the_owners_plays_count_too(app):
    owner = app.server.owner_account_id
    with app.state.sessions() as session:
        session.add(User(plex_account_id=owner, username="boss", slug="boss", user_type="owner", enabled=True))
        session.commit()
    clip = _clip(app, FILM).rating_key
    # A real PMS files the owner's watching under its own local id.
    app.server.play(app.server.owner_pms_account_id, clip)

    _close(app, owner, clip)
    _run_jobs(app)

    assert app.server.leaf_view(app.server.owner_pms_account_id, clip) == (0, 0)


def test_a_play_that_cannot_be_looked_up_never_reaches_the_listener_as_an_error():
    def broken():
        raise RuntimeError("database is locked")

    assert played.note_play(broken, account_id=1, rating_key=2, show_rating_key=None) is False


def test_a_show_counts_as_played_by_its_own_row_after_its_episode_is_unscrobbled(app):
    (_, account), *_ = _people(app)
    plex, _ = clients(app.server, app.pms_url)
    theirs = plex.as_account(f"server-{account}")
    show = _clip(app, SHOW).rating_key
    assert theirs.plays_in(TV, MediaType.SHOW) == {}

    app.server.play(account, _episode(app))
    app.server.unscrobble(account, _episode(app))

    assert theirs.plays_in(TV, MediaType.SHOW)[show][0] == 1
    theirs.close()
    plex.close()


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("opened", [True, False])
def test_a_watch_from_before_the_clip_is_never_wiped(app, enabled, opened):
    """The clip shows a watch of the title from before it left the server (`pms_trailer_clip_plays.json`)."""
    user_id, account = _people(app)[0]
    with app.state.sessions() as session:
        session.get(User, user_id).enabled = enabled
        session.commit()
    clip = _clip(app, FILM).rating_key
    app.server.scrobble(account, clip)
    if opened:
        app.server.play(account, clip)
    _close(app, account, clip)

    _run_jobs(app)
    app.prepare()

    assert app.server.leaf_view(account, clip) == (1 + opened, 0)
    assert _audits(app) == []


def test_a_watch_on_another_server_after_a_reset_is_never_wiped(app):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    app.server.history[-1].viewed_at -= 30
    app.server.leaf_watched_at[(account, clip)] -= 30
    with app.state.sessions() as session:
        session.query(TrailerFile).filter_by(tmdb_id=FILM).one().made_at -= timedelta(minutes=1)
        session.commit()
    app.prepare()
    assert app.server.leaf_view(account, clip) == (0, 0)

    # Plex syncs a watch made elsewhere: a count and a date here, and nothing in this server's log.
    app.server.scrobble(account, clip)
    app.server.leaf_watched_at[(account, clip)] += 3600
    app.prepare()
    assert app.server.leaf_view(account, clip) == (1, 0)

    # Then the clip again: two plays counted and two in the log, one of them already taken back.
    app.server.play(account, clip)
    app.prepare()
    assert app.server.leaf_view(account, clip) == (2, 0)


def test_a_reset_that_never_reached_plex_is_tried_again(app, monkeypatch):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    with monkeypatch.context() as broken:
        broken.setattr(PlexClient, "unscrobble_as", MagicMock(side_effect=TimeoutError("slow")))
        app.prepare()
    assert app.server.leaf_view(account, clip) == (1, 0)

    app.prepare()

    assert app.server.leaf_view(account, clip) == (0, 0)


def test_a_reset_whose_reply_was_lost_is_still_on_record(app, monkeypatch):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    write = PlexClient.unscrobble_as

    def lands_then_times_out(self, *args, **kwargs):
        write(self, *args, **kwargs)
        raise TimeoutError("slow")

    monkeypatch.setattr(PlexClient, "unscrobble_as", lands_then_times_out)
    app.prepare()

    assert app.server.leaf_view(account, clip) == (0, 0)
    (audit,) = _audits(app)
    assert audit["verified"] is False
    assert audit["tmdb_id"] == FILM


def test_the_owners_own_play_is_reset(app):
    """The server logs the owner under its local id 1, never their plex.tv one."""
    user_id, _account = _people(app)[0]
    local_id = app.server.owner_pms_account_id
    with app.state.sessions() as session:
        user = session.get(User, user_id)
        user.plex_account_id, user.user_type = app.server.owner_account_id, "owner"
        session.commit()
    clip = _clip(app, FILM).rating_key
    app.server.play(local_id, clip)

    app.prepare()

    assert app.server.leaf_view(local_id, clip) == (0, 0)


def test_one_persons_plays_never_stand_in_for_anothers(app):
    (_, account), (_, other), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.scrobble(account, clip)
    app.server.play(other, clip)

    app.prepare()

    assert app.server.leaf_view(account, clip) == (1, 0)
    assert app.server.leaf_view(other, clip) == (0, 0)


def test_a_clip_with_two_plays_is_left_because_one_could_be_real(app):
    """Clip played, marked unwatched by hand, the title watched on another server, clip played again: Plex counts
    two and the log holds two, the same as two plays of the clip."""
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    app.server.play(account, clip)

    app.prepare()

    assert app.server.leaf_view(account, clip) == (2, 0)


def test_a_play_logged_in_another_library_is_not_the_clips(app, monkeypatch):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    real = PlexClient.play_history
    monkeypatch.setattr(
        PlexClient, "play_history", lambda *a, **k: [replace(play, section_key="999") for play in real(*a, **k)]
    )

    app.prepare()

    assert app.server.leaf_view(account, clip) == (1, 0)


def test_a_real_copy_put_in_the_trailer_library_is_left_alone(app):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    film = FakeMovie(REAL_FILM, "Far Away", 2024, 1_800_000_000, FILM, 7.0, guid=f"plex://movie/{FILM}")
    film.file = "/data/trailers/films/Far Away (2024)/Far Away (2024).mkv"
    app.server.add_item(int(FILMS), film)
    app.server.play(account, clip)
    _close(app, account, clip)

    _run_jobs(app)

    assert app.server.leaf_view(account, clip) == (1, 0)


def test_nothing_is_written_while_shortlist_is_paused(app):
    (_, account), *_ = _people(app)
    clip = _clip(app, FILM).rating_key
    app.server.play(account, clip)
    _close(app, account, clip)
    with app.state.sessions() as session:
        SettingsStore(session, app.state.secrets).set("paused_all", True)
        session.commit()

    _run_jobs(app)

    assert app.server.leaf_view(account, clip) == (1, 0)
