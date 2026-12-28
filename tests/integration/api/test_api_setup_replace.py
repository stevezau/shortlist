"""`POST /api/setup/replace`: what it refuses, leaving everything as it was, and what it changes when it goes ahead."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from shortlist.engine.models import MediaType
from shortlist.server.api import setup as setup_api
from shortlist.server.auth import SESSION_COOKIE, session_serializer
from shortlist.server.db.models import (
    Collection,
    Event,
    Job,
    Run,
    RunSharedRow,
    Server,
    Setting,
    TrailerFile,
    User,
    WatchedTitle,
)
from shortlist.server.services.setup import server_replace
from shortlist.server.services.trailers import check as trailer_check
from shortlist.server.settings_store import SettingsStore
from tests.integration.conftest import OWNER_ID, store_plex_token

OLD_URL = "http://pms:32400"
NEW_URL = "http://new:32400"
CHOICE = {"plex_url": NEW_URL, "machine_id": "m2", "owner_account_id": OWNER_ID}


class _Section:
    def __init__(self, key: int, title: str, kind: str = "movie") -> None:
        self.key, self.title, self.type = key, title, kind


class NewServer:
    """What the replacement reads of each Plex server, and of plex.tv's shares."""

    sections: tuple = (_Section(7, "Movies"),)
    old_rows: tuple = ()
    old_rows_readable: bool = True
    shared_with: tuple = (555000100,)


@pytest.fixture
def plex(client: TestClient, answering_pms, monkeypatch) -> Iterator[NewServer]:
    """A linked install (`m1`) with a row limited to a library, beside a reachable replacement (`m2`)."""
    fake = NewServer()

    class Pms:
        def __init__(self, url: str, token: str, **_: object) -> None:
            self.asked = (url, token)

        def sections(self):
            assert self.asked == (NEW_URL, "owner-token")
            return list(fake.sections)

        def owned_row_surfaces(self, *, flags: bool = True):
            assert self.asked == (OLD_URL, "old-token")
            if not fake.old_rows_readable:
                raise RuntimeError("unreadable")
            return list(fake.old_rows)

    class PlexTv:
        def __init__(self, token: str, machine_id: str) -> None:
            pass

        def shared_server_tokens(self):
            return dict.fromkeys(fake.shared_with, "t")

    answering_pms("m2")
    monkeypatch.setattr(server_replace, "PlexClient", Pms)
    monkeypatch.setattr(server_replace, "PlexTvClient", PlexTv)
    store_plex_token(client, "old-token")
    client.app.state.pending_plex_tokens[OWNER_ID] = "owner-token"
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("plex.url", OLD_URL)
        sarah = session.query(User).filter_by(username="sarah").one()
        session.add(Collection(slug="four-k", name="Weekend 4K", library_keys=["3"]))
        session.add(Collection(slug="films", name="Films", library_keys=["1"]))
        for key, section, library in ((11, "1", "Movies"), (12, "3", "4K Movies")):
            session.add(
                WatchedTitle(
                    user_id=sarah.id,
                    section_key=section,
                    library=library,
                    rating_key=key,
                    tmdb_id=key,
                    media_type="movie",
                    viewed_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        session.commit()
    owned = [{"clientIdentifier": m, "provides": "server", "owned": True} for m in ("m1", "m2")]
    with respx.mock(assert_all_called=False) as router:
        router.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=owned))
        fake.old_identity = router.get(f"{OLD_URL}/identity").mock(side_effect=httpx.ConnectError("gone"))
        yield fake


def _stored(client: TestClient) -> tuple:
    with client.app.state.sessions() as session:
        return (
            [(s.machine_id, s.url) for s in session.query(Server)],
            sorted((s.key, str(s.value)) for s in session.query(Setting) if s.key.startswith("plex.")),
            sorted((w.section_key, w.rating_key) for w in session.query(WatchedTitle)),
            sorted((c.slug, c.enabled, str(c.library_keys)) for c in session.query(Collection)),
        )


