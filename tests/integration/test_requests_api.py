"""Requests inbox API: listing, rejecting, and sending approved titles to Sonarr/Radarr."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from shortlist.engine import requests as requests_mod
from shortlist.engine.models import ArrTarget, MediaType, RequestConfig, SeerrTarget
from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
from shortlist.server.db.models import Collection, RequestCandidate, Server
from tests.shared_app import app_for

pytestmark = pytest.mark.integration

OWNER_ID = 555000001


@pytest.fixture
def client(tmp_path: Path):
    app = app_for(tmp_path)
    with TestClient(app) as test_client:
        with app.state.sessions() as session:
            session.add(
                Server(
                    machine_id="m1",
                    url="http://pms:32400",
                    token_enc="x",
                    owner_account_id=OWNER_ID,
                    plex_pass=True,
                    capabilities={},
                )
            )
            # Explicit PK ids distinct from tmdb_ids — the API acts on the row id, and keeping them
            # different guards against any id/tmdb_id mix-up.
            session.add(
                RequestCandidate(
                    id=1,
                    tmdb_id=10,
                    media_type="movie",
                    title="Wanted Film",
                    year=2024,
                    rating=8.4,
                    vote_count=1000,
                    demand=2,
                    tags=["kids", "sarah"],  # per-user + per-row tags recorded when it was queued
                    wanters=["Sarah", "Mike"],  # the two people whose picks wanted it
                    poster_path="/wanted-film.jpg",  # the inbox shows the artwork
                    overview="Two people want this one.",  # ...and the synopsis, to judge it by
                )
            )
            session.add(
                RequestCandidate(
                    id=2,
                    tmdb_id=20,
                    media_type="show",
                    title="Wanted Show",
                    year=2024,
                    rating=8.9,
                    vote_count=2000,
                    demand=5,
                )
            )
            session.add(
                RequestCandidate(
                    id=3, tmdb_id=30, media_type="movie", title="Sent Film", rating=8.0, vote_count=500, status="sent"
                )
            )
            session.commit()
        cookie = session_serializer(app.state.session_secret).dumps({"account_id": OWNER_ID, "username": "owner"})
        test_client.cookies.set(SESSION_COOKIE, cookie)
        test_client.headers[CSRF_HEADER] = "1"
        yield test_client


class FakeArr:
    def __init__(self):
        self.movie_calls: list[tuple[int, bool]] = []
        self.series_calls: list[tuple[int, bool]] = []
        self.monitor_calls: list[str] = []  # the Sonarr monitor mode each approval was sent under
        self.tag_calls: list[set[str]] = []

    def add_movie(
        self, tmdb_id: int, *, dry_run: bool, extra_tags: set[str] | None = None
    ) -> tuple[str, str, str | None]:
        self.movie_calls.append((tmdb_id, dry_run))
        self.tag_calls.append(set(extra_tags or set()))
        return ("would_request" if dry_run else "requested", "queued in Radarr", f"movie-{tmdb_id}")

    def add_series(
        self,
        tvdb_id: int,
        *,
        dry_run: bool,
        extra_tags: set[str] | None = None,
        monitor: str = "all",
        season_count: int = 1,
        tmdb_seasons: dict[int, bool] | None = None,
    ) -> tuple[str, str, str | None]:
        self.series_calls.append((tvdb_id, dry_run))
        self.monitor_calls.append(monitor)
        self.tag_calls.append(set(extra_tags or set()))
        return ("would_request" if dry_run else "requested", "queued in Sonarr", f"series-{tvdb_id}")


class FakeTmdb:
    def tvdb_id(self, tmdb_id: int, media_type) -> int | None:
        return 7777

    def imdb_id(self, tmdb_id: int, media_type) -> str | None:
        return None

    def poster_path(self, tmdb_id: int, media_type) -> str:
        # Must exist: the engine's poster backfill runs inside a bare `except Exception`, so a stub
        # missing this method turns into a swallowed AttributeError rather than a failing test.
        return f"/poster-{tmdb_id}.jpg"

    def overview(self, tmdb_id: int, media_type) -> str:
        return f"synopsis for {tmdb_id}"  # must exist for the same reason poster_path must


def _inbox(client: TestClient) -> list[dict]:
    """Every visible title: the Waiting tab, then Sent, then Rejected, each in the list's own order."""
    rows: list[dict] = []
    for status in ("pending", "sent", "rejected"):
        page = client.get("/api/requests", params={"status": status, "limit": 200}).json()
        rows.extend(page["items"])
    return rows


