"""API contract tests: the AI key stays with its server, safe mode covers the inbox, and every Plex write
the rows API makes goes through the one-writer lock."""

# ruff: noqa: F811 -- a test requests the imported `client` fixture by name, which reads as a redefinition
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.engine import requests as requests_mod
from shortlist.engine.models import ArrTarget, RequestConfig
from shortlist.server.api import settings as settings_api
from shortlist.server.db.models import Collection, CollectionUserOverride, Job, RequestCandidate, Theme, User
from shortlist.server.services import collection_reconcile as rec
from shortlist.server.services import jobs
from shortlist.server.services.connection_choices import CuratorModelChoices
from shortlist.server.services.context_builder import ContextBuilder
from shortlist.server.settings_store import SettingsStore
from tests.integration.conftest import client  # noqa: F401  (the shared app + owner-session fixture)
from tests.integration.test_api_collections_ai_row import (  # noqa: F401
    ai_row,
    author,
    explore,
    history,
    make_theme,
    plain_row,
)
from tests.integration.test_requests_api import FakeArr, FakeTmdb

pytestmark = pytest.mark.integration

_LOCAL = "http://192.168.1.50:1234"
_ELSEWHERE = "http://192.168.1.99:1234"


def _stored(client: TestClient, key: str):
    with client.app.state.sessions() as session:
        return SettingsStore(session, client.app.state.secrets).get(key)


def _save(client: TestClient, **values):
    r = client.put("/api/settings", json={"values": {k.replace("__", "."): v for k, v in values.items()}})
    assert r.status_code == 200, r.text


class TestTheSavedAiKeyStaysWithItsServer:
    @pytest.fixture
    def listed(self, monkeypatch) -> list[dict]:
        calls: list[dict] = []

        def read(provider, kwargs):
            calls.append(kwargs)
            return CuratorModelChoices(provider=provider, models=[], availability="unavailable")

        monkeypatch.setattr(settings_api, "read_curator_models", read)
        return calls

    @pytest.mark.parametrize("typed", ["", "•••••"])
    def test_listing_models_for_another_provider_sends_no_saved_key(self, client: TestClient, listed, typed):
        _save(client, curator__provider="anthropic", curator__api_key="sk-cloud")

        client.post(
            "/api/settings/curator/models",
            json={"provider": "openai_compatible", "api_key": typed, "ollama_url": _LOCAL},
        )

        assert "api_key" not in listed[0]

    def test_listing_models_at_another_address_sends_no_saved_key(self, client: TestClient, listed):
        _save(client, curator__provider="openai_compatible", curator__openai_base_url=_LOCAL, curator__api_key="sk-gw")

        client.post("/api/settings/curator/models", json={"ollama_url": _ELSEWHERE})
        client.post("/api/settings/curator/models", json={"ollama_url": f"{_LOCAL}/"})

        assert "api_key" not in listed[0]
        assert listed[1]["api_key"] == "sk-gw"

    @pytest.mark.parametrize(
        "change",
        [
            {"curator__provider": "openai_compatible", "curator__openai_base_url": _LOCAL},
            {"curator__provider": "openai"},
            {"curator__provider": "openai", "curator__api_key": "•••••"},
        ],
    )
    def test_saving_another_provider_without_a_key_clears_the_old_one(self, client: TestClient, change):
        _save(client, curator__provider="anthropic", curator__api_key="sk-cloud")

        _save(client, **change)

        assert _stored(client, "curator.api_key") == ""

    def test_saving_another_address_without_a_key_clears_the_old_one(self, client: TestClient):
        _save(client, curator__provider="openai_compatible", curator__openai_base_url=_LOCAL, curator__api_key="sk-gw")

        _save(client, curator__openai_base_url=_ELSEWHERE)

        assert _stored(client, "curator.api_key") == ""

    def test_a_key_sent_with_the_new_provider_is_kept(self, client: TestClient):
        _save(client, curator__provider="anthropic", curator__api_key="sk-cloud")

        _save(client, curator__provider="openai", curator__api_key="sk-new")

        assert _stored(client, "curator.api_key") == "sk-new"

    def test_an_unrelated_save_keeps_the_key(self, client: TestClient):
        _save(client, curator__provider="openai_compatible", curator__openai_base_url=_LOCAL, curator__api_key="sk-gw")

        _save(client, curator__provider="openai_compatible", curator__openai_base_url=f"{_LOCAL}/", curator__model="m")

        assert _stored(client, "curator.api_key") == "sk-gw"


