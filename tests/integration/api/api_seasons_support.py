"""What the season API tests share: a season body, and the calls that save a season or a row."""

from __future__ import annotations

from fastapi.testclient import TestClient


def season_body(**overrides) -> dict:
    fields = {
        "name": "Thanksgiving",
        "emoji": "🦃",
        "rule": {"kind": "nth", "month": 11, "nth": 4, "weekday": 3},
        "lead_days": 14,
        "tags": [{"id": 4543, "name": "thanksgiving"}],
    }
    fields.update(overrides)
    return fields


def create(client: TestClient, **overrides) -> dict:
    r = client.post("/api/seasons", json=season_body(**overrides))
    assert r.status_code == 201, r.text
    return r.json()


def row(client: TestClient, name: str, seasons: list[str], *, enabled: bool = True) -> dict:
    r = client.post("/api/collections", json={"name": name, "seasons": seasons, "enabled": enabled})
    assert r.status_code == 201, r.text
    return r.json()


def rename(client: TestClient, slug: str, name: str, emoji: str = "🎄"):
    return client.put(f"/api/seasons/{slug}/name", json={"name": name, "emoji": emoji})


def season(client: TestClient, slug: str) -> dict:
    return next(listed for listed in client.get("/api/seasons").json() if listed["slug"] == slug)