def _fake_requests_ctx(cfg: RequestConfig | None):
    """Stand in for RunService.build_requests_context() -> (RequestConfig | None, TmdbClient)."""
    return (cfg, FakeTmdb())


_RADARR = ArrTarget(url="http://radarr", api_key="k", quality_profile_id=1, root_folder="/movies")


class TestRequestsApi:
    def test_requires_owner_session(self, client: TestClient):
        client.cookies.delete(SESSION_COOKIE)
        assert client.get("/api/requests").status_code == 401

    def test_an_over_long_id_list_is_refused_rather_than_500ing(self, client: TestClient):
        """`ids` feeds `.in_()` in five handlers, one bind parameter each. Past SQLite's compiled
        ceiling that is an OperationalError reaching the client as a 500 with a SQL string in it, so
        the list is bounded at the schema and comes back as the 422 every other bad input gets."""
        assert client.post("/api/requests/reject", json={"ids": list(range(1001))}).status_code == 422
        assert client.post("/api/requests/reject", json={"ids": list(range(1000))}).status_code == 200

    def test_list_is_pending_first_then_most_wanted(self, client: TestClient):
        rows = _inbox(client)
        # Pending before sent; within pending, higher demand first.
        assert [r["tmdb_id"] for r in rows] == [20, 10, 30]
        assert rows[-1]["status"] == "sent"

    def test_poster_path_is_served_as_a_path_never_a_url(self, client: TestClient):
        """The inbox builds the image URL, so the API must hand over TMDB's raw path.

        Storing a full URL would bake today's image host and size bucket into every row; a title with
        no artwork gets "" (never null), which is what lets the UI draw a placeholder tile.
        """
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["poster_path"] == "/wanted-film.jpg"
        assert rows[20]["poster_path"] == ""  # seeded without one — absent, not null

    def test_overview_is_served_and_is_empty_never_null_when_absent(self, client: TestClient):
        """The inbox omits the synopsis paragraph on "", and a null would break the typed client."""
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["overview"] == "Two people want this one."
        assert rows[20]["overview"] == ""  # a pre-0071 row, or a title TMDB has no synopsis for

    def test_reject_marks_rejected_and_drops_from_pending(self, client: TestClient):
        body = client.post("/api/requests/reject", json={"ids": [1]}).json()
        assert body["rejected"] == 1
        # Each inbox action now declares a Pydantic response model, and a model missing its one key
        # would return `{}` with a 200 — the button would look like it worked and report nothing.
        assert set(body) == {"rejected"}
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["status"] == "rejected"

    def test_reject_leaves_a_sent_title_sent_and_does_not_count_it(self, client: TestClient):
        """A stale selection can still hold an id that was sent meanwhile; rejecting must not rewrite it."""
        body = client.post("/api/requests/reject", json={"ids": [1, 3]}).json()
        assert body["rejected"] == 1
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[30]["status"] == "sent" and rows[10]["status"] == "rejected"

    def test_every_inbox_action_returns_its_own_count_and_nothing_else(self, client: TestClient):
        """One assertion per action, because each names its count differently and the UI reads the
        name — `deleted` arriving where `cleared` was expected is a silent no-op in the inbox."""
        assert set(client.post("/api/requests/restore", json={"ids": [1]}).json()) == {"restored"}
        assert set(client.post("/api/requests/clear", json={"ids": [3]}).json()) == {"cleared"}
        assert set(client.post("/api/requests/delete", json={"ids": [1]}).json()) == {"deleted"}

    def test_delete_removes_the_row_entirely_leaving_no_tombstone(self, client: TestClient):
        # Delete (unlike reject) removes the row outright, so a later run can re-surface the title.
        assert client.post("/api/requests/delete", json={"ids": [1]}).json()["deleted"] == 1
        assert 10 not in {r["tmdb_id"] for r in _inbox(client)}
        with client.app.state.sessions() as session:
            assert session.get(RequestCandidate, 1) is None

    def test_delete_lifts_a_rejection_so_it_can_come_back(self, client: TestClient):
        # Reject first (a permanent tombstone), then delete it — the block is gone.
        client.post("/api/requests/reject", json={"ids": [1]})
        assert client.post("/api/requests/delete", json={"ids": [1]}).json()["deleted"] == 1
        with client.app.state.sessions() as session:
            assert session.get(RequestCandidate, 1) is None

    def test_delete_never_removes_a_sent_row(self, client: TestClient):
        # `sent` is a load-bearing tombstone: dropping it would let a still-downloading title be seen
        # as missing and re-requested nightly. A delete of a sent id is a no-op, not a removal.
        assert client.post("/api/requests/delete", json={"ids": [3]}).json()["deleted"] == 0
        with client.app.state.sessions() as session:
            assert session.get(RequestCandidate, 3) is not None  # id 3 is the seeded "Sent Film"

    def test_clear_hides_a_sent_row_but_keeps_the_tombstone(self, client: TestClient):
        # "Clear from log" hides a sent title from the inbox, but the row stays (status still sent,
        # hidden=True) so a still-downloading title can't be seen as missing and re-requested.
        assert client.post("/api/requests/clear", json={"ids": [3]}).json()["cleared"] == 1
        # Gone from the inbox list...
        assert 30 not in {r["tmdb_id"] for r in _inbox(client)}
        # ...but still on file as a sent tombstone.
        with client.app.state.sessions() as session:
            row = session.get(RequestCandidate, 3)
            assert row is not None and row.status == "sent" and row.hidden is True
        # Idempotent: clearing an already-hidden row is a no-op (nothing left to hide).
        assert client.post("/api/requests/clear", json={"ids": [3]}).json()["cleared"] == 0

    def test_clear_ignores_a_pending_row(self, client: TestClient):
        # Clear is for the send log only; a pending id (id 2) has Delete/Reject, so clear is a no-op.
        assert client.post("/api/requests/clear", json={"ids": [2]}).json()["cleared"] == 0
        assert 20 in {r["tmdb_id"] for r in _inbox(client)}

    def test_restore_moves_a_rejected_title_back_to_pending(self, client: TestClient):
        # "Allow again": a rejected title returns to Waiting immediately, ready to send — not deleted.
        client.post("/api/requests/reject", json={"ids": [1]})
        assert client.post("/api/requests/restore", json={"ids": [1]}).json()["restored"] == 1
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["status"] == "pending"  # back in the waiting queue, metadata intact

    def test_restore_only_touches_rejected_rows(self, client: TestClient):
        # A pending row (id 2) and a sent row (id 3) must be left exactly as they are.
        body = client.post("/api/requests/restore", json={"ids": [2, 3]}).json()
        assert body["restored"] == 0
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[20]["status"] == "pending" and rows[30]["status"] == "sent"

    def test_send_without_requests_configured_returns_409(self, client: TestClient, monkeypatch):
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(None))
        assert client.post("/api/requests/send", json={"ids": [10]}).status_code == 409

    def test_list_surfaces_stored_tags(self, client: TestClient):
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["tags"] == ["kids", "sarah"]  # what the run recorded, round-tripped to the UI
        assert rows[20]["tags"] == []  # a title queued with no tags carries none

    def test_list_surfaces_who_wanted_each_title(self, client: TestClient):
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["wanters"] == ["Sarah", "Mike"]  # the "who" behind the demand count
        assert rows[20]["wanters"] == []  # a pre-wanters row (or none recorded) carries none

    def test_send_marks_the_title_sent_and_applies_stored_tags(self, client: TestClient, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
        body = client.post("/api/requests/send", json={"ids": [1]}).json()
        assert body["sent"] == 1 and fake.movie_calls == [(10, False)]
        assert fake.tag_calls == [{"kids", "sarah"}]  # the queued tags are applied on send
        # The per-title outcomes are how the owner sees WHY something didn't go, so the nested key
        # set is asserted too — a response model that dropped `detail` would hide every skip reason.
        assert set(body) == {"sent", "dry_run", "outcomes"}
        assert [set(o) for o in body["outcomes"]] == [{"id", "title", "status", "detail"}]
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["status"] == "sent" and rows[10]["detail"] == "queued in Radarr"
        assert rows[10]["arr_slug"] == "movie-10"  # captured at send time -> the inbox deep-links to it

    def test_send_dry_run_previews_without_changing_status(self, client: TestClient, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
        body = client.post("/api/requests/send", json={"ids": [1], "dry_run": True}).json()
        assert body["dry_run"] is True and fake.movie_calls == [(10, True)]
        assert set(body) == {"sent", "dry_run", "outcomes"}
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["status"] == "pending"  # a preview leaves the inbox untouched


class FakeRadarrStatus:
    def __init__(self, statuses: dict[int, str]):
        self._statuses = statuses

    def status_by_tmdb(self) -> dict[int, str]:
        return dict(self._statuses)


class FakeSonarrStatus:
    def __init__(self, by_tvdb: dict[int, str], by_tmdb: dict[int, str]):
        self._by_tvdb, self._by_tmdb = by_tvdb, by_tmdb

    def status_by_ids(self) -> tuple[dict[int, str], dict[int, str]]:
        return dict(self._by_tvdb), dict(self._by_tmdb)


_SONARR = ArrTarget(url="http://sonarr", api_key="k", quality_profile_id=1, root_folder="/tv")


class TestArrStatusEndpoint:
    """`GET /requests/status` — what Sonarr/Radarr has for each row, for the inbox's badges."""

    @staticmethod
    def _patch(monkeypatch, client: TestClient, cfg: RequestConfig, *, radarr=None, sonarr=None):
        from shortlist.engine.clients import arr as arr_mod

        monkeypatch.setattr(arr_mod, "RadarrClient", lambda *a, **k: radarr)
        monkeypatch.setattr(arr_mod, "SonarrClient", lambda *a, **k: sonarr)
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))

    @staticmethod
    def _statuses(client: TestClient) -> dict:
        return client.get("/api/requests/status").json()["statuses"]

    def test_shows_are_keyed_on_show_not_tv(self, client: TestClient, monkeypatch):
        """Regression: the endpoint used to branch on media_type == "tv", but MediaType.SHOW stores
        "show" — so Sonarr status silently never resolved for a single series."""
        cfg = RequestConfig(enabled=True, sonarr=_SONARR)
        self._patch(monkeypatch, client, cfg, sonarr=FakeSonarrStatus({}, {20: "downloading"}))

        # Row id 2 is the pending SHOW (tmdb_id 20) from the fixture.
        assert self._statuses(client)["2"] == "downloading"

    def test_covers_waiting_rows_not_only_sent_ones(self, client: TestClient, monkeypatch):
        """A waiting title someone added to the Arr by hand is exactly the "why is this still here?"
        case — it must carry a status, which the sent-only version could never show."""
        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        self._patch(monkeypatch, client, cfg, radarr=FakeRadarrStatus({10: "downloaded", 30: "downloading"}))

        body = self._statuses(client)
        assert body["1"] == "downloaded"  # pending
        assert body["3"] == "downloading"  # sent

    def test_untracked_title_is_null_not_missing(self, client: TestClient, monkeypatch):
        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        self._patch(monkeypatch, client, cfg, radarr=FakeRadarrStatus({}))

        assert self._statuses(client)["1"] is None

    def test_rejected_rows_are_skipped(self, client: TestClient, monkeypatch):
        client.post("/api/requests/reject", json={"ids": [1]})
        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        self._patch(monkeypatch, client, cfg, radarr=FakeRadarrStatus({10: "downloaded"}))

        assert "1" not in self._statuses(client)

    def test_one_arr_failing_does_not_lose_the_other(self, client: TestClient, monkeypatch):
        """Sonarr being down must not blank out every movie's status too."""

        class Broken:
            def status_by_ids(self):
                raise RuntimeError("sonarr down")

        cfg = RequestConfig(enabled=True, radarr=_RADARR, sonarr=_SONARR)
        self._patch(monkeypatch, client, cfg, radarr=FakeRadarrStatus({10: "downloaded"}), sonarr=Broken())

        body = client.get("/api/requests/status").json()
        assert body["statuses"]["1"] == "downloaded"
        assert body["statuses"]["2"] is None

    def test_radarr_and_sonarr_are_read_at_the_same_time(self, client: TestClient, monkeypatch):
        """Each Arr read is a whole-library dump that takes seconds, so the page must wait for the
        slower one, not the sum. Each fake read blocks on a two-party barrier: serial reads time out."""
        import threading

        meet = threading.Barrier(2, timeout=5)

        class Radarr:
            def status_by_tmdb(self):
                meet.wait()
                return {10: "downloaded"}

        class Sonarr:
            def status_by_ids(self):
                meet.wait()
                return {}, {20: "downloading"}

        cfg = RequestConfig(enabled=True, radarr=_RADARR, sonarr=_SONARR)
        self._patch(monkeypatch, client, cfg, radarr=Radarr(), sonarr=Sonarr())

        body = client.get("/api/requests/status").json()
        assert (body["radarr"], body["sonarr"]) == ("ok", "ok")
        assert body["statuses"]["1"] == "downloaded"
        assert body["statuses"]["2"] == "downloading"

    def test_a_failing_arr_still_reports_unreachable_beside_the_other_when_read_together(
        self, client: TestClient, monkeypatch
    ):
        class Broken:
            def status_by_tmdb(self):
                raise RuntimeError("radarr down")

        cfg = RequestConfig(enabled=True, radarr=_RADARR, sonarr=_SONARR)
        self._patch(monkeypatch, client, cfg, radarr=Broken(), sonarr=FakeSonarrStatus({}, {20: "downloading"}))

        body = client.get("/api/requests/status").json()
        assert (body["radarr"], body["sonarr"]) == ("unreachable", "ok")
        assert body["statuses"]["1"] is None
        assert body["statuses"]["2"] == "downloading"

    def test_an_unreachable_arr_is_reported_not_silently_blank(self, client: TestClient, monkeypatch):
        """The blank a down Sonarr leaves behind is indistinguishable from "Sonarr tracks none of
        these" — so the inbox showed no badges for ever with nothing anywhere saying why."""

        class Broken:
            def status_by_ids(self):
                raise RuntimeError("sonarr down")

        cfg = RequestConfig(enabled=True, radarr=_RADARR, sonarr=_SONARR)
        self._patch(monkeypatch, client, cfg, radarr=FakeRadarrStatus({10: "downloaded"}), sonarr=Broken())

        body = client.get("/api/requests/status").json()
        assert body["sonarr"] == "unreachable"
        assert body["radarr"] == "ok"

    def test_an_arr_that_is_not_configured_reads_off_not_unreachable(self, client: TestClient, monkeypatch):
        """ "Off" and "down" want different words on screen: one is a choice, the other is a fault."""
        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        self._patch(monkeypatch, client, cfg, radarr=FakeRadarrStatus({}))

        body = client.get("/api/requests/status").json()
        assert body["radarr"] == "ok"
        assert body["sonarr"] == "off"

    def test_sonarr_v3_falls_back_to_a_tvdb_lookup_keyed_on_show(self, client: TestClient, monkeypatch):
        """Sonarr v3 carries no tmdbId on a series, so the only way to resolve a show is TMDB→TVDB.

        That fallback asked TMDB for `MediaType.TV` — which does not exist, `MediaType` is MOVIE/SHOW
        — and the AttributeError was swallowed by a bare `except Exception` into a debug line. So on
        every v3 server the fallback silently no-op'd for ever and every show showed a blank status.
        """
        from shortlist.engine.clients import arr as arr_mod

        asked: list = []

        class TmdbRecordingExternalIds(FakeTmdb):
            def external_ids(self, tmdb_id: int, media_type) -> dict:
                asked.append((tmdb_id, media_type))
                return {"tvdb_id": 7777}

        cfg = RequestConfig(enabled=True, sonarr=_SONARR)
        monkeypatch.setattr(arr_mod, "SonarrClient", lambda *a, **k: FakeSonarrStatus({7777: "downloaded"}, {}))
        monkeypatch.setattr(
            client.app.state.run_service, "build_requests_context", lambda: (cfg, TmdbRecordingExternalIds())
        )

        # Row id 2 is the pending SHOW (tmdb_id 20) from the fixture.
        assert self._statuses(client)["2"] == "downloaded"
        assert asked == [(20, MediaType.SHOW)]

    def test_requests_not_configured_returns_empty(self, client: TestClient, monkeypatch):
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(None))
        assert client.get("/api/requests/status").json() == {
            "statuses": {},
            "radarr": "off",
            "sonarr": "off",
            "overseerr": "off",
        }


