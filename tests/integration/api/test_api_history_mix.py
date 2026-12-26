"""The history mix (#152): its three settings, the row and person fields, and the on-demand mix endpoint."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.context import EngineContext
from shortlist.engine.models import EngineConfig, MediaType, RowSpec, UserProfile, UserType, WatchedItem
from shortlist.engine.rows.pools import RowPolicy
from shortlist.server.db.models import Collection, User
from shortlist.server.services.watching.history_mix import row_history_mix
from shortlist.server.settings_store import SettingsStore

NOW = datetime.now(UTC)


class TestSettings:
    @pytest.mark.parametrize("key", ["recommendations.favourite_count", "recommendations.older_count"])
    def test_a_count_is_zero_to_ten(self, client: TestClient, key):
        for ok in (0, 5, 10):
            assert client.put("/api/settings", json={"values": {key: ok}}).status_code == 200
        for bad in (-1, 11, "x"):
            assert client.put("/api/settings", json={"values": {key: bad}}).status_code == 422

    def test_the_look_back_is_any_time_or_one_three_or_five_years(self, client: TestClient):
        key = "recommendations.older_lookback_years"
        for ok in (0, 1, 3, 5):
            assert client.put("/api/settings", json={"values": {key: ok}}).status_code == 200
        for bad in (2, 4, 10, -1, True, "3"):
            assert client.put("/api/settings", json={"values": {key: bad}}).status_code == 422

    def test_everything_defaults_to_zero(self, client: TestClient):
        values = client.get("/api/settings").json()
        assert [values[f"recommendations.{k}"] for k in ("favourite_count", "older_count", "older_lookback_years")] == [
            0,
            0,
            0,
        ]


class TestRowFields:
    def test_a_row_round_trips_both_counts_and_none_inherits(self, client: TestClient):
        created = client.post("/api/collections", json={"name": "Mix", "size": 10, "favourite_count": 3})
        assert created.status_code == 201, created.text
        row = created.json()
        assert (row["favourite_count"], row["older_count"]) == (3, None)
        patched = client.patch(f"/api/collections/{row['id']}", json={"name": "Mix", "older_count": 0})
        assert patched.status_code == 200, patched.text
        assert (patched.json()["favourite_count"], patched.json()["older_count"]) == (3, 0)
        cleared = client.patch(
            f"/api/collections/{row['id']}", json={"name": "Mix", "favourite_count": None, "older_count": None}
        )
        assert (cleared.json()["favourite_count"], cleared.json()["older_count"]) == (None, None)

    @pytest.mark.parametrize("field", ["favourite_count", "older_count"])
    def test_a_row_count_is_bounded(self, client: TestClient, field):
        assert client.post("/api/collections", json={"name": "Mix", field: 11}).status_code == 422
        assert client.post("/api/collections", json={"name": "Mix", field: -1}).status_code == 422


class TestPersonOverride:
    def _ids(self, client: TestClient) -> tuple[int, int]:
        uid = next(u["id"] for u in client.get("/api/users").json() if u["slug"] == "sarah")
        return uid, client.get(f"/api/users/{uid}/rows").json()[0]["collection_id"]

    def test_the_rows_list_shows_effective_counts_and_the_override(self, client: TestClient):
        client.put("/api/settings", json={"values": {"recommendations.favourite_count": 4}})
        uid, cid = self._ids(client)
        row = client.get(f"/api/users/{uid}/rows").json()[0]
        assert (row["favourite_count"], row["older_count"]) == (4, 0)
        assert (row["override"]["favourite_count"], row["override"]["older_count"]) == (None, None)

        saved = client.put(f"/api/users/{uid}/rows/{cid}", json={"older_count": 6, "favourite_count": 0})
        assert saved.status_code == 200, saved.text
        assert (saved.json()["favourite_count"], saved.json()["older_count"]) == (0, 6)
        row = client.get(f"/api/users/{uid}/rows").json()[0]
        assert (row["override"]["favourite_count"], row["override"]["older_count"]) == (0, 6)

        client.put(f"/api/users/{uid}/rows/{cid}", json={"favourite_count": None, "older_count": None})
        row = client.get(f"/api/users/{uid}/rows").json()[0]
        assert (row["override"]["favourite_count"], row["override"]["older_count"]) == (None, None)

    def test_an_override_count_is_bounded(self, client: TestClient):
        uid, cid = self._ids(client)
        assert client.put(f"/api/users/{uid}/rows/{cid}", json={"older_count": 11}).status_code == 422


def _watch(title, days_ago, tmdb_id, *, plays=1, media=MediaType.MOVIE) -> WatchedItem:
    return WatchedItem(
        title=title, media_type=media, watched_at=NOW - timedelta(days=days_ago), tmdb_id=tmdb_id, watch_count=plays
    )


class TestHistoryMixEndpoint:
    @pytest.fixture
    def history(self, client: TestClient, monkeypatch):
        items = [_watch(f"Recent {n}", n, 100 + n) for n in range(12)]
        items += [_watch("Favourite", 200, 300, plays=4), _watch("Blocked", 210, 301, plays=4)]
        items += [_watch(f"Old {n}", 400 + n, 400 + n) for n in range(20)]

        def profile_for(session, user_id):
            return UserProfile(
                username="sarah", plex_account_id=1, user_type=UserType.SHARED, history=items, blocked_seeds={301}
            )

        monkeypatch.setattr(client.app.state.run_service, "profile_with_history", profile_for)

    def _ids(self, client: TestClient) -> tuple[int, int]:
        uid = next(u["id"] for u in client.get("/api/users").json() if u["slug"] == "sarah")
        return uid, client.get(f"/api/users/{uid}/rows").json()[0]["collection_id"]

    def _web(self, client: TestClient) -> None:
        client.put("/api/settings", json={"values": {"candidates.sources": ["tmdb_similar", "llm_web"]}})

    def test_it_lists_the_three_groups_with_the_rows_counts(self, client: TestClient, history):
        self._web(client)
        client.put("/api/settings", json={"values": {"recommendations.favourite_count": 2}})
        client.put("/api/settings", json={"values": {"recommendations.older_count": 3}})
        uid, cid = self._ids(client)
        response = client.get(f"/api/users/{uid}/history-mix", params={"collection_id": cid})
        assert response.status_code == 200, response.text
        body = response.json()
        assert (body["favourite_count"], body["older_count"]) == (2, 3)
        assert [t["title"] for t in body["recent"]][:2] == ["Recent 0", "Recent 1"]
        assert [t["title"] for t in body["favourites"]] == ["Favourite"]
        assert len(body["older"]) == 3 and all(t["title"].startswith("Old ") for t in body["older"])
        assert set(body["older"][0]) == {"title", "year", "media_type", "tmdb_id"}
        everything = [t["title"] for group in ("recent", "favourites", "older") for t in body[group]]
        assert "Blocked" not in everything and len(everything) == len(set(everything))

    def test_a_persons_override_beats_the_server(self, client: TestClient, history):
        self._web(client)
        client.put("/api/settings", json={"values": {"recommendations.older_count": 3}})
        uid, cid = self._ids(client)
        client.put(f"/api/users/{uid}/rows/{cid}", json={"older_count": 0})
        body = client.get(f"/api/users/{uid}/history-mix", params={"collection_id": cid}).json()
        assert body["older_count"] == 0 and body["older"] == []

    def test_an_unknown_person_or_row_is_404(self, client: TestClient, history):
        uid, cid = self._ids(client)
        assert client.get("/api/users/9999/history-mix", params={"collection_id": cid}).status_code == 404
        assert client.get(f"/api/users/{uid}/history-mix", params={"collection_id": 9999}).status_code == 404

    def test_a_plex_error_is_502_with_the_secret_redacted(self, client: TestClient, monkeypatch):
        def boom(session, user_id):
            raise RuntimeError("GET http://pms:32400/x?X-Plex-Token=SECRET123 failed")

        monkeypatch.setattr(client.app.state.run_service, "profile_with_history", boom)
        uid, cid = self._ids(client)
        response = client.get(f"/api/users/{uid}/history-mix", params={"collection_id": cid})
        assert response.status_code == 502
        assert "SECRET123" not in response.text

    def test_the_mix_needs_the_owner(self, client: TestClient):
        client.cookies.clear()
        assert client.get("/api/users/1/history-mix", params={"collection_id": 1}).status_code == 401

    def test_it_matches_what_a_run_searches(self, client: TestClient, history, monkeypatch):
        """The endpoint and the run's `RowPolicy`, given the same row, person, settings and date.

        `history` supplies the blocked title; a low rating, a rotating seed window and a look-back limit are
        added so each input the two callers pass is one that changes the answer. The ratings in `history`
        alone look tool-written (two of five are fractions); only with the rated shows played earlier are
        they trusted, so a caller that leaves those out keeps the low-rated title.
        """
        service = client.app.state.run_service
        read = service.profile_with_history
        items = read(None, 0).history
        items[1] = replace(items[1], user_rating=2.0)  # "Recent 1", at the dislike threshold
        for index, rating in ((2, 7.3), (3, 6.7), (4, 6.0), (5, 6.0)):
            items[index] = replace(items[index], user_rating=rating)
        earlier = [
            replace(_watch(f"Earlier {n}", 100, 900 + n, media=MediaType.SHOW), user_rating=6.0) for n in range(6)
        ]

        def with_earlier(session, user_id):
            profile = read(session, user_id)
            profile.played_earlier = earlier
            return profile

        monkeypatch.setattr(service, "profile_with_history", with_earlier)
        items += [_watch(f"Mid {n}", 100 + n, 500 + n) for n in range(20)]
        self._web(client)
        values = {
            "recommendations.favourite_count": 2,
            "recommendations.older_count": 4,
            "recommendations.recent_count": 5,
            "recommendations.older_lookback_years": 1,
        }
        assert client.put("/api/settings", json={"values": values}).status_code == 200
        uid, cid = self._ids(client)
        row = next(r for r in client.get("/api/collections").json() if r["id"] == cid)
        patched = client.patch(f"/api/collections/{cid}", json={"name": row["name"], "seed_window": 3})
        assert patched.status_code == 200, patched.text
        settings = client.get("/api/settings").json()

        with client.app.state.sessions() as session:
            body = row_history_mix(
                session,
                client.app.state.secrets,
                profile_for=service.profile_with_history,
                user_id=uid,
                collection_id=cid,
                config_for=service.engine_config,
                libraries_for=service.libraries,
                now=NOW,
            )
            slug = session.get(Collection, cid).slug
            user_slug = session.get(User, uid).slug

        config = EngineConfig(
            candidate_sources=settings["candidates.sources"],
            max_seeds=settings["recommendations.max_seeds"],
            recent_count=5,
            favourite_count=2,
            older_count=4,
            older_lookback_years=1,
            dislike_threshold=settings["recommendations.dislike_threshold"],
        )
        ctx = EngineContext(
            config=config,
            plex=MagicMock(),
            plextv=MagicMock(),
            tmdb=MagicMock(),
            history_source=MagicMock(),
            curator=MagicMock(),
            snapshots=MagicMock(),
            run_at=NOW,
            run_day=NOW.toordinal(),
        )
        person = service.profile_with_history(None, uid)
        person.slug = user_slug
        spec = RowSpec(slug=slug, name_template=row["name"], size=row["size"], media=row["media"], seed_window=3)
        policy = RowPolicy(
            ctx=ctx,
            user=person,
            cfg=config,
            specs=[spec],
            library_index={},
            report=MagicMock(),
            resolve=lambda item: item.tmdb_id,
        )
        searched = policy.seeds_for(spec)[: policy.effective_recent_count(spec)]
        mix = policy.taste_for(spec)

        assert [t["tmdb_id"] for t in body["recent"]] == [s.tmdb_id for s in searched]
        assert [t["tmdb_id"] for t in body["favourites"]] == [s.tmdb_id for s in mix.favourite_seeds[:2]]
        assert [t["tmdb_id"] for t in body["older"]] == [s.tmdb_id for s in mix.older_seeds[:4]]
        older = [t["title"] for t in body["older"]]
        assert len(older) == 4 and not [title for title in older if title.startswith("Old ")], older
        assert 101 not in [t["tmdb_id"] for t in body["recent"]], "a title rated low still seeds"

    @pytest.mark.parametrize("library", [("1", "Movies"), ("2", "4K Movies")])
    def test_each_library_of_one_type_shows_the_mix_a_run_searches_there(
        self, client: TestClient, history, monkeypatch, library
    ):
        """#162: a row filling two movie libraries seeds each from that library's own watches."""
        service = client.app.state.run_service
        items = service.profile_with_history(None, 0).history
        items[:] = [replace(item, section_key="1" if n % 2 else "2") for n, item in enumerate(items)]
        sections = [
            SimpleNamespace(key=key, type="movie", title=title) for key, title in (("1", "Movies"), ("2", "4K Movies"))
        ]
        monkeypatch.setattr(service, "libraries", lambda: sections)
        self._web(client)
        client.put("/api/settings", json={"values": {"recommendations.older_count": 3}})
        uid, cid = self._ids(client)

        response = client.get(f"/api/users/{uid}/history-mix", params={"collection_id": cid, "section_key": library[0]})

        assert response.status_code == 200, response.text
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            config = service.engine_config(session, store, dry_run=True, collection_ids=[cid])
            slug = session.get(Collection, cid).slug
        spec = next(s for s in config.rows if s.slug == slug)
        ctx = EngineContext(
            config=config,
            plex=MagicMock(),
            plextv=MagicMock(),
            tmdb=MagicMock(),
            history_source=MagicMock(),
            curator=MagicMock(),
            snapshots=MagicMock(),
            run_at=datetime.now(UTC),
            run_day=datetime.now(UTC).toordinal(),
        )
        person = service.profile_with_history(None, uid)
        person.slug = "sarah"
        policy = RowPolicy(
            ctx=ctx,
            user=person,
            cfg=config,
            specs=[spec],
            library_index={},
            report=MagicMock(),
            resolve=lambda item: item.tmdb_id,
        )
        searched = next(
            part for part, targets in policy.library_groups(spec, sections) if [t.key for t in targets] == [library[0]]
        )
        recent = policy.seeds_for(searched)[: policy.effective_recent_count(searched)]
        body = response.json()
        assert [t["tmdb_id"] for t in body["recent"]] == [s.tmdb_id for s in recent]
        assert [t["tmdb_id"] for t in body["older"]] == [s.tmdb_id for s in policy.taste_for(searched).older_seeds[:3]]
        here = {item.tmdb_id for item in items if item.section_key == library[0]}
        assert {t["tmdb_id"] for t in body["recent"]} <= here

    def _no_widening(self, client: TestClient, **row) -> dict:
        client.put("/api/settings", json={"values": {"recommendations.favourite_count": 2}})
        client.put("/api/settings", json={"values": {"recommendations.older_count": 3}})
        uid, _ = self._ids(client)
        created = client.post("/api/collections", json={"name": "Other", **row})
        assert created.status_code == 201, created.text
        response = client.get(f"/api/users/{uid}/history-mix", params={"collection_id": created.json()["id"]})
        assert response.status_code == 200, response.text
        return response.json()

    def _assert_flat(self, body: dict) -> None:
        assert (body["favourite_count"], body["older_count"]) == (0, 0)
        assert body["favourites"] == [] and body["older"] == []

    def test_a_row_without_web_search_does_not_widen(self, client: TestClient, history):
        self._assert_flat(self._no_widening(client, candidate_sources=["tmdb_similar"]))

    def test_a_single_seed_row_does_not_widen(self, client: TestClient, history):
        self._assert_flat(self._no_widening(client, candidate_sources=["llm_web"], max_seeds=1))

    def test_a_shared_row_does_not_widen(self, client: TestClient, history):
        self._assert_flat(self._no_widening(client, candidate_sources=["llm_web"], build="shared"))

    def test_an_internal_lookup_error_is_our_500_not_404(self, client: TestClient, monkeypatch):
        def boom(session, user_id):
            raise KeyError("secret-internal-key")

        monkeypatch.setattr(client.app.state.run_service, "profile_with_history", boom)
        uid, cid = self._ids(client)
        response = client.get(f"/api/users/{uid}/history-mix", params={"collection_id": cid})
        assert response.status_code == 500