def _wanted(client: TestClient) -> int:
    with client.app.state.sessions() as session:
        row = RequestCandidate(tmdb_id=10, media_type="movie", title="Wanted Film", rating=8.0, vote_count=900)
        session.add(row)
        session.commit()
        return row.id


def _requests_to(client: TestClient, monkeypatch, url: str) -> FakeArr:
    fake = FakeArr()
    monkeypatch.setattr(requests_mod, "RadarrClient", lambda *a, **k: fake)
    target = ArrTarget(url=url, api_key="k", quality_profile_id=1, root_folder="/movies")
    cfg = RequestConfig(enabled=True, radarr=target)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: (cfg, FakeTmdb()))
    return fake


class TestSendingFromTheInbox:
    def test_safe_mode_asks_the_download_app_for_nothing(self, client: TestClient, monkeypatch):
        monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")
        fake = _requests_to(client, monkeypatch, "http://192.168.1.60:7878")
        row_id = _wanted(client)

        body = client.post("/api/requests/send", json={"ids": [row_id]}).json()

        assert fake.movie_calls == [(10, True)]
        assert body["dry_run"] is True
        assert body["sent"] == 0, "the page adds `sent` up as titles asked for"
        with client.app.state.sessions() as session:
            assert session.get(RequestCandidate, row_id).status == "pending"

    def test_an_address_nothing_can_be_recorded_against_is_skipped_not_a_500(self, client: TestClient, monkeypatch):
        monkeypatch.setenv("SHORTLIST_DRY_RUN", "0")
        store_values = {
            "requests.enabled": True,
            "requests.radarr.url": "http://192.168.1.60:7878/?token=secret",
            "requests.radarr.apikey": "k",
            "requests.radarr.quality_profile_id": 1,
            "requests.radarr.root_folder": "/movies",
        }
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            for key, value in store_values.items():
                store.set(key, value)
            session.commit()

        def build() -> tuple:
            with client.app.state.sessions() as session:
                return ContextBuilder.build_requests(SettingsStore(session, client.app.state.secrets)), FakeTmdb()

        monkeypatch.setattr(client.app.state.run_service, "build_requests_context", build)
        row_id = _wanted(client)

        r = client.post("/api/requests/send", json={"ids": [row_id]})

        assert r.status_code == 200, r.text
        assert r.json()["sent"] == 0 and "secret" not in r.text


def _queued_steps(client: TestClient, kind: str) -> list[dict]:
    with client.app.state.sessions() as session:
        return [
            step["payload"]
            for job in session.query(Job).filter(Job.kind == "assistant.converge").all()
            for step in job.payload["steps"]
            if step["kind"] == kind
        ]


class _RunInProgress:
    def __init__(self, client: TestClient, monkeypatch):
        monkeypatch.setattr(client.app.state.run_service, "is_running", lambda: True)


@pytest.fixture
def rename_calls(monkeypatch) -> list[dict]:
    calls: list[dict] = []

    def fake(state, **kwargs):
        calls.append({**kwargs, "locked": any(lock.locked() for lock in jobs._WRITER_LOCKS.values())})
        yield {"done": True, "total": 0, "dry_run": kwargs.get("dry_run", False)}

    monkeypatch.setattr(rec, "reconcile_row_rename_iter", fake)
    return calls