def _replace(client: TestClient, *, dry_run: bool = False, **choice) -> httpx.Response:
    return client.post("/api/setup/replace", json={**CHOICE, **choice, "dry_run": dry_run})


def _refused(client: TestClient, status: int, words: str, **kwargs) -> None:
    before = _stored(client)
    answer = _replace(client, **kwargs)
    assert answer.status_code == status, answer.text
    assert words in answer.json()["detail"]
    assert _stored(client) == before


class TestRefusals:
    def test_the_server_already_linked(self, client: TestClient, plex: NewServer):
        _refused(client, 409, "already uses", machine_id="m1")

    def test_a_server_the_account_does_not_own(self, client: TestClient, plex: NewServer):
        _refused(client, 403, "your own account owns", machine_id="m3")

    def test_an_owner_other_than_the_linked_one(self, client: TestClient, plex: NewServer):
        _refused(client, 403, "owns Shortlist", owner_account_id=OWNER_ID + 1)

    def test_an_address_that_answers_as_another_machine(self, client: TestClient, plex: NewServer, answering_pms):
        answering_pms("m3")

        _refused(client, 409, "different Plex server")

    def test_the_old_server_still_holding_rows(self, client: TestClient, plex: NewServer):
        plex.old_identity.mock(return_value=httpx.Response(200, text='<MediaContainer machineIdentifier="m1"/>'))
        plex.old_rows = ({"title": "Picked for You"},)

        _refused(client, 409, "Uninstall first")

    def test_an_old_server_whose_rows_cannot_be_read(self, client: TestClient, plex: NewServer):
        plex.old_identity.mock(return_value=httpx.Response(200, text='<MediaContainer machineIdentifier="m1"/>'))
        plex.old_rows_readable = False

        _refused(client, 409, "Uninstall first")

    @pytest.mark.parametrize("first", [httpx.Response(503), httpx.ReadTimeout("slow")], ids=["503", "timeout"])
    def test_an_old_server_that_stumbles_once_is_asked_again(
        self, client: TestClient, plex: NewServer, monkeypatch, first
    ):
        waited: list[float] = []
        monkeypatch.setattr(server_replace, "time", SimpleNamespace(sleep=waited.append))
        answer = httpx.Response(200, text='<MediaContainer machineIdentifier="m1"/>')
        plex.old_identity.mock(side_effect=[first, answer])
        plex.old_rows = ({"title": "Picked for You"},)

        _refused(client, 409, "Uninstall first")
        assert waited == [2]

    def test_a_job_that_starts_after_the_first_check(self, client: TestClient, plex: NewServer, monkeypatch):
        def backup_while_a_job_starts(*args, **kwargs):
            with client.app.state.sessions() as session:
                session.add(Job(kind="privacy.sync", status="running"))
                session.commit()
            return "backup"

        dropped: list[object] = []
        monkeypatch.setattr(server_replace, "take_backup", backup_while_a_job_starts)
        monkeypatch.setattr(server_replace, "_drop_library_table", dropped.append)

        _refused(client, 409, "busy")
        assert not dropped, "the copy of the libraries can't be read again from a server that is gone"

    def test_the_linked_server_changing_meanwhile(self, client: TestClient, plex: NewServer, monkeypatch):
        def backup_while_another_server_is_linked(*args, **kwargs):
            with client.app.state.sessions() as session:
                session.query(Server).one().machine_id = "m9"
                session.commit()
            return "backup"

        monkeypatch.setattr(server_replace, "take_backup", backup_while_another_server_is_linked)
        before = _stored(client)

        answer = _replace(client)

        assert answer.status_code == 409
        assert "changed" in answer.json()["detail"]
        assert _stored(client)[1:] == before[1:]

    def test_an_old_server_that_still_answers_without_rows_is_no_obstacle(self, client: TestClient, plex: NewServer):
        plex.old_identity.mock(return_value=httpx.Response(200, text='<MediaContainer machineIdentifier="m1"/>'))

        assert _replace(client).status_code == 200

    def test_a_job_in_progress(self, client: TestClient, plex: NewServer):
        with client.app.state.sessions() as session:
            session.add(Job(kind="privacy.sync", status="running"))
            session.commit()

        _refused(client, 409, "busy")

    def test_a_run_in_progress(self, client: TestClient, plex: NewServer, monkeypatch):
        monkeypatch.setattr(client.app.state.run_service, "is_running", lambda: True)

        _refused(client, 409, "busy")

    def test_a_backup_that_cannot_be_saved(self, client: TestClient, plex: NewServer, monkeypatch):
        monkeypatch.setattr(server_replace, "take_backup", lambda *args, **kwargs: None)

        _refused(client, 500, "backup")

    def test_someone_who_is_not_the_owner(self, client: TestClient, plex: NewServer):
        other = session_serializer(client.app.state.session_secret).dumps({"account_id": 42, "username": "x"})
        client.cookies.set(SESSION_COOKIE, other)
        before = _stored(client)

        assert _replace(client).status_code == 403
        assert _stored(client) == before

    def test_an_api_token(self, client: TestClient, plex: NewServer):
        token = client.post("/api/system/api-token").json()["token"]
        client.cookies.clear()
        before = _stored(client)

        answer = client.post("/api/setup/replace", json=CHOICE, headers={"Authorization": f"Bearer {token}"})

        assert answer.status_code == 403
        assert _stored(client) == before


