"""`GET /api/requests/row-sources`: the "Your requests" row's setup check."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from shortlist.server.db.models import Collection, User
from shortlist.server.settings_store import SettingsStore

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures"


def _connect_overseerr(client: TestClient) -> None:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("requests.overseerr.url", "http://seerr")
        store.set("requests.overseerr.apikey", "k")
        session.commit()


def _connect_radarr(client: TestClient) -> None:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("requests.radarr.url", "http://radarr")
        store.set("requests.radarr.apikey", "k")
        session.commit()


class TestRowSourcesSetupCheck:
    """`GET /requests/row-sources` is the owner's "is the requests row going to work?" screen: which
    source is connected, whether Overseerr tags what it sends, and who is linked to an account."""

    def test_row_sources_reports_each_source_and_who_is_linked(self, client: TestClient):
        _connect_overseerr(client)
        with client.app.state.sessions() as session:
            session.query(User).filter_by(username="mike").update({"enabled": True})
            session.commit()
            ids = {u.username: u.id for u in session.query(User).all()}
        reqs = json.loads((FIXTURES / "overseerr_requests_page.json").read_text())
        # Sarah is the recorded requester 10 (one completed show); the request carries her Plex id.
        # Mike has an Overseerr account but asked for nothing — he must still read as linked, so
        # "linked" is proven to mean "has an account", not "has a request".
        for r in reqs["results"]:
            if r["requestedBy"]["id"] == 10:
                r["requestedBy"]["plexId"] = 555000100
        users = {
            "pageInfo": {"results": 2, "pages": 1},
            "results": [
                {"id": 10, "plexId": 555000100, "displayName": "Sarah"},
                {"id": 99, "plexId": 555000200, "displayName": "Mike"},
            ],
        }
        with respx.mock:
            respx.get("http://seerr/api/v1/request").mock(return_value=httpx.Response(200, json=reqs))
            respx.get("http://seerr/api/v1/user").mock(return_value=httpx.Response(200, json=users))
            respx.get("http://seerr/api/v1/settings/radarr").mock(
                return_value=httpx.Response(200, json=[{"name": "r", "is4k": False, "tagRequests": True}])
            )
            respx.get("http://seerr/api/v1/settings/sonarr").mock(return_value=httpx.Response(200, json=[]))
            respx.get("http://seerr/api/v1/media").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"results": 0}, "results": []})
            )
            r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        out = r.json()
        assert (out["overseerr"], out["radarr"], out["sonarr"], out["complete"]) == ("connected", "off", "off", True)
        assert out["servers"] == [{"kind": "radarr", "name": "r", "is4k": False, "tag_requests": True}]
        assert out["seerr_requests"] == len(reqs["results"])
        assert out["seerr_linked"] == 1  # of the requesters, only Sarah maps to someone on the roster
        people = {p["display_name"]: p for p in out["people"]}
        assert people["sarah"] == {"user_id": ids["sarah"], "display_name": "sarah", "linked": True, "ready": 1}
        assert people["mike"] == {"user_id": ids["mike"], "display_name": "mike", "linked": True, "ready": 0}

    def test_row_sources_resolves_tags_against_the_same_roster_as_the_run(self, client: TestClient):
        """A disabled person is still on the Users page and still owns their tag: the check lists them,
        and a tag typed on them and on someone enabled reads ambiguous here exactly as the run reads it
        — an enabled-only preview would have shown the tag resolved to the one person switched on."""
        _connect_radarr(client)
        with client.app.state.sessions() as session:
            session.query(User).filter_by(username="sarah").update({"requested_by_tag": "fam"})
            session.query(User).filter_by(username="mike").update({"enabled": False, "requested_by_tag": "fam"})
            session.commit()
            ids = {u.username: u.id for u in session.query(User).all()}
        with respx.mock:
            respx.get("http://radarr/api/v3/tag").mock(
                return_value=httpx.Response(200, json=[{"id": 1, "label": "fam"}])
            )
            respx.get("http://radarr/api/v3/movie").mock(
                return_value=httpx.Response(
                    200, json=[{"tmdbId": 501, "title": "A", "tags": [1], "hasFile": True, "movieFile": {}}]
                )
            )
            r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        out = r.json()
        people = {p["display_name"]: p for p in out["people"]}
        assert people["mike"]["user_id"] == ids["mike"]
        assert [(t["label"], t["ambiguous"], t["user_id"]) for t in out["tags"]] == [("fam", True, None)]

    @pytest.mark.parametrize(
        "row_param,expected",
        [
            # No row_id: nothing is being edited, so every enabled row's saved pattern joins the typed one.
            pytest.param(None, ("req-mike", True, ""), id="no-row-id-adds-every-enabled-rows-pattern"),
            pytest.param("no-id-disabled", ("req-mike", False, "mike"), id="no-row-id-ignores-a-disabled-rows-pattern"),
            # With row_id: the OTHER enabled requests rows' patterns join, as in a run.
            pytest.param("first", ("req-mike", True, ""), id="row-id-adds-the-other-enabled-rows-patterns"),
            # A disabled row's pattern is not in a run, so it is not in the preview.
            pytest.param("disabled", ("req-mike", False, "mike"), id="a-disabled-rows-pattern-is-not-in-play"),
        ],
    )
    def test_row_sources_with_a_row_id_judges_the_tag_against_every_enabled_requests_row(
        self, client: TestClient, row_param, expected
    ):
        """Sarah is nicknamed mike and Mike's username is mike: `req-mike` is Mike's under `req-{username}`
        alone, and nobody's once another enabled row renders `req-{name}` too — what a run decides."""
        _connect_radarr(client)
        with client.app.state.sessions() as session:
            session.query(User).filter_by(username="sarah").update({"nickname": "mike"})
            session.query(User).filter_by(username="mike").update({"enabled": True})
            session.add_all(
                [
                    Collection(
                        slug="a", name="A", build="per_person", requests_row=True, requests_tag_pattern="req-{username}"
                    ),
                    Collection(
                        slug="b",
                        name="B",
                        build="per_person",
                        requests_row=True,
                        requests_tag_pattern="req-{name}",
                        enabled=row_param not in ("disabled", "no-id-disabled"),
                    ),
                ]
            )
            session.commit()
            first = session.query(Collection).filter_by(slug="a").one().id
        params: dict[str, object] = {"pattern": "req-{username}"}
        if row_param in ("first", "disabled"):
            params["row_id"] = first
        with respx.mock:
            respx.get("http://radarr/api/v3/tag").mock(
                return_value=httpx.Response(200, json=[{"id": 1, "label": "req-mike"}])
            )
            respx.get("http://radarr/api/v3/movie").mock(
                return_value=httpx.Response(
                    200, json=[{"tmdbId": 501, "title": "A", "tags": [1], "hasFile": True, "movieFile": {}}]
                )
            )
            r = client.get("/api/requests/row-sources", params=params)

        assert r.status_code == 200, r.text
        tags = r.json()["tags"]
        assert [(t["label"], t["ambiguous"], t["display_name"]) for t in tags] == [expected]

    def test_row_sources_radarr_alone_is_connected_even_when_its_tags_need_overseerr(self, client: TestClient):
        """The Arr-tags-without-Overseerr setup this screen exists for: the engine's advice names
        Overseerr, and that must not read as a Radarr outage."""
        _connect_radarr(client)
        with respx.mock:
            respx.get("http://radarr/api/v3/tag").mock(
                return_value=httpx.Response(200, json=[{"id": 1, "label": "10-sarah"}])
            )
            respx.get("http://radarr/api/v3/movie").mock(return_value=httpx.Response(200, json=[]))
            r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        out = r.json()
        assert (out["overseerr"], out["radarr"], out["sonarr"], out["complete"]) == ("off", "connected", "off", True)
        assert any("Overseerr isn't connected" in p for p in out["problems"])

    def test_row_sources_refuses_a_pattern_longer_than_the_column_it_previews(self, client: TestClient):
        """`requests_tag_pattern` is stored at 128; a preview of what could never be saved is refused."""
        assert client.get("/api/requests/row-sources", params={"pattern": "x" * 128}).status_code == 200
        assert client.get("/api/requests/row-sources", params={"pattern": "x" * 129}).status_code == 422

    def test_row_sources_says_off_when_nothing_is_configured(self, client: TestClient):
        out = client.get("/api/requests/row-sources").json()

        assert (out["overseerr"], out["radarr"], out["sonarr"], out["complete"]) == ("off", "off", "off", True)
        assert out["people"] and all(p["linked"] is False and p["ready"] == 0 for p in out["people"])

    def test_row_sources_redacts_credentials_in_a_failure_before_a_read_starts(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        _connect_overseerr(client)

        def boom(*_a: object, **_k: object) -> None:
            raise RuntimeError("refused http://seerr/api?apikey=SUPERSECRETKEY123")

        monkeypatch.setattr("shortlist.server.services.requests.send.collect_requests", boom)
        r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        assert "SUPERSECRETKEY123" not in r.text
        assert any(p.startswith("Request sources could not be read") for p in r.json()["problems"])

    def test_row_sources_says_unreachable_when_overseerr_is_down(self, client: TestClient):
        _connect_overseerr(client)
        with respx.mock:
            respx.get(url__startswith="http://seerr/").mock(side_effect=httpx.ConnectError("refused"))
            r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        out = r.json()
        assert (out["overseerr"], out["complete"]) == ("unreachable", False)
        assert any(p.startswith("Overseerr could not be read") for p in out["problems"])