class TestApprovalUsesTheClaimingRowsTarget:
    """An approval is just a delayed send, so it must land where a same-night send would have.

    The trap this closes: `why[].row` is the RENDERED row name, carrying the person's display name
    and their own seed title, so it identifies nothing stable. Without the stored `row_slug`, a title
    queued under a kids row and approved next month went to the global root folder instead.
    """

    @staticmethod
    def _kids_row(client: TestClient, **overrides):
        with client.app.state.sessions() as session:
            session.add(
                Collection(
                    slug="kids",
                    name="Kids",
                    build="per_person",
                    req_radarr_root_folder="/kids",
                    req_radarr_quality_profile_id=9,
                    **overrides,
                )
            )
            row = session.query(RequestCandidate).filter_by(id=1).one()
            row.row_slug = "kids"
            session.commit()

    def _send(self, client: TestClient, monkeypatch) -> dict:
        made: dict[tuple, FakeArr] = {}

        def factory(target, **kw):
            made.setdefault((target.root_folder, target.quality_profile_id), FakeArr())
            return made[(target.root_folder, target.quality_profile_id)]

        monkeypatch.setattr(requests_mod, "RadarrClient", factory)
        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
        client.post("/api/requests/send", json={"ids": [1]})
        return made

    def test_it_files_into_the_rows_folder_and_profile(self, client: TestClient, monkeypatch):
        self._kids_row(client)
        made = self._send(client, monkeypatch)
        assert [t for t, _ in made[("/kids", 9)].movie_calls] == [10]
        assert ("/movies", 1) not in made

    def test_a_candidate_with_no_row_falls_back_to_the_global_target(self, client: TestClient, monkeypatch):
        """Everything queued before per-row settings existed has a NULL slug, and must still send."""
        made = self._send(client, monkeypatch)
        assert [t for t, _ in made[("/movies", 1)].movie_calls] == [10]

    def test_a_slug_whose_row_was_deleted_falls_back_rather_than_failing(self, client: TestClient, monkeypatch):
        """A row can be deleted while its titles sit in the inbox. Approving them must still work."""
        with client.app.state.sessions() as session:
            session.query(RequestCandidate).filter_by(id=1).one().row_slug = "deleted-row"
            session.commit()
        made = self._send(client, monkeypatch)
        assert [t for t, _ in made[("/movies", 1)].movie_calls] == [10]

    def test_a_row_that_overrides_nothing_uses_the_global_target(self, client: TestClient, monkeypatch):
        with client.app.state.sessions() as session:
            session.add(Collection(slug="plain", name="Plain", build="per_person"))
            session.query(RequestCandidate).filter_by(id=1).one().row_slug = "plain"
            session.commit()
        made = self._send(client, monkeypatch)
        assert [t for t, _ in made[("/movies", 1)].movie_calls] == [10]


