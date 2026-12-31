"""What the watchlist job stores, files and sends."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from shortlist.engine.clients.plex_watchlist import PersonRead, WatchlistEntry
from shortlist.engine.models import (
    ArrTarget,
    HoldFilter,
    MediaType,
    RequestConfig,
    RequestOutcome,
    RequestReport,
)
from shortlist.engine.rows.watchlist import WatchlistLedger
from shortlist.engine.rows.watchlist import WatchlistTitle as SeerrTitle
from shortlist.server.db.assistant_models import AssistantRequestDispatch
from shortlist.server.db.models import (
    Collection,
    Event,
    Job,
    MissingPick,
    PickOffer,
    PickRow,
    RequestCandidate,
    User,
    WatchlistTitle,
)
from shortlist.server.services import jobs
from shortlist.server.services.requests import send as request_send
from shortlist.server.services.requests import watchlists
from shortlist.server.services.settings import mutations
from shortlist.server.services.trailers import overseerr
from shortlist.server.settings_store import WATCHLIST_STATE_KEY, SettingsStore
from tests.conftest import make_profile

ALEX, SAM = 101, 102


class _Tmdb:
    def details(self, tmdb_id, media_type):
        return {
            "title": f"Film {tmdb_id}",
            "release_date": "2001-01-01",
            "vote_average": 7.0,
            "vote_count": 500,
            "original_language": "sv",
            "genres": [{"id": 18, "name": "Drama"}],
        }

    def tvdb_id(self, tmdb_id, media_type):
        return None


@pytest.fixture
def world(sessions, secrets, monkeypatch):
    """Two people, a fake plex.tv, a library holding nothing and a download app that accepts everything."""
    monkeypatch.delenv("SHORTLIST_DRY_RUN", raising=False)
    with sessions() as session:
        session.add(User(plex_account_id=ALEX, username="alex", slug="alex", enabled=True))
        session.add(User(plex_account_id=SAM, username="sam", slug="sam", enabled=True))
        store = SettingsStore(session, secrets)
        store.set("plex.token", "token")
        store.set("requests.enabled", True)
        store.set("requests.watchlist_mode", "wait")
        session.commit()
    lists: dict[int, list[int]] = {}
    owned: set[tuple[str, int]] = set()
    sent: list[int] = []
    whys: dict[int, str] = {}
    partial: set[int] = set()
    unknown: set[int] = set()
    during_read: list = []
    shows: dict[int, MediaType] = {}

    class _Plex:
        def __init__(self, token, *, known=None):
            pass

        def read(self, people):
            out = {}
            for account, _owner in people:
                ids = lists.get(account, [])
                entries = [WatchlistEntry(i, shows.get(i, MediaType.MOVIE), f"Film {i}") for i in ids]
                out[account] = PersonRead(entries, complete=bool(ids), why="" if ids else "private")
                if account in whys:
                    out[account] = PersonRead(why=whys[account])
                elif account in partial:
                    out[account] = PersonRead(entries, complete=False, answered=account in unknown)
            for act in during_read:
                act()
            return out

    def request(configs, tmdb, claims, *, dry_run, batch):
        title = claims[0][1]
        if not dry_run:
            sent.append(title.tmdb_id)
        status = "would_request" if dry_run else "requested"
        outcome = RequestOutcome(title.tmdb_id, title.title, title.media_type, status, "Sent")
        return RequestReport(outcomes=[outcome])

    cfg = RequestConfig(
        enabled=True,
        max_per_run=50,
        radarr=ArrTarget("http://radarr.test", "key", 1, "/movies"),
        sonarr=ArrTarget("http://sonarr.test", "key", 1, "/tv"),
    )
    state = SimpleNamespace(
        sessions=sessions,
        secrets=secrets,
        run_service=SimpleNamespace(
            build_request_sources_only=lambda: (None, [], {}),
            build_requests_context=lambda: (state.requests, _Tmdb()),
        ),
        requests=cfg,
    )
    monkeypatch.setattr(watchlists, "drop_what_apps_have", lambda _cfg, _tmdb, titles: titles)
    monkeypatch.setattr(watchlists, "PlexWatchlistClient", _Plex)
    monkeypatch.setattr(watchlists, "owned_titles", lambda _state, keys, *, followed: owned & set(keys))
    monkeypatch.setattr(request_send, "request_titles_by_row", request)

    def mode(value: str, **settings) -> None:
        with sessions() as session:
            store = SettingsStore(session, secrets)
            store.set("requests.watchlist_mode", value)
            for key, setting in settings.items():
                store.set(key.replace("__", "."), setting)

    return SimpleNamespace(
        state=state,
        lists=lists,
        owned=owned,
        sent=sent,
        mode=mode,
        sessions=sessions,
        secrets=secrets,
        whys=whys,
        partial=partial,
        unknown=unknown,
        during_read=during_read,
        shows=shows,
    )


def _switch_on(world, mode: str) -> None:
    world.mode("off")
    with world.sessions() as session:
        mutation = mutations.prepare_settings_in_session(
            session, world.state.secrets, {"requests.watchlist_mode": mode}
        )
        mutations.apply_settings_in_session(session, world.state.secrets, mutation)
        session.commit()


def _offer(world, username: str, tmdb_id: int) -> None:
    with world.sessions() as session:
        user = session.query(User).filter_by(username=username).one()
        session.add(PickOffer(user_id=user.id, tmdb_id=tmdb_id, media="movie", channel="email"))
        session.commit()


def _change_mode(world, mode: str) -> None:
    with world.sessions() as session:
        mutation = mutations.prepare_settings_in_session(session, world.secrets, {"requests.watchlist_mode": mode})
        mutations.apply_settings_in_session(session, world.secrets, mutation)
        session.commit()


def _saved(world) -> dict:
    with world.sessions() as session:
        return SettingsStore(session, world.secrets).get(WATCHLIST_STATE_KEY)


def _user_id(world, username: str) -> int:
    with world.sessions() as session:
        return session.query(User).filter_by(username=username).one().id


def _seerr(world, monkeypatch, lists: dict[int, list[int]]) -> None:
    """Connect an Overseerr that holds these lists."""
    world.state.run_service.build_request_sources_only = lambda: (
        SimpleNamespace(overseerr=object()),
        [make_profile(account_id=account) for account in (ALEX, SAM)],
        {},
    )

    def collect(_target, _roster, viewers):
        ledger = WatchlistLedger()
        for viewer in viewers:
            account = viewer.plex_account_id
            ledger.titles[account] = [SeerrTitle(i, MediaType.MOVIE, f"Film {i}") for i in lists.get(account, [])]
            ledger.read.add(account)
        return ledger

    monkeypatch.setattr(watchlists, "collect_watchlists", collect)


def _run(world) -> dict:
    return watchlists.run_watchlists(world.state)


def _listed(world, username: str) -> dict[int, WatchlistTitle]:
    with world.sessions() as session:
        rows = session.query(WatchlistTitle).join(User).filter(User.username == username)
        return {r.tmdb_id: r for r in rows}


def _inbox(world) -> dict[int, str]:
    with world.sessions() as session:
        return {r.tmdb_id: r.status for r in session.query(RequestCandidate)}


class TestRecording:
    def test_an_empty_read_removes_nothing(self, world):
        world.lists[ALEX] = [1, 2]
        _run(world)
        world.lists[ALEX] = []

        _run(world)

        assert [r.gone_at for r in _listed(world, "alex").values()] == [None, None]
        with world.sessions() as session:
            saved = SettingsStore(session, world.state.secrets).get(WATCHLIST_STATE_KEY)
        assert set(saved["people"].values()) == {"private"}

    def test_the_job_says_why_a_list_was_not_read(self, world):
        world.lists[ALEX] = [1]
        world.whys[SAM] = "failed"

        assert _run(world)["detail"].startswith("Read 1 of 2 Watchlists (1 couldn't be read); 1 added, 0 taken off")

    def test_a_title_a_whole_read_no_longer_has_is_marked_gone(self, world):
        world.lists[ALEX] = [1, 2]
        _run(world)
        world.lists[ALEX] = [2]

        _run(world)

        rows = _listed(world, "alex")
        assert rows[1].gone_at is not None and rows[2].gone_at is None

    def test_a_waiting_title_leaves_requests_once_nobody_lists_it(self, world):
        _switch_on(world, "wait")
        world.lists.update({ALEX: [1, 2, 9], SAM: [2, 9]})
        _run(world)
        world.lists[ALEX] = [9]

        _run(world)

        assert set(_inbox(world)) == {2, 9}, "sam still wants 2"
        world.lists[ALEX] = [1, 9]
        _run(world)
        assert set(_inbox(world)) == {1, 2, 9}, "adding it again asks again"

    @pytest.mark.parametrize("status", ["pending", "sent", "rejected"])
    def test_only_a_waiting_title_no_row_asked_for_is_withdrawn(self, world, status):
        _switch_on(world, "wait")
        world.lists[ALEX] = [1, 9]
        _run(world)
        with world.sessions() as session:
            row = session.query(RequestCandidate).filter_by(tmdb_id=1).one()
            row.status = status
            if status == "pending":
                row.why = [*row.why, {"user": "alex", "row": "Picked for You", "source": "similar"}]
            session.commit()
        world.lists[ALEX] = [9]

        _run(world)

        assert _inbox(world)[1] == status

    def test_a_title_whose_send_has_started_is_not_withdrawn(self, world):
        _switch_on(world, "wait")
        world.lists[ALEX] = [1, 9]
        _run(world)
        with world.sessions() as session:
            body = {"title": {"tmdb_id": 1, "media_type": "movie"}}
            started = {"origin": "manual", "destination": "http://radarr.test", "status": "external_started"}
            session.add(AssistantRequestDispatch(request_body=body, **started))
            session.commit()
        world.lists[ALEX] = [9]

        _run(world)

        assert set(_inbox(world)) == {1, 9}

    def test_a_title_missing_from_overseerrs_copy_of_a_list_keeps_its_request(self, world, monkeypatch):
        """Overseerr answers with fewer titles when its own plex.tv read fails part way."""
        _switch_on(world, "wait")
        _seerr(world, monkeypatch, {ALEX: [1, 9]})
        _run(world)
        _seerr(world, monkeypatch, {ALEX: [9]})

        _run(world)

        assert set(_inbox(world)) == {1, 9}
        assert _listed(world, "alex")[1].gone_at is not None

    def test_a_first_read_from_plex_takes_no_request_overseerrs_copy_made(self, world, monkeypatch):
        _switch_on(world, "wait")
        service, no_seerr = world.state.run_service, world.state.run_service.build_request_sources_only
        with monkeypatch.context() as through_seerr:
            _seerr(world, through_seerr, {ALEX: [1, 9]})
            _run(world)
        service.build_request_sources_only = no_seerr
        world.lists[ALEX] = [9]

        _run(world)

        assert set(_inbox(world)) == {1, 9}

    def test_a_plex_read_with_an_unknown_title_does_not_vouch_for_overseerrs_copy(self, world, monkeypatch):
        _switch_on(world, "wait")
        service, no_seerr = world.state.run_service, world.state.run_service.build_request_sources_only
        with monkeypatch.context() as through_seerr:
            _seerr(world, through_seerr, {ALEX: [1, 9]})
            _run(world)
        service.build_request_sources_only = no_seerr
        world.lists[ALEX] = [9]
        world.partial.add(ALEX)
        world.unknown.add(ALEX)
        _run(world)
        world.partial.clear()

        _run(world)

        assert set(_inbox(world)) == {1, 9}

    def test_another_persons_removal_keeps_what_overseerrs_short_copy_left_out(self, world, monkeypatch):
        _switch_on(world, "wait")
        world.lists[SAM] = [1, 9]
        _seerr(world, monkeypatch, {ALEX: [1, 9]})
        _run(world)
        _seerr(world, monkeypatch, {ALEX: [9]})
        world.lists[SAM] = [9]

        _run(world)

        assert set(_inbox(world)) == {1, 9}

    def test_switching_off_and_on_still_trusts_no_overseerr_copy(self, world, monkeypatch):
        _switch_on(world, "wait")
        world.lists[SAM] = [1, 9]
        service, no_seerr = world.state.run_service, world.state.run_service.build_request_sources_only
        for copy in ([1, 9], [9]):
            _seerr(world, monkeypatch, {ALEX: copy})
            _run(world)
        world.mode("off")
        _run(world)
        _switch_on(world, "wait")
        service.build_request_sources_only = no_seerr
        _run(world)
        world.lists[SAM] = [9]

        _run(world)

        assert set(_inbox(world)) == {1, 9}

    def test_nothing_is_read_when_nothing_needs_it(self, world):
        world.mode("off")
        world.lists[ALEX] = [1]

        _run(world)

        assert _listed(world, "alex") == {}

    @pytest.mark.parametrize(("tools", "listed"), [(["watchlist"], {1}), (["trending"], set())])
    def test_an_agent_row_that_looks_at_watchlists_has_them_read(self, world, tools, listed):
        world.mode("off")
        with world.sessions() as session:
            session.add(Collection(slug="ai", name="AI", enabled=True, theme_mode="agent", agent_tools=tools))
            session.commit()
        world.lists[ALEX] = [1]

        _run(world)

        assert set(_listed(world, "alex")) == listed

    def test_a_watchlist_row_alone_reads_but_files_nothing(self, world):
        world.mode("off")
        with world.sessions() as session:
            session.add(Collection(slug="saved", name="Saved", enabled=True, watchlist_row=True))
            session.commit()
        world.lists[ALEX] = [1]

        _run(world)

        assert set(_listed(world, "alex")) == {1}
        assert _inbox(world) == {}

    def test_overseerr_is_put_right_with_watchlist_requests_off_too(self, world, monkeypatch):
        """The clips stay for days, and people can still ask in Overseerr."""
        world.mode("off")
        with world.sessions() as session:
            session.add(Collection(slug="clips", name="Clips", enabled=True, trailer_row=True))
            session.commit()
        asked = []
        monkeypatch.setattr(overseerr, "put_right", lambda state, only: asked.append((state, only)))

        _run(world)

        assert asked == [(world.state, None)]

    @pytest.mark.parametrize("mode", ["wait", "off"])
    def test_only_what_was_there_at_the_first_read_has_no_date(self, world, mode):
        world.mode(mode)
        with world.sessions() as session:
            session.add(Collection(slug="saved", name="Saved", enabled=True, watchlist_row=True))
            session.commit()
        world.lists[ALEX] = [1]
        _run(world)
        world.lists[ALEX] = [1, 2]
        _run(world)

        _change_mode(world, "send_all")
        _run(world)

        assert {k: r.already_listed for k, r in _listed(world, "alex").items()} == {1: True, 2: False}

    def test_a_title_taken_off_and_added_again_has_a_date(self, world):
        for listed in ([1, 2], [2], [1, 2]):
            world.lists[ALEX] = listed
            _run(world)

        assert not _listed(world, "alex")[1].already_listed

    def test_what_was_added_while_nothing_was_read_has_no_date(self, world):
        world.lists[ALEX] = [1]
        _run(world)
        _change_mode(world, "off")
        _run(world)
        world.lists[ALEX] = [1, 2]
        _change_mode(world, "wait")

        _run(world)

        assert _listed(world, "alex")[2].already_listed

    def test_what_was_added_to_an_empty_list_while_nothing_was_read_has_no_date(self, world):
        world.mode("wait")
        _run(world)
        world.mode("off")
        _run(world)
        world.lists[ALEX] = [1]
        world.mode("wait")

        _run(world)

        assert _listed(world, "alex")[1].already_listed

    def test_titles_the_other_source_did_not_have_are_not_new_when_they_return(self, world, monkeypatch):
        world.lists[ALEX] = [1, 2, 3]
        _run(world)
        plex, world.lists[ALEX] = world.lists[ALEX], []
        service, no_seerr = world.state.run_service, world.state.run_service.build_request_sources_only
        with monkeypatch.context() as through_seerr:
            _seerr(world, through_seerr, {ALEX: [1]})
            _run(world)
        service.build_request_sources_only = no_seerr
        assert _listed(world, "alex")[2].gone_at is not None
        world.lists[ALEX] = plex

        _run(world)

        assert all(row.already_listed and row.gone_at is None for row in _listed(world, "alex").values())


class TestFiling:
    def test_missing_titles_wait_in_the_inbox_and_owned_ones_do_not(self, world):
        world.lists[ALEX] = [1, 2]
        world.lists[SAM] = [2]
        world.owned.add(("movie", 1))

        _run(world)

        assert _inbox(world) == {2: "pending"}
        with world.sessions() as session:
            row = session.query(RequestCandidate).one()
            assert row.demand == 2
            assert {w["row"] for w in row.why} == {"Watchlist"}
        assert world.sent == []

    @pytest.mark.parametrize("followed", [True, False])
    def test_the_libraries_are_listed_only_while_plex_is_not_followed(self, world, monkeypatch, followed):
        asked = []

        def owned_titles(_state, _keys, *, followed):
            asked.append(followed)
            return set()

        monkeypatch.setattr(watchlists.library_index, "is_followed", lambda state: state is world.state and followed)
        monkeypatch.setattr(watchlists, "owned_titles", owned_titles)
        world.lists[ALEX] = [1]

        _run(world)

        assert asked == [followed]

    def test_a_title_people_were_only_shown_becomes_a_request_when_somebody_adds_it(self, world):
        with world.sessions() as session:
            shown = {"title": "Film", "wanters": ["sam"], "demand": 1, "why": [{"user": "sam", "source": "suggested"}]}
            session.add(RequestCandidate(tmdb_id=1, media_type="movie", status="suggested", **shown))
            session.commit()
        world.lists[ALEX] = [1]

        _run(world)

        with world.sessions() as session:
            [row] = session.query(RequestCandidate)
            assert (row.status, row.title, row.wanters, row.demand) == ("pending", "Film 1", ["alex"], 1)
            assert [why["source"] for why in row.why] == ["watchlist"]

    def test_a_dismissed_title_that_people_are_shown_again_can_be_asked_for_by_somebody_new(self, world):
        world.lists[ALEX] = [1]
        _run(world)
        with world.sessions() as session:
            session.query(RequestCandidate).update({"status": "suggested"})
            session.commit()
        _run(world)
        assert _inbox(world) == {1: "suggested"}

        world.lists[SAM] = [1]
        _run(world)

        assert _inbox(world) == {1: "pending"}

    def test_a_title_the_owner_deletes_is_not_filed_again(self, world):
        world.lists[ALEX] = [1]
        _run(world)
        with world.sessions() as session:
            session.query(RequestCandidate).delete()
            session.commit()

        _run(world)

        assert _inbox(world) == {}

    def test_a_dismissed_title_comes_back_only_when_somebody_new_adds_it(self, world):
        world.lists[ALEX] = [1]
        _run(world)
        with world.sessions() as session:
            session.query(RequestCandidate).delete()
            session.commit()
        world.lists[ALEX] = []
        _run(world)
        world.lists[ALEX] = [1]  # hidden and back again: nothing new
        _run(world)
        assert _inbox(world) == {}

        world.lists[SAM] = [1]
        _run(world)

        assert _inbox(world) == {1: "pending"}

    def test_a_dismissed_title_still_comes_back_when_the_first_check_could_not_file_it(self, world, monkeypatch):
        world.lists[ALEX] = [1]
        _run(world)
        with world.sessions() as session:
            session.query(RequestCandidate).delete()
            session.commit()
        world.lists[SAM] = [1]
        with monkeypatch.context() as unread:
            unread.setattr(watchlists, "owned_titles", lambda _state, _keys, *, followed: None)
            _run(world)
        assert _inbox(world) == {}

        _run(world)

        assert _inbox(world) == {1: "pending"}

    def test_a_title_deleted_after_the_second_person_added_it_stays_deleted(self, world):
        world.lists[ALEX] = [1]
        _run(world)
        world.lists[SAM] = [1]
        _run(world)
        with world.sessions() as session:
            session.query(RequestCandidate).delete()
            session.commit()

        _run(world)

        assert _inbox(world) == {}

    def test_a_title_filed_before_held_ones_were_kept_apart_stays_out(self, world):
        world.owned.add(("movie", 1))
        world.lists[ALEX] = [1]
        _run(world)
        world.owned.clear()
        with world.sessions() as session:
            store = SettingsStore(session, world.secrets)
            saved = dict(store.get(WATCHLIST_STATE_KEY))
            del saved["held"]
            store.set(WATCHLIST_STATE_KEY, saved)
        world.lists[SAM] = [1]

        _run(world)

        assert _inbox(world) == {}

    def test_a_title_a_library_held_stays_out_when_somebody_new_adds_it(self, world):
        world.owned.add(("movie", 1))
        world.lists[ALEX] = [1]
        _run(world)
        world.owned.clear()
        world.lists[SAM] = [1]

        _run(world)

        assert _inbox(world) == {}

    def test_a_title_the_server_once_had_is_left_out(self, world):
        with world.sessions() as session:
            user = session.query(User).filter_by(username="alex").one()
            session.add(PickRow(user_id=user.id, tmdb_id=1, media_type="movie", title="Film 1", rank=1, rating_key=10))
            session.commit()
        world.lists[ALEX] = [1]

        _run(world)

        assert _inbox(world) == {}


class TestSending:
    def test_titles_already_listed_at_the_switch_always_wait(self, world):
        world.mode("send_all")
        world.lists[ALEX] = [1]
        _run(world)
        world.lists[ALEX] = [1, 2]
        world.lists[SAM] = []

        _run(world)

        assert world.sent == [2]
        assert _inbox(world) == {1: "pending", 2: "sent"}

    def test_the_first_titles_on_a_list_that_was_empty_are_sent_and_dated(self, world):
        _switch_on(world, "send_all")
        _run(world)
        world.lists[ALEX] = [1]
        _run(world)
        world.lists[ALEX] = [1, 2]

        _run(world)

        assert world.sent == [1, 2]
        assert not any(row.already_listed for row in _listed(world, "alex").values())

    def test_a_long_list_that_comes_out_of_hiding_waits(self, world):
        _switch_on(world, "send_all")
        _run(world)
        world.lists[ALEX] = [1, 2, 3, 4, 5, 6]
        _run(world)
        world.lists[ALEX] = [1, 2, 3, 4, 5, 6, 7]

        _run(world)

        assert world.sent == [7]
        assert [i for i, row in _listed(world, "alex").items() if row.already_listed] == [1, 2, 3, 4, 5, 6]

    def test_the_first_page_of_a_list_that_failed_part_way_is_not_taken_as_new(self, world):
        _switch_on(world, "send_all")
        _run(world)
        world.lists[ALEX] = [1, 2]
        world.partial.add(ALEX)

        _run(world)

        assert world.sent == []

    @pytest.mark.parametrize("change", ["the mode", "a read from before"])
    def test_an_empty_read_from_before_a_switch_does_not_make_the_next_list_new(self, world, change):
        _switch_on(world, "wait")
        if change == "the mode":
            _run(world)
            _change_mode(world, "send_all")
        else:
            world.during_read.append(lambda: _change_mode(world, "send_all"))
            _run(world)
            world.during_read.clear()
        world.lists[ALEX] = [1]

        _run(world)

        assert world.sent == []

    def test_someone_who_just_added_a_title_gets_it_though_another_had_it_listed_before(self, world):
        world.lists[ALEX], world.lists[SAM] = [1, 9], [8]
        _switch_on(world, "send_all")
        _run(world)
        world.lists[SAM] = [8, 9]

        _run(world)

        assert world.sent == [9]
        with world.sessions() as session:
            charged = [c.request_body["watchlist_user_id"] for c in session.query(AssistantRequestDispatch)]
        assert charged == [_user_id(world, "sam")]

    def test_what_is_added_while_requests_are_off_waits_when_they_come_back(self, world):
        def save(value: bool) -> None:
            with world.sessions() as session:
                mutation = mutations.prepare_settings_in_session(
                    session, world.state.secrets, {"requests.enabled": value}
                )
                mutations.apply_settings_in_session(session, world.state.secrets, mutation)
                session.commit()

        world.mode("send_all")
        world.lists[ALEX] = [1]
        _run(world)
        save(False)
        world.lists[ALEX] = [1, 2]
        _run(world)
        save(True)

        _run(world)

        assert world.sent == []
        assert _inbox(world) == {1: "pending", 2: "pending"}

    def test_switching_on_marks_what_was_read_before_and_queues_a_read(self, world):
        world.mode("off")
        with world.sessions() as session:
            session.add(Collection(slug="saved", name="Saved", enabled=True, watchlist_row=True))
            session.commit()
        world.lists[ALEX] = [1]
        _run(world)

        with world.sessions() as session:
            mutation = mutations.prepare_settings_in_session(
                session, world.state.secrets, {"requests.watchlist_mode": "send_all"}
            )
            mutations.apply_settings_in_session(session, world.state.secrets, mutation)
            session.commit()

        assert _listed(world, "alex")[1].before_switch
        with world.sessions() as session:
            assert session.query(Job).filter_by(kind="watchlists.read").count() == 1

    def test_one_send_for_a_title_several_people_want(self, world):
        world.mode("send_all")
        world.lists[ALEX] = [9]
        world.lists[SAM] = [9]
        _run(world)  # their first read: everything waits
        world.lists[ALEX] = [9, 1]
        world.lists[SAM] = [9, 1]

        _run(world)
        _run(world)

        assert world.sent == [1]

    def test_the_weekly_limit_is_per_person(self, world):
        world.mode("send_all", requests__watchlist_weekly=2)
        world.lists[ALEX], world.lists[SAM] = [100], [200]
        _run(world)
        world.lists[ALEX], world.lists[SAM] = [100, 1, 2, 3], [200, 4]

        _run(world)
        _run(world)

        assert sorted(world.sent) == [1, 2, 4]
        with world.sessions() as session:
            charged = [c.request_body["watchlist_user_id"] for c in session.query(AssistantRequestDispatch)]
        assert len(charged) == 3

    @pytest.mark.parametrize("read", ["unknown title", "failed part way", "empty or hidden"])
    def test_a_title_the_last_read_did_not_show_waits_until_it_is_seen_again(self, world, read):
        world.lists[ALEX] = [9]
        _switch_on(world, "send_all")
        _run(world)
        world.mode("send_all", requests__watchlist_weekly=1)
        world.lists[ALEX] = [9, 1, 2]
        _run(world)
        waiting = ({1, 2} - set(world.sent)).pop()
        with world.sessions() as session:
            session.query(AssistantRequestDispatch).update({"created_at": datetime.now(UTC) - timedelta(days=8)})
            session.commit()
        world.lists[ALEX] = [] if read == "empty or hidden" else [9]
        if world.lists[ALEX]:
            world.partial.add(ALEX)
        if read == "unknown title":
            world.unknown.add(ALEX)

        _run(world)

        assert waiting not in world.sent

        world.lists[ALEX] = [9, waiting]
        world.partial.clear()
        _run(world)

        assert waiting in world.sent

    def test_an_old_send_no_longer_counts(self, world):
        world.mode("send_all", requests__watchlist_weekly=1)
        world.lists[ALEX] = [100]
        _run(world)
        world.lists[ALEX] = [100, 1, 2]
        _run(world)
        with world.sessions() as session:
            session.query(AssistantRequestDispatch).update(
                {AssistantRequestDispatch.created_at: datetime.now(UTC) - timedelta(days=8)}
            )
            session.commit()

        _run(world)

        assert sorted(world.sent) == [1, 2]

    def test_a_title_suggested_to_someone_else_is_sent_only_when_added_after_that(self, world):
        world.mode("send_suggested")
        world.lists[SAM] = [100]
        _run(world)
        world.lists[SAM] = [100, 1]
        _run(world)
        _offer(world, "alex", 1)
        _offer(world, "alex", 2)
        world.lists[SAM] = [100, 1, 2, 3]

        _run(world)

        assert world.sent == [2]

    @pytest.mark.parametrize("gap", ["hidden", "failed", "paused"])
    def test_a_title_added_while_a_list_was_not_read_is_no_answer_to_someone_elses_suggestion(self, world, gap):
        def paused(value: bool) -> None:
            with world.sessions() as session:
                session.query(User).filter_by(username="sam").one().prefs = {"paused": value}
                session.commit()

        world.mode("send_suggested")
        world.lists[ALEX] = [200]
        world.lists[SAM] = [100]
        _run(world)
        if gap == "hidden":
            world.lists[SAM] = []
        elif gap == "failed":
            world.whys[SAM] = "failed"
        else:
            paused(True)
        _run(world)
        _offer(world, "alex", 1)
        world.lists[SAM] = [100, 1]
        world.whys.clear()
        paused(False)

        _run(world)

        assert world.sent == []
        assert set(_inbox(world)) == {1, 100, 200}, "it still waits for the owner"

        _offer(world, "alex", 2)
        world.lists[SAM] = [100, 1, 2]
        _run(world)

        assert world.sent == [2], "added while the list was being read again"

    def test_overseerrs_copy_never_answers_someone_elses_suggestion(self, world, monkeypatch):
        world.mode("send_suggested")
        _seerr(world, monkeypatch, {SAM: [100]})
        _run(world)
        _seerr(world, monkeypatch, {SAM: [100, 1]})
        _run(world)
        _offer(world, "alex", 1)
        for copy in ([100], [100, 1]):
            _seerr(world, monkeypatch, {SAM: copy})
            _run(world)

        assert world.sent == []

    def test_send_suggested_sends_only_what_was_suggested(self, world):
        world.mode("send_suggested")
        world.lists[ALEX] = [100]
        _run(world)
        with world.sessions() as session:
            user = session.query(User).filter_by(username="alex").one()
            session.add(PickOffer(user_id=user.id, tmdb_id=2, media="movie", channel="email"))
            session.commit()
        world.lists[ALEX] = [100, 1, 2]

        _run(world)

        assert world.sent == [2]

    def test_a_first_add_after_being_offered_is_sent_and_the_rest_of_that_read_waits(self, world):
        _offer(world, "alex", 1)  # before the switch
        _switch_on(world, "send_suggested")
        _offer(world, "alex", 2)
        world.lists[ALEX] = [1, 2, 3]

        _run(world)

        rows = _listed(world, "alex")
        assert {i: rows[i].before_switch for i in rows} == {1: True, 2: False, 3: True}
        assert world.sent == [2]

    def test_safe_mode_claims_and_sends_nothing(self, world, monkeypatch):
        world.mode("send_all")
        world.lists[ALEX] = [100]
        _run(world)
        world.lists[ALEX] = [100, 1]
        monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")

        result = _run(world)

        assert "Safe mode is on, so nothing was sent" in result["detail"]
        assert world.sent == []
        assert _inbox(world)[1] == "pending"
        with world.sessions() as session:
            assert session.query(AssistantRequestDispatch).count() == 0
            assert session.query(Event).count() == 0

    def test_pause_all_sends_nothing(self, world):
        world.mode("send_all", paused_all=True)
        world.lists[ALEX] = [100]
        _run(world)
        world.lists[ALEX] = [100, 1]

        _run(world)

        assert world.sent == []


DRAMA = HoldFilter(genres=frozenset({18}))


@pytest.mark.parametrize(
    ("media", "settings", "reason"),
    [
        (MediaType.MOVIE, {"language_mode": "only", "preferred_languages": ("en",)}, "not in a language you request"),
        (MediaType.MOVIE, {"hold_movies": DRAMA}, "held by your request filter: genre Drama"),
        (MediaType.MOVIE, {"radarr": None}, "Radarr isn't fully set up."),
        (MediaType.SHOW, {}, "no TheTVDB id on TMDB"),
        (MediaType.MOVIE, {"language_mode": "prefer", "preferred_languages": ("en",), "min_rating": 9.9}, ""),
    ],
    ids=["language", "genre", "no app", "no tvdb id", "below a number for titles nobody asked for"],
)
def test_what_someone_asked_for_waits_for_the_same_reasons_as_a_title_a_run_found(world, media, settings, reason):
    _switch_on(world, "send_all")
    _run(world)
    world.state.requests = replace(world.state.requests, **settings)
    world.shows[2] = media
    world.lists[ALEX] = [2]

    _run(world)

    assert world.sent == ([] if reason else [2])
    with world.sessions() as session:
        [row] = session.query(RequestCandidate).filter_by(tmdb_id=2)
        assert row.detail.startswith(reason) if reason else row.status == "sent"


class TestTheRowThatFoundATitle:
    @staticmethod
    def _found(world, username: str, tmdb_id: int, row_slug: str) -> None:
        user_id = _user_id(world, username)
        with world.sessions() as session:
            session.add(MissingPick(user_id=user_id, tmdb_id=tmdb_id, media="movie", row_slug=row_slug))
            session.commit()

    @staticmethod
    def _row(world, slug: str, **columns) -> None:
        with world.sessions() as session:
            session.add(Collection(slug=slug, name=slug, media="movies", **{"enabled": True, **columns}))
            session.commit()

    def test_a_request_is_filed_under_the_askers_row_then_anyones(self, world):
        self._row(world, "sams")
        self._row(world, "alexs")
        self._found(world, "sam", 1, "sams")
        self._found(world, "alex", 1, "alexs")
        self._found(world, "sam", 2, "sams")
        world.lists[ALEX] = [1, 2, 3]

        _run(world)

        with world.sessions() as session:
            assert {row.tmdb_id: row.row_slug for row in session.query(RequestCandidate)} == {
                1: "alexs",
                2: "sams",
                3: None,
            }

    def test_a_row_or_person_switched_off_gives_a_request_no_row(self, world):
        self._row(world, "off", enabled=False)
        self._row(world, "sams")
        self._found(world, "alex", 1, "off")
        self._found(world, "sam", 2, "sams")
        with world.sessions() as session:
            session.query(User).filter_by(username="sam").one().enabled = False
            session.commit()
        world.lists[ALEX] = [1, 2]

        _run(world)

        with world.sessions() as session:
            assert [row.row_slug for row in session.query(RequestCandidate)] == [None, None]

    def test_a_request_goes_by_that_rows_own_settings(self, world):
        self._row(world, "kids", req_radarr_root_folder="/kids")
        self._found(world, "alex", 2, "kids")
        _switch_on(world, "send_all")
        world.lists[ALEX] = [1]
        _run(world)
        world.lists[ALEX] = [1, 2, 3]

        _run(world)

        with world.sessions() as session:
            folders = {
                c.request_body["title"]["tmdb_id"]: c.request_body["target"]["root_folder"]
                for c in session.query(AssistantRequestDispatch)
            }
        assert folders == {2: "/kids", 3: "/movies"}


class TestOnlyAWholeReadFromOneSourceIsABaseline:
    def test_titles_found_after_a_partial_first_read_wait(self, world):
        world.mode("send_all")
        world.lists[ALEX] = [1]
        world.partial.add(ALEX)
        _run(world)
        world.partial.clear()
        world.lists[ALEX] = [1, 2]

        _run(world)

        assert world.sent == []
        assert _listed(world, "alex")[2].before_switch

    def test_titles_found_after_an_overseerr_first_read_wait(self, world, monkeypatch):
        world.mode("send_all")
        world.whys[ALEX] = "private"
        _seerr(world, monkeypatch, {ALEX: [1]})
        _run(world)
        world.whys.clear()
        world.lists[ALEX] = [1, 2]

        _run(world)

        assert world.sent == []
        assert _saved(world)["baselined"][str(_user_id(world, "alex"))] == "plex"

    def test_a_hidden_list_overseerr_could_not_read_at_first_waits(self, world, monkeypatch):
        """While Overseerr is down a hidden list looks the same as an empty one."""
        _switch_on(world, "send_all")
        world.whys[ALEX] = "private"
        _run(world)
        _seerr(world, monkeypatch, {ALEX: [1, 2]})
        _run(world)
        _seerr(world, monkeypatch, {ALEX: [1, 2, 3]})

        _run(world)

        assert world.sent == [3]
        assert {i for i, row in _listed(world, "alex").items() if row.already_listed} == {1, 2}

    def test_a_failed_read_is_not_replaced_and_sends_nothing(self, world, monkeypatch):
        world.mode("send_all", requests__watchlist_weekly=1)
        world.lists[ALEX] = [100]
        _run(world)
        world.lists[ALEX] = [100, 1, 2]
        _run(world)  # one goes, the weekly limit holds the other
        with world.sessions() as session:
            session.query(AssistantRequestDispatch).delete()
            session.commit()
        sent = list(world.sent)
        world.whys[ALEX] = "failed"
        _seerr(world, monkeypatch, {ALEX: [100, 3]})

        _run(world)

        assert world.sent == sent and len(sent) == 1
        assert set(_listed(world, "alex")) == {100, 1, 2}
        assert all(row.gone_at is None for row in _listed(world, "alex").values())

    def test_moving_from_waiting_to_sending_holds_what_is_listed(self, world):
        world.lists[ALEX] = [1]
        _run(world)
        world.lists[ALEX] = [1, 2]
        _run(world)
        _change_mode(world, "send_all")
        world.lists[ALEX] = [1, 2, 3]

        _run(world)

        assert world.sent == []
        assert all(row.before_switch for row in _listed(world, "alex").values())

    def test_moving_from_suggested_to_all_holds_what_is_listed(self, world):
        _switch_on(world, "send_suggested")
        world.lists[ALEX] = [1]
        _run(world)
        world.lists[ALEX] = [1, 2]
        _run(world)
        _change_mode(world, "send_all")

        _run(world)
        world.lists[ALEX] = [1, 2, 3]
        _run(world)

        assert world.sent == [3]

    def test_a_title_plex_tv_does_not_know_holds_nobodys_list_back(self, world):
        _switch_on(world, "send_all")
        world.partial.add(ALEX)
        world.unknown.add(ALEX)
        world.lists[ALEX] = [1]
        _run(world)
        world.lists[ALEX] = [1, 2]

        _run(world)

        assert world.sent == [2]


class TestWhatChangesDuringAPass:
    def test_turning_it_off_during_the_read_files_and_sends_nothing(self, world):
        world.mode("send_all")
        world.lists[ALEX] = [1]
        world.during_read.append(lambda: world.mode("off"))

        _run(world)

        assert (_inbox(world), world.sent) == ({}, [])

    def test_turning_it_off_after_filing_sends_nothing(self, world, monkeypatch):
        world.mode("send_all")
        world.lists[ALEX] = [100]
        _run(world)
        world.lists[ALEX] = [100, 1]

        def apps(_cfg, _tmdb, titles):
            if _inbox(world).get(1) == "pending":
                world.mode("wait")
            return titles

        monkeypatch.setattr(watchlists, "drop_what_apps_have", apps)

        _run(world)

        assert world.sent == []

    def test_someone_switched_off_during_the_read_is_not_written_back(self, world):
        def switch_off():
            with world.sessions() as session:
                session.query(User).filter_by(username="alex").update({User.enabled: False})
                session.commit()

        world.lists[ALEX] = [1]
        world.during_read.append(switch_off)

        _run(world)

        assert _listed(world, "alex") == {}
        assert _inbox(world) == {}

    def test_a_title_the_app_has_already_is_not_filed_and_is_remembered(self, world, monkeypatch):
        world.lists[ALEX] = [1, 2]
        monkeypatch.setattr(
            watchlists, "drop_what_apps_have", lambda _c, _t, titles: [t for t in titles if t.tmdb_id != 2]
        )

        _run(world)

        assert _inbox(world) == {1: "pending"}
        with world.sessions() as session:
            assert watchlists.titles_apps_have(session) == {("movie", 2)}


class TestWhatIsNeverFiledAgain:
    def test_a_title_seen_in_a_library_stays_out_once_deleted(self, world):
        world.lists[ALEX] = [1]
        world.owned.add(("movie", 1))
        _run(world)
        world.owned.clear()

        _run(world)

        assert _inbox(world) == {}

    def test_pausing_someone_brings_nothing_deleted_back(self, world):
        world.lists[ALEX] = [1]
        world.lists[SAM] = [2]
        _run(world)
        with world.sessions() as session:
            session.query(RequestCandidate).delete()
            session.query(User).filter_by(username="alex").one().prefs = {"paused": True}
            session.commit()
        _run(world)
        with world.sessions() as session:
            session.query(User).filter_by(username="alex").one().prefs = {}
            session.commit()

        _run(world)

        assert _inbox(world) == {}


def test_removing_someone_takes_them_out_of_the_state_and_off_their_sends(world):
    world.mode("send_all")
    world.lists[ALEX] = [100]
    world.whys[SAM] = "private"
    _run(world)
    world.lists[ALEX] = [100, 1]
    _run(world)
    alex, sam = _user_id(world, "alex"), _user_id(world, "sam")

    with world.sessions() as session:
        watchlists.forget_person_in_session(session, alex)
        watchlists.forget_person_in_session(session, sam)
        session.commit()

    assert (_saved(world)["baselined"], _saved(world)["known"], _saved(world)["people"]) == ({}, {}, {})
    with world.sessions() as session:
        claim = session.query(AssistantRequestDispatch).one()
        assert "watchlist_user_id" not in claim.request_body


@pytest.mark.parametrize(("outcome", "retried"), [("skipped_not_sent", True), ("skipped_refused", False)])
def test_only_a_send_the_app_refused_waits_a_day(world, monkeypatch, outcome, retried):
    working = request_send.request_titles_by_row

    def fails(configs, tmdb, claims, *, dry_run, batch):
        title = claims[0][1]
        return RequestReport(outcomes=[RequestOutcome(title.tmdb_id, title.title, title.media_type, outcome, "No")])

    world.mode("send_all")
    world.lists[ALEX] = [100]
    _run(world)
    world.lists[ALEX] = [100, 1]
    monkeypatch.setattr(request_send, "request_titles_by_row", fails)
    _run(world)
    monkeypatch.setattr(request_send, "request_titles_by_row", working)

    _run(world)

    assert world.sent == ([1] if retried else [])


@pytest.mark.parametrize(
    ("mode", "offered_to", "reason"),
    [
        ("send_suggested", None, "Waiting: Shortlist didn't suggest this one."),
        ("send_suggested", "alex", "Waiting: it may already have been on a Watchlist when you last changed this."),
        ("wait", None, None),
    ],
)
def test_a_listed_title_never_suggested_says_why_it_waits(world, mode, offered_to, reason):
    world.mode(mode)
    world.lists[ALEX] = [1]
    _run(world)
    if offered_to:
        _offer(world, offered_to, 1)

    with world.sessions() as session:
        reasons = watchlists.waiting_reasons(session, world.secrets, [("movie", 1), ("movie", 2)])

    assert reasons.get(("movie", 1)) == reason
    assert ("movie", 2) not in reasons  # on nobody's Watchlist


class TestReadingOnlySomePeople:
    """The feed showed them adding something, so only their lists are read."""

    def test_what_is_on_file_about_everyone_else_stays(self, world):
        world.lists.update({ALEX: [1], SAM: [2]})
        world.whys[SAM] = "failed"
        _run(world)
        before = _saved(world)
        sam = str(_user_id(world, "sam"))
        assert before["people"] == {sam: "failed"}
        del world.whys[SAM]
        world.lists.update({ALEX: [1, 3], SAM: [2, 4]})

        result = watchlists.run_watchlists(world.state, [ALEX])

        after = _saved(world)
        assert result["detail"].startswith("Read 1 of 1 Watchlists")
        assert set(_listed(world, "alex")) == {1, 3} and set(_listed(world, "sam")) == set()
        assert after["read_at"] == before["read_at"]
        assert after["people"] == {sam: "failed"}
        assert after["known"] == before["known"] and after["baselined"] == before["baselined"]

    def test_another_persons_title_an_app_has_is_still_remembered(self, world, monkeypatch):
        world.lists[SAM] = [2]
        monkeypatch.setattr(watchlists, "drop_what_apps_have", lambda _cfg, _tmdb, titles: [])
        _run(world)
        world.lists[ALEX] = [1]

        watchlists.run_watchlists(world.state, [ALEX])

        assert sorted(map(tuple, _saved(world)["in_apps"])) == [("movie", 1), ("movie", 2)]

    def test_a_title_two_people_list_names_them_both_and_goes_for_the_one_who_added_it(self, world):
        _switch_on(world, "send_all")
        world.lists.update({SAM: [9], ALEX: [8]})
        _run(world)
        assert world.sent == [], "already listed at the switch, so both wait"
        with world.sessions() as session:
            session.query(RequestCandidate).filter_by(tmdb_id=9).delete()  # filed again when somebody new adds it
            session.commit()
        world.lists[ALEX] = [8, 9]

        watchlists.run_watchlists(world.state, [ALEX])

        assert world.sent == [9]
        with world.sessions() as session:
            [row] = session.query(RequestCandidate).filter_by(tmdb_id=9)
            assert sorted(why["user"] for why in row.why) == ["alex", "sam"]

    def test_the_job_reads_only_the_people_it_names(self, world):
        world.lists.update({ALEX: [1], SAM: [2]})

        jobs._HANDLERS["watchlists.read"](world.state, {"accounts": [SAM]})

        assert set(_listed(world, "sam")) == {2} and set(_listed(world, "alex")) == set()


def test_overseerr_is_put_right_before_a_send_and_the_clips_of_what_was_asked_for_go(world, monkeypatch):
    calls: list[tuple] = []
    _switch_on(world, "send_all")
    world.lists[ALEX] = [1]
    _run(world)
    sending = request_send.request_titles_by_row

    def send(*args, **kwargs):
        calls.append(("send",))
        return sending(*args, **kwargs)

    monkeypatch.setattr(request_send, "request_titles_by_row", send)
    monkeypatch.setattr(
        overseerr, "put_right", lambda _state, only=None: calls.append(("put right", only and list(only)))
    )
    monkeypatch.setattr(overseerr, "drop_clips", lambda _state, asked: calls.append(("drop", list(asked))))
    world.lists[ALEX] = [1, 2]

    _run(world)

    assert calls == [
        ("put right", None),
        ("put right", [("movie", 2)]),
        ("send",),
        ("drop", [("movie", 2)]),
    ]


def _libraries(world) -> set[tuple[str, int]]:
    """Give the server libraries to look arrivals up in. Returns what they hold, for the test to fill."""
    held: set[tuple[str, int]] = set()
    plex = SimpleNamespace(
        sections=lambda: [SimpleNamespace(key=1)],
        clip_items=lambda keys: {key: key for key in keys},
        holds_real_title=lambda _item: True,
    )

    def by_tmdb(media, ids, _libraries):
        return [SimpleNamespace(rating_key=n, tmdb_id=n, media=media) for n in ids if (media.value, n) in held]

    table = SimpleNamespace(by_tmdb=by_tmdb, section_keys=lambda: {"1"})
    world.state.run_service.build_context = lambda **_: SimpleNamespace(plex=plex, library_table=table)
    return held


def test_a_title_that_lands_after_it_was_listed_is_noticed_and_one_listed_again_starts_over(world):
    held = _libraries(world)
    world.lists[ALEX] = [1]
    _run(world)
    assert _listed(world, "alex")[1].arrival == "awaited"

    held.add(("movie", 1))
    _run(world)
    assert _listed(world, "alex")[1].arrival == "arrived"
    with world.state.sessions() as session:
        assert session.query(Job).filter_by(kind="email.requests").count() == 1
        row = session.query(WatchlistTitle).filter_by(tmdb_id=1).one()
        row.arrival, row.asked_told_at = "done", datetime.now(UTC) - timedelta(days=30)
        row.gone_at = datetime.now(UTC)
        session.commit()

    held.clear()  # it was deleted from the library, and Alex asks again
    _run(world)
    again = _listed(world, "alex")[1]
    assert (again.gone_at, again.arrival, again.asked_told_at) == (None, "awaited", None)


def test_a_title_that_drops_out_of_an_overseerr_list_and_returns_is_no_new_request(world, monkeypatch):
    lists = {ALEX: [1]}
    _seerr(world, monkeypatch, lists)
    _run(world)
    assert _listed(world, "alex")[1].asked_told_at is None
    with world.state.sessions() as session:
        session.query(WatchlistTitle).update({"gone_at": datetime.now(UTC)})
        session.commit()

    _run(world)

    again = _listed(world, "alex")[1]
    assert again.gone_at is None and again.asked_told_at is not None


def test_nothing_is_awaited_once_nobody_reads_the_watchlists(world):
    _libraries(world)
    world.lists[ALEX] = [1]
    _run(world)
    assert _listed(world, "alex")[1].arrival == "awaited"
    world.mode("off")

    assert "none were read" in _run(world)["detail"]

    assert _listed(world, "alex")[1].arrival == ""