class TestTrailersAndAfterwards:
    @pytest.mark.parametrize("accepted", [True, False], ids=["accepted", "not accepted"])
    def test_the_new_trailer_library_is_checked_when_folders_are_set(
        self, client: TestClient, plex: NewServer, monkeypatch, accepted
    ):
        checked = []

        def check_media(plex_client, media, folders, **kwargs):
            checked.append((media, folders.local, folders.plex))
            return trailer_check.Result(ok=accepted, section_key="9")

        monkeypatch.setattr(server_replace.trailer_check, "check_media", check_media)
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("trailers.movie_path", "/local")
            store.set("trailers.movie_plex_path", "/plex")
            session.add(TrailerFile(tmdb_id=1, media="movie", section_key="4", folder="f", state="ready"))
            session.commit()

        missing = _replace(client, dry_run=True).json()["libraries_missing"]

        assert checked == [(MediaType.MOVIE, "/local", "/plex")]
        assert ("Clip library for films" in missing) is not accepted
        assert "Clip library for shows" not in missing

    def test_nothing_of_the_old_server_is_left_in_this_process(self, client: TestClient, plex: NewServer, monkeypatch):
        done: list[str] = []

        class Listener:
            def __init__(self, name):
                self._name = name

            async def reconnect(self):
                done.append(f"reconnect {self._name}")

        table = SimpleNamespace(drop_sections=lambda keep: done.append(f"drop {keep}"))
        monkeypatch.setattr(client.app.state.run_service._ctx, "_library_table", table)
        monkeypatch.setattr(client.app.state, "watch_stream", Listener("playback"), raising=False)
        monkeypatch.setattr(client.app.state, "new_accounts", Listener("new accounts"), raising=False)
        monkeypatch.setattr(server_replace.library_index, "forget", lambda: done.append("index"))
        monkeypatch.setattr(setup_api, "rebuild_schedule", lambda app: done.append("schedule"))
        monkeypatch.setattr(server_replace.jobs, "enqueue", lambda sessions, kind, payload=None: done.append(kind))
        with client.app.state.sessions() as session:
            session.add(TrailerFile(tmdb_id=1, media="movie", section_key="4", folder="f", state="ready"))
            session.commit()

        assert _replace(client).status_code == 200

        assert done == [
            "reconnect playback",
            "drop ()",
            "index",
            "library.index",
            "trailers.prepare",
            "schedule",
            "reconnect playback",
            "reconnect new accounts",
        ]