class TestApprovingAShowUsesItsRowsMonitorMode:
    """An approval is a delayed send, so how much of a show it takes must be the row's answer months
    later — not the global, and not the dataclass default. This is the seam the whole per-row control
    hangs from: with it unasserted, dropping the column from `row_request_overrides` leaves every
    other test green while every approved show quietly arrives whole (issue #100 reopened)."""

    def _approve_the_show(self, client: TestClient, monkeypatch, **row_overrides) -> FakeArr:
        sonarr = FakeArr()
        monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **kw: sonarr)
        with client.app.state.sessions() as session:
            session.add(Collection(slug="kids", name="Kids", build="per_person", **row_overrides))
            session.query(RequestCandidate).filter_by(id=2).one().row_slug = "kids"  # id=2 is the show
            session.commit()

        cfg = RequestConfig(enabled=True, sonarr=_SONARR, sonarr_monitor="all")
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
        resp = client.post("/api/requests/send", json={"ids": [2]})
        assert resp.status_code == 200, resp.text
        return sonarr

    def test_the_rows_mode_is_what_reaches_sonarr(self, client: TestClient, monkeypatch):
        sonarr = self._approve_the_show(client, monkeypatch, req_sonarr_monitor="pilot")
        assert sonarr.series_calls == [(7777, False)]
        assert sonarr.monitor_calls == ["pilot"], "the row asked for the pilot; the global said every season"

    def test_a_row_that_overrides_nothing_falls_back_to_the_global_mode(self, client: TestClient, monkeypatch):
        sonarr = self._approve_the_show(client, monkeypatch)
        assert sonarr.monitor_calls == ["all"]


