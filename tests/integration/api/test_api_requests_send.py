"""Sending approved titles to Sonarr, Radarr or Overseerr, and reading back their status there."""

from __future__ import annotations

import json

import httpx
import respx
from fastapi.testclient import TestClient

from shortlist.engine.models import ArrTarget, MediaType, RequestConfig, SeerrTarget, TitleKey
from shortlist.engine.requests import missing as requests_mod
from shortlist.server.db.models import Collection, RequestCandidate
from tests.integration.requests_support import _RADARR, FakeArr, FakeTmdb, _fake_requests_ctx, _inbox
from tests.integration.requests_support import client as client


class TestSendingATitle:
    def test_send_without_requests_configured_returns_409(self, client: TestClient, monkeypatch):
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(None))
        assert client.post("/api/requests/send", json={"ids": [10]}).status_code == 409

    def test_send_marks_the_title_sent_and_applies_stored_tags(self, client: TestClient, monkeypatch):
        fake = FakeArr()
        monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
        body = client.post("/api/requests/send", json={"ids": [1]}).json()
        assert body["sent"] == 1 and fake.movie_calls == [(10, False)]
        assert fake.tag_calls == [{"kids", "sarah"}]  # the queued tags are applied on send
        # The per-title outcomes are how the owner sees WHY something didn't go, so the nested key
        # set is asserted too — a handler that stopped returning `detail` would hide every skip reason.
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
        from shortlist.server.services.requests import send as request_send

        monkeypatch.setattr(request_send, "RadarrClient", lambda *a, **k: radarr)
        monkeypatch.setattr(request_send, "SonarrClient", lambda *a, **k: sonarr)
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

    def test_overseerr_statuses_join_rows_on_the_titles_key(self, client: TestClient, monkeypatch):
        """The row and the client's map meet on `TitleKey`; spelled the other way round, every badge is blank."""
        from shortlist.engine.clients.seerr import SeerrClient

        monkeypatch.setattr(
            SeerrClient,
            "media_state",
            lambda self: {
                TitleKey(20, MediaType.SHOW): "downloading",
                TitleKey(10, MediaType.SHOW): "downloaded",  # row 1 is the FILM with this id
            },
        )
        cfg = RequestConfig(enabled=True, overseerr=SeerrTarget(url="http://seerr", api_key="k"))
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))

        statuses = self._statuses(client)

        assert (statuses["2"], statuses["1"]) == ("downloading", None)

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
        """Sonarr being down must not blank out every movie's status, and it must be reported: the blank it
        leaves behind reads the same as "Sonarr tracks none of these"."""

        class Broken:
            def status_by_ids(self):
                raise RuntimeError("sonarr down")

        cfg = RequestConfig(enabled=True, radarr=_RADARR, sonarr=_SONARR)
        self._patch(monkeypatch, client, cfg, radarr=FakeRadarrStatus({10: "downloaded"}), sonarr=Broken())

        body = client.get("/api/requests/status").json()
        assert (body["radarr"], body["sonarr"]) == ("ok", "unreachable")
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
        from shortlist.server.services.requests import send as request_send

        asked: list = []

        class TmdbRecordingExternalIds(FakeTmdb):
            def external_ids(self, tmdb_id: int, media_type) -> dict:
                asked.append((tmdb_id, media_type))
                return {"tvdb_id": 7777}

        cfg = RequestConfig(enabled=True, sonarr=_SONARR)
        monkeypatch.setattr(request_send, "SonarrClient", lambda *a, **k: FakeSonarrStatus({7777: "downloaded"}, {}))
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
    """Several rows are usually the SAME Radarr with different folders, so approving across rows must not
    give each its own rate limiter and multiply the write rate to one server (plex-safety rule 6)."""

    def test_two_rows_on_one_server_share_a_write_clock(self, client: TestClient, monkeypatch):
        made: list = []

        def factory(target, **kw):
            made.append(kw.get("write_clock"))
            return FakeArr()

        monkeypatch.setattr(requests_mod, "RadarrClient", factory)
        with client.app.state.sessions() as session:
            session.add(Collection(slug="kids", name="Kids", build="per_person", req_radarr_root_folder="/kids"))
            session.add(Collection(slug="main", name="Main", build="per_person", req_radarr_root_folder="/main"))
            session.add(RequestCandidate(id=4, tmdb_id=40, media_type="movie", title="Other Film", rating=7.0))
            session.query(RequestCandidate).filter_by(id=1).one().row_slug = "kids"
            session.flush()
            session.query(RequestCandidate).filter_by(id=4).one().row_slug = "main"
            session.commit()

        cfg = RequestConfig(enabled=True, radarr=_RADARR)
        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
        response = client.post("/api/requests/send", json={"ids": [1, 4]})

        assert response.status_code == 200 and response.json()["sent"] == 2
        assert len(made) == 2 and None not in made, "one client per row, each handed the shared clock"
        assert made[0] is made[1], "one server, one write clock"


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
