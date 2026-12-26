"""GET /api/library/status."""

from __future__ import annotations

from fastapi.testclient import TestClient

from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MediaType


def test_status_counts_the_titles_held(client: TestClient, monkeypatch):
    service = client.app.state.run_service
    monkeypatch.setattr(service.embedder, "why_not", lambda: None)
    service.library_table.replace_section(
        "1", "sig", [TitleRow(section_key="1", rating_key=1, tmdb_id=1, media=MediaType.MOVIE, title="Harbour")]
    )

    response = client.get("/api/library/status")

    assert response.json() == {"enabled": True, "titles": 1, "ready": 0, "problem": None}


def test_status_says_why_titles_cannot_be_read(client: TestClient, monkeypatch):
    monkeypatch.setattr(client.app.state.run_service.embedder, "why_not", lambda: "The model files are missing.")

    assert client.get("/api/library/status").json()["problem"] == "The model files are missing."


def test_status_is_for_the_owner_only(client: TestClient):
    client.cookies.clear()

    assert client.get("/api/library/status").status_code == 401