class TestApprovingAcrossRowsSharesOneClient:
    """Audit round 27, 2026-08-18: the approve path grouped by row and sent each group separately, so
    approving titles from three rows built three Radarr clients — and several rows are usually the
    SAME Radarr with different folders, so each got its own rate limiter and multiplied the write
    rate to one server (plex-safety rule 6)."""

    def test_two_rows_on_one_server_share_a_write_clock(self, client: TestClient, monkeypatch):
        made: list = []

        def factory(target, **kw):
            made.append(kw.get("write_clock"))
            return FakeArr()

        monkeypatch.setattr(requests_mod, "RadarrClient", factory)
        with client.app.state.sessions() as session:
            session.add(Collection(slug="kids", name="Kids", build="per_person", req_radarr_root_folder="/kids"))
            session.add(Collection(slug="main", name="Main", build="per_person", req_radarr_root_folder="/main"))
            rows = session.query(RequestCandidate).all()
            rows[0].row_slug = "kids"
            if len(rows) > 1:
                rows[1].row_slug = "main"
            session.commit()
            ids = [r.id for r in rows]

        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
        client.post("/api/requests/send", json={"ids": ids})

        clocks = [c for c in made if c is not None]
        assert clocks, "clients must be built with a shared clock, not their own"
        assert all(c is clocks[0] for c in clocks), "one server, one write clock"