class TestReplacing:
    def test_a_library_read_waiting_to_retry_gives_way_to_a_new_one(self, client: TestClient, plex: NewServer):
        """It has the old server's delay, and perhaps one attempt left."""
        with client.app.state.sessions() as session:
            old = Job(kind="library.index", status="queued", attempts=2, started_at=datetime.now(UTC))
            session.add(old)
            session.commit()
            old_id = old.id

        assert _replace(client).status_code == 200

        with client.app.state.sessions() as session:
            reads = session.query(Job).filter(Job.kind == "library.index").order_by(Job.id).all()
            assert [(job.id == old_id, job.status) for job in reads] == [(True, "done"), (False, "queued")]
            assert reads[1].attempts == 0

    def test_a_dry_run_says_what_would_be_lost_and_changes_nothing(self, client: TestClient, plex: NewServer):
        with client.app.state.sessions() as session:
            session.query(User).filter_by(username="sarah").one().user_type = "shared"
            mike = session.query(User).filter_by(username="mike").one()
            mike.enabled, mike.user_type = True, "shared"
            session.commit()
        before = _stored(client)

        answer = client.post("/api/setup/replace", json=CHOICE)  # no `dry_run`: the default

        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert body["dry_run"] is True
        assert body["libraries_missing"] == ["4K Movies"]
        assert body["rows_switched_off"] == ["Weekend 4K"]
        assert body["people_without_access"] == ["mike"]
        assert _stored(client) == before

    def test_the_new_server_takes_the_old_ones_place(self, client: TestClient, plex: NewServer):
        answer = _replace(client)

        assert answer.status_code == 200, answer.text
        servers, _settings, watched, rows = _stored(client)
        assert servers == [("m2", NEW_URL)]
        assert watched == [("7", -11), ("previous-movie", -12)]
        assert ("films", True, "['7']") in rows and ("four-k", False, "[]") in rows
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            assert (store.get("plex.url"), store.get("plex.token")) == (NEW_URL, "owner-token")
            message = session.query(Event).filter_by(scope="system.server_replaced").one().message
        assert message["rows_switched_off"] == ["Weekend 4K"]
        assert message["libraries_missing"] == ["4K Movies"]
        assert "m2" not in str(message) and "new:32400" not in str(message)
        assert list((client.app.state.config_dir / "backups").glob("*pre-replace*"))

    def test_a_second_server_an_older_version_linked_does_not_get_in_the_way(self, client: TestClient, plex: NewServer):
        with client.app.state.sessions() as session:
            session.add(Server(machine_id="m2", url="http://elsewhere:32400", owner_account_id=OWNER_ID))
            session.commit()

        answer = _replace(client)

        assert answer.status_code == 200, answer.text
        assert _stored(client)[0] == [("m2", NEW_URL)]

    def test_a_library_only_a_shared_row_uses_is_known_by_its_last_run(self, client: TestClient, plex: NewServer):
        plex.sections = (_Section(7, "Movies"), _Section(8, "Anime", "show"))
        with client.app.state.sessions() as session:
            session.add(Collection(slug="club", name="Anime club", library_keys=["5"]))
            run = Run(trigger="manual")
            session.add(run)
            session.flush()
            entry = {"library_key": "5", "library_title": "Anime", "rating_key": 90}
            session.add(RunSharedRow(run_id=run.id, collection_slug="club", breakdown=[entry]))
            session.commit()

        assert _replace(client).json()["rows_switched_off"] == ["Weekend 4K"]
        assert ("club", True, "['8']") in _stored(client)[3]

    def test_a_server_picked_from_the_list_is_marked_when_it_is_the_linked_one(
        self, client: TestClient, plex: NewServer
    ):
        with respx.mock(assert_all_called=False, assert_all_mocked=False) as router:
            owned = [{"clientIdentifier": m, "provides": "server", "owned": True} for m in ("m1", "m2")]
            router.get("https://plex.tv/api/v2/resources").mock(return_value=httpx.Response(200, json=owned))
            listed = client.get("/api/setup/servers").json()

        assert [(s["machine_id"], s["linked"]) for s in listed] == [("m1", True), ("m2", False)]
