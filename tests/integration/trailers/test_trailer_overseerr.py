"""Overseerr takes a film's stand-in clip for the film. It is told otherwise, and the clip of a title asked for goes."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import respx

from shortlist.engine.clients.plex_watchlist import PersonRead, WatchlistEntry
from shortlist.engine.models import MediaType, SeerrTarget
from shortlist.server.db.models import Event, Job, TrailerFile, TrailerPick, User
from shortlist.server.services import jobs
from shortlist.server.services.requests import watchlists
from shortlist.server.services.trailers import overseerr, prepare
from tests.integration.trailers.prepare_support import FILM, FILMS, SHOW

BASE = "http://overseerr.test/api/v1"
FIXTURES = Path(__file__).parents[2] / "fixtures"
TITLE = json.loads((FIXTURES / "overseerr_title.json").read_text())
AVAILABLE, PARTLY, REQUESTED = 5, 4, 3
CLIP_OF_FILM = ("movie", FILM)


def _row(media_id: int, media_type: str, tmdb_id: int, status: int) -> dict:
    recorded = json.loads((FIXTURES / "overseerr_media_page.json").read_text())["results"][0]
    changed = {"id": media_id, "mediaType": media_type, "tmdbId": tmdb_id, "status": status, "downloadStatus": []}
    return {**recorded, **changed}


@pytest.fixture
def seerr(app):
    """The row has made its clips and Overseerr has since scanned them, so the film reads as available."""
    app.prepare()
    app.seerr_media = [_row(11, "movie", FILM, AVAILABLE)]
    app.seerr = SimpleNamespace(overseerr=SeerrTarget(url="http://overseerr.test", api_key="k"))

    def media(_request):
        page = {"pageInfo": {"pages": 1, "results": len(app.seerr_media)}, "results": app.seerr_media}
        return httpx.Response(200, json=page)

    def title(request):
        kind, tmdb_id = request.url.path.split("/")[-2:]
        row = next(r for r in app.seerr_media if (r["mediaType"], r["tmdbId"]) == (kind, int(tmdb_id)))
        changed = {key: row[key] for key in ("id", "status")}
        return httpx.Response(
            200, json={"mediaInfo": {**TITLE["mediaInfo"], "requests": app.seerr_requests, **changed}}
        )

    app.seerr_requests = []
    with respx.mock(assert_all_called=False) as router:
        router.route(host="127.0.0.1").pass_through()
        router.get(url__regex=rf"{BASE}/(movie|tv)/\d+", name="title").mock(side_effect=title)
        router.get(url__startswith=f"{BASE}/media", name="media").mock(side_effect=media)
        router.post(url__regex=rf"{BASE}/media/\d+/\w+", name="put back").mock(
            return_value=httpx.Response(200, json=_row(11, "movie", FILM, 1))  # the media record
        )
        yield router


def _put_back(seerr) -> list[str]:
    return [call.request.url.path for call in seerr["put back"].calls]


def _removals(app) -> list[dict]:
    with app.state.sessions() as session:
        return [job.payload for job in session.query(Job).filter_by(kind="trailers.remove")]


def _audited(app) -> list[dict]:
    with app.state.sessions() as session:
        return [event.message for event in session.query(Event).filter_by(scope="trailers.overseerr")]


def test_a_film_that_is_only_a_clip_is_put_back(app, seerr):
    overseerr.put_right(app.state)

    assert _put_back(seerr) == ["/api/v1/media/11/unknown"]
    assert _audited(app) == [{"title": "Far Away", "tmdb_id": FILM, "dry_run": False}]
    assert _removals(app) == []


def test_a_show_partly_available_for_its_clip_is_put_back_and_not_taken_for_a_request(app, seerr):
    """Overseerr's "special episodes" setting has it count the clip, an episode of season 0."""
    app.seerr_media = [_row(12, "tv", SHOW, PARTLY)]

    overseerr.put_right(app.state)

    assert _put_back(seerr) == ["/api/v1/media/12/unknown"] and _removals(app) == []