class TestTheRenameStreamIsTheOneWriter:
    def test_it_holds_the_writer_lock_while_renaming_and_lets_go(self, client: TestClient, rename_calls):
        row = plain_row(client, "Gems")

        r = client.post(
            f"/api/collections/{row['id']}/rename", json={"name_template": "Jewels", "old_template": "Gems"}
        )

        assert r.status_code == 200 and '"done": true' in r.text
        assert [c["locked"] for c in rename_calls] == [True]
        assert not any(lock.locked() for lock in jobs._WRITER_LOCKS.values())

    def test_a_preview_takes_no_lock(self, client: TestClient, rename_calls):
        row = plain_row(client, "Gems")

        client.post(f"/api/collections/{row['id']}/rename", json={"name_template": "Jewels", "dry_run": True})

        assert rename_calls[0]["locked"] is False

    def test_during_a_run_it_writes_nothing_and_queues_the_rename(self, client: TestClient, monkeypatch, rename_calls):
        row = plain_row(client, "Gems")
        _RunInProgress(client, monkeypatch)

        r = client.post(
            f"/api/collections/{row['id']}/rename", json={"name_template": "Jewels", "old_template": "Gems"}
        )

        assert r.status_code == 200, r.text
        assert "queued" in r.text
        assert rename_calls == []
        assert _queued_steps(client, "row.rename") == [
            {
                "slug": row["slug"],
                "build": "per_person",
                "new_template": "Jewels",
                "old_template": "Gems",
                "scope": "collection.rename",
            }
        ]
        with client.app.state.sessions() as session:
            assert session.get(Collection, row["id"]).name_template == "Jewels"

    def test_a_shared_rows_queued_rename_stays_a_shared_rename(self, client: TestClient, monkeypatch, rename_calls):
        row = plain_row(client, "Gems", build="shared")
        _RunInProgress(client, monkeypatch)

        client.post(f"/api/collections/{row['id']}/rename", json={"name_template": "Jewels", "old_template": "Gems"})

        assert [step["build"] for step in _queued_steps(client, "row.rename")] == ["shared"]

    def test_a_refused_name_lets_go_of_the_lock(self, client: TestClient, rename_calls):
        plain_row(client, "Jewels")
        row = plain_row(client, "Gems")

        r = client.post(f"/api/collections/{row['id']}/rename", json={"name_template": "Jewels"})

        assert r.status_code == 422
        assert not any(lock.locked() for lock in jobs._WRITER_LOCKS.values())

    def test_an_explore_row_cannot_take_a_title_one_person_already_has(self, client: TestClient, rename_calls):
        row = ai_row(client, make_theme(client), name="Explore", name_template="Explore: {theme}", theme_mode="explore")
        with client.app.state.sessions() as session:
            session.get(Collection, row["id"]).enabled = True
            session.commit()
            sarah = session.query(User).filter_by(slug="sarah").one().id
        history(client, row["id"], sarah, "current", "Cosy Nights", theme_id=make_theme(client, "Cosy Nights"))
        plain_row(client, "Cosy Nights")

        r = client.post(f"/api/collections/{row['id']}/rename", json={"name_template": "{theme}"})

        assert r.status_code == 422, r.text
        assert "Cosy Nights" in r.text
        assert rename_calls == []


class TestDeletingAPosterImageIsQueued:
    def test_the_revert_goes_through_the_job_queue(self, client: TestClient, monkeypatch):
        row = plain_row(client, "Gems", poster={"mode": "text", "title": "Gems"})
        _RunInProgress(client, monkeypatch)
        reset: list[str] = []

        async def spy(state, *, slug, build, scope):
            reset.append(slug)
            return [], None

        monkeypatch.setattr(rec, "run_poster_reset", spy)

        assert client.delete(f"/api/collections/{row['id']}/poster/image").status_code == 204

        assert reset == [], "a run is writing Plex: the revert must wait for it"
        assert _queued_steps(client, "poster.reset") == [
            {"slug": row["slug"], "build": "per_person", "scope": "collection.poster"}
        ]


class TestAMutedPersonIsNotWrittenATheme:
    def test_regenerate_is_refused_before_any_ai_call(self, client: TestClient, explore, author):
        row, ann = explore["row"], explore["ann"]
        with client.app.state.sessions() as session:
            session.add(CollectionUserOverride(collection_id=row["id"], user_id=ann, muted=True))
            session.commit()

        r = client.post(f"/api/collections/{row['id']}/up-next/regenerate", json={"user_id": ann})

        assert r.status_code == 422, r.text
        assert "muted" in r.json()["detail"]
        assert author.calls == []


class TestTheRotationViewHistory:
    def test_it_shows_the_newest_six_past_themes_per_person(self, client: TestClient, explore):
        row, ann, bob = explore["row"], explore["ann"], explore["bob"]
        cosy = make_theme(client, "Cosy")
        for age in range(9, 0, -1):
            history(client, row["id"], ann, "past", f"Ann {age}", days_ago=age)
        history(client, row["id"], ann, "current", "Now", theme_id=cosy)
        history(client, row["id"], bob, "past", "Bob 1", days_ago=1)
        with client.app.state.sessions() as session:
            session.get(Theme, cosy).emoji = "x"
            session.commit()

        targets = {
            t["user_id"]: t for t in client.get(f"/api/collections/{row['id']}/theme-rotation").json()["targets"]
        }

        assert [h["name"] for h in targets[ann]["history"]] == [f"Ann {age}" for age in range(1, 7)]
        assert [h["name"] for h in targets[bob]["history"]] == ["Bob 1"]
        assert (targets[ann]["current"]["name"], targets[ann]["current"]["emoji"]) == ("Cosy", "x")
        assert targets[ann]["next"] is None and targets[bob]["current"] is None
