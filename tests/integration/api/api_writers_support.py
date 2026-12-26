"""Waits for and picks out the Plex requests an API call caused, for the tests of who wrote what."""

from __future__ import annotations

from fastapi.testclient import TestClient

from shortlist.engine.models import ArrTarget, RequestConfig
from shortlist.engine.requests import missing as requests_mod
from shortlist.server.db.models import RequestCandidate
from tests.integration.requests_support import FakeArr, FakeTmdb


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