def test_a_show_already_asked_for_there_keeps_its_request_and_loses_its_clip(app, seerr):
    app.seerr_media = [_row(12, "tv", SHOW, PARTLY)]
    app.seerr_requests = TITLE["mediaInfo"]["requests"]

    overseerr.put_right(app.state)

    assert _put_back(seerr) == ["/api/v1/media/12/processing"] and _removals(app) == [{"asked": [["show", SHOW]]}]


def test_a_film_asked_for_while_the_libraries_were_read_is_left_as_requested(app, seerr, monkeypatch):
    class Sections(dict):
        """The fake server's libraries. Listing them is how reading the libraries starts, after Overseerr's media."""

        def values(self):
            app.seerr_media = [_row(11, "movie", FILM, REQUESTED)]
            return super().values()

    monkeypatch.setattr(app.server, "sections", Sections(app.server.sections))

    overseerr.put_right(app.state)

    assert seerr["title"].called and app.seerr_media[0]["status"] == REQUESTED
    assert _put_back(seerr) == [] and _audited(app) == []


def test_a_film_that_landed_a_moment_ago_stays_available_before_the_libraries_are_read_again(app, seerr):
    prepare.owned_titles(app.state, [CLIP_OF_FILM])
    app.arrives(FILMS, "Far Away", FILM)

    overseerr.put_right(app.state)

    assert _put_back(seerr) == []


def test_a_film_a_library_really_has_stays_available(app, seerr):
    app.arrives(FILMS, "Far Away", FILM)
    assert prepare.owned_titles(app.state, [CLIP_OF_FILM]) == {CLIP_OF_FILM}

    overseerr.put_right(app.state)

    assert _put_back(seerr) == []


def test_a_title_that_is_not_among_those_asked_about_is_left(app, seerr):
    overseerr.put_right(app.state, only=[("movie", 1)])

    assert _put_back(seerr) == []


@pytest.mark.parametrize(("hours", "put_back"), [(1, 1), (72, 0)])
def test_a_clip_that_has_gone_is_still_answered_for_a_while(app, seerr, hours, put_back):
    with app.state.sessions() as session:
        record = session.query(TrailerFile).filter_by(tmdb_id=FILM).one()
        record.state, record.last_used_at = "gone", datetime.now(UTC) - timedelta(hours=hours)
        session.commit()

    overseerr.put_right(app.state)

    assert len(_put_back(seerr)) == put_back


def test_a_clip_is_dated_when_it_goes_so_an_old_one_is_still_put_right(app, seerr):
    """A clip nobody was offered for weeks goes, and Overseerr's mark would outlast it."""
    with app.state.sessions() as session:
        session.query(TrailerFile).update({TrailerFile.last_used_at: datetime.now(UTC) - timedelta(days=60)})
        session.commit()
    jobs._HANDLERS["trailers.remove"](app.state, {"asked": [list(CLIP_OF_FILM)]})

    overseerr.put_right(app.state)

    assert app.records()[FILM].state == "gone"
    assert _put_back(seerr) == ["/api/v1/media/11/unknown"]


def test_safe_mode_changes_nothing(app, seerr, monkeypatch):
    app.seerr_media.append(_row(12, "tv", SHOW, REQUESTED))
    monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")

    overseerr.put_right(app.state)

    assert _put_back(seerr) == [] and _removals(app) == []


def test_a_pause_changes_nothing_and_still_keeps_an_asked_for_title_from_being_made_again(app, seerr):
    app.set("paused_all", True)
    asked = {"asked": [list(CLIP_OF_FILM)]}

    overseerr.put_right(app.state)
    result = jobs._HANDLERS["trailers.remove"](app.state, asked)

    assert _put_back(seerr) == [] and "paused" in result["detail"]
    assert len(app.clips()) == 2
    with app.state.sessions() as session:
        assert CLIP_OF_FILM not in {(p.media, p.tmdb_id) for p in session.query(TrailerPick)}