class TestTheInboxNamesTheRowThatClaimedIt:
    """`row_slug` decides which Sonarr/Radarr target an approval uses, and the inbox could not show
    it: the column was persisted correctly but never serialised, so the UI had no way to tell the
    owner where an approval would land. Found while interpreting a live two-row run (2026-08-18)."""

    def test_the_claiming_row_is_exposed(self, client: TestClient):
        with client.app.state.sessions() as session:
            session.query(RequestCandidate).filter_by(id=1).one().row_slug = "kids"
            session.commit()

        row = next(r for r in _inbox(client) if r["id"] == 1)

        assert row["row_slug"] == "kids"

    def test_a_pre_per_row_candidate_reports_null_rather_than_guessing(self, client: TestClient):
        """Null is the honest answer for anything queued before per-row settings — it falls back to
        the global config, and inventing a row here would name one that never claimed it."""
        row = next(r for r in _inbox(client) if r["id"] == 2)

        assert row["row_slug"] is None


class TestTheOverseerrRoute:
    """The three server doors the Overseerr route adds, at the HTTP boundary.

    Faked with respx at the WIRE, not with a stand-in client: the approval path is the one place
    `_send_claims` runs with no run behind it and builds its own client through `_cached_client`, and
    a stand-in there has already drifted from the real interface once.
    """

    _TARGET = SeerrTarget(url="http://overseerr.test", api_key="ok")
    _BASE = "http://overseerr.test/api/v1"

    def _cfg(self, **kw) -> RequestConfig:
        return RequestConfig(enabled=True, overseerr=self._TARGET, **kw)

    def _empty_media(self):
        return respx.get(f"{self._BASE}/media").mock(
            return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": []})
        )

    def test_approving_a_title_files_it_with_overseerr(self, client: TestClient, monkeypatch):
        monkeypatch.setattr(
            client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(self._cfg())
        )
        with respx.mock:
            self._empty_media()
            post = respx.post(f"{self._BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            body = client.post("/api/requests/send", json={"ids": [1]}).json()

        assert body["sent"] == 1
        # The body the SUT is responsible for — not merely that a call happened.
        assert json.loads(post.calls[0].request.content) == {"mediaType": "movie", "mediaId": 10}
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["status"] == "sent"
        # No slug on this route: Overseerr addresses both media types by TMDB id, so none is captured.
        assert rows[10]["arr_slug"] is None

    def test_approving_a_show_asks_for_every_season(self, client: TestClient, monkeypatch):
        monkeypatch.setattr(
            client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(self._cfg())
        )
        with respx.mock:
            self._empty_media()
            post = respx.post(f"{self._BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            client.post("/api/requests/send", json={"ids": [2]})

        # tmdbId, never the TVDB id the Sonarr path would have crossed to — and `seasons`, without
        # which Overseerr accepts the request and then never hands it to Sonarr.
        assert json.loads(post.calls[0].request.content) == {"mediaType": "tv", "mediaId": 20, "seasons": "all"}

    def test_a_dry_run_approval_writes_nothing(self, client: TestClient, monkeypatch):
        monkeypatch.setattr(
            client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(self._cfg())
        )
        with respx.mock:
            self._empty_media()
            post = respx.post(f"{self._BASE}/request")
            body = client.post("/api/requests/send", json={"ids": [1], "dry_run": True}).json()
        assert not post.called and body["dry_run"] is True
        rows = {r["tmdb_id"]: r for r in _inbox(client)}
        assert rows[10]["status"] == "pending"  # a preview never moves the row

    def test_the_status_endpoint_answers_both_media_types_from_one_walk(self, client: TestClient, monkeypatch):
        """The branch that keys Overseerr's `(media_type, tmdb_id)` against the DB's own strings."""
        monkeypatch.setattr(
            client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(self._cfg())
        )
        media = {
            "pageInfo": {"pages": 1},
            "results": [
                {"mediaType": "movie", "tmdbId": 10, "status": 5},
                {"mediaType": "tv", "tmdbId": 20, "status": 2},
            ],
        }
        with respx.mock:
            respx.get(f"{self._BASE}/media").mock(return_value=httpx.Response(200, json=media))
            body = client.get("/api/requests/status").json()

        assert body["statuses"]["1"] == "downloaded"  # the movie row (AVAILABLE)
        # PENDING is its own word, so the inbox can say "waiting for approval" rather than dressing
        # it up as "Searching". (PROCESSING is "queued" and only `downloadStatus` earns
        # "downloading" — on a real server 76 rows were PROCESSING and exactly one was moving.)
        assert body["statuses"]["2"] == "awaiting_approval"
        assert body["overseerr"] == "ok"
        assert body["radarr"] == "off" and body["sonarr"] == "off"

    def test_an_unreachable_overseerr_is_reported_not_swallowed(self, client: TestClient, monkeypatch):
        """Otherwise an all-null map is byte-identical to "Overseerr tracks none of these"."""
        monkeypatch.setattr(
            client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(self._cfg())
        )
        with respx.mock:
            respx.get(f"{self._BASE}/media").mock(side_effect=httpx.ConnectError("down"))
            body = client.get("/api/requests/status").json()
        assert body["overseerr"] == "unreachable"
        # Every row the inbox shows, pending AND already-sent — a null each, which is precisely why
        # the reach field has to exist: without it this is identical to a healthy empty answer.
        assert set(body["statuses"].values()) == {None}
        assert set(body["statuses"]) == {"1", "2", "3"}