@pytest.mark.parametrize("answer", [httpx.ConnectError("refused"), httpx.Response(500)], ids=["offline", "error"])
def test_an_overseerr_that_does_not_answer_is_no_error(app, seerr, answer):
    kind = "side_effect" if isinstance(answer, Exception) else "return_value"
    seerr["media"].mock(**{"side_effect": None, kind: answer})

    overseerr.put_right(app.state)

    assert seerr["media"].called and _put_back(seerr) == []


def test_a_film_overseerr_will_not_put_back_holds_up_no_other(app, seerr):
    other = 555002
    with app.state.sessions() as session:
        [clip] = session.query(TrailerFile).filter_by(tmdb_id=FILM)
        copied = {c.name: getattr(clip, c.name) for c in TrailerFile.__table__.columns if c.name != "id"}
        session.add(TrailerFile(**{**copied, "tmdb_id": other, "rating_key": None}))
        session.commit()
    app.seerr_media = [
        _row(11, "movie", FILM, AVAILABLE),
        _row(13, "movie", other, AVAILABLE),
        _row(12, "tv", SHOW, REQUESTED),
    ]
    seerr["put back"].mock(
        side_effect=lambda request: httpx.Response(404 if "/11/" in request.url.path else 200, json=app.seerr_media[1])
    )

    overseerr.put_right(app.state)

    assert {event["tmdb_id"]: event.get("verified", True) for event in _audited(app)} == {FILM: False, other: True}
    assert _removals(app) == [{"asked": [["show", SHOW]]}]


def test_the_clip_of_a_title_requested_in_overseerr_goes(app, seerr):
    app.seerr_media = [_row(11, "movie", FILM, REQUESTED)]

    overseerr.put_right(app.state)

    assert _removals(app) == [{"asked": [list(CLIP_OF_FILM)]}]


def _lists(app, monkeypatch, tmdb_ids: list[int]) -> int:
    """Have plex.tv show these films on every Watchlist read. Returns one person's account id."""

    class Watchlists:
        def __init__(self, token, *, known=None):
            pass

        def read(self, people):
            entries = [WatchlistEntry(tmdb_id, MediaType.MOVIE, "A film") for tmdb_id in tmdb_ids]
            return {account: PersonRead(entries, complete=True) for account, _owner in people}

    monkeypatch.setattr(watchlists, "PlexWatchlistClient", Watchlists)
    with app.state.sessions() as session:
        return session.query(User.plex_account_id).filter(User.enabled).first()[0]


@pytest.mark.parametrize(("listed", "put_back"), [(1, []), (FILM, ["/api/v1/media/11/unknown"])])
def test_a_read_of_one_person_asks_overseerr_only_about_a_clip_they_list(app, seerr, monkeypatch, listed, put_back):
    account = _lists(app, monkeypatch, [listed])

    watchlists.run_watchlists(app.state, [account])

    assert _put_back(seerr) == put_back and seerr["media"].called == bool(put_back)


def test_only_titles_whose_clip_is_on_disk_are_queued(app, seerr):
    overseerr.drop_clips(app.state, [("movie", 1)])
    assert _removals(app) == []

    overseerr.drop_clips(app.state, [("movie", 1), CLIP_OF_FILM])

    assert _removals(app) == [{"asked": [list(CLIP_OF_FILM)]}]


def test_the_clip_of_a_title_asked_for_goes_with_the_picks_that_would_make_it_again(app, seerr):
    with app.state.sessions() as session:
        picked = {(p.media, p.tmdb_id) for p in session.query(TrailerPick)}
    assert CLIP_OF_FILM in picked

    jobs._HANDLERS["trailers.remove"](app.state, {"asked": [list(CLIP_OF_FILM)]})

    assert app.clips() == ["Long Gone (2024) - S00E00.Trailer.mp4"]
    with app.state.sessions() as session:
        assert {(p.media, p.tmdb_id) for p in session.query(TrailerPick)} == picked - {CLIP_OF_FILM}
