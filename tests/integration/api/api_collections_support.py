"""Shared by the collections API tests: the Plex work a call queued, and the AI rows, themes and people to build."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.models import MediaType, RowLimits
from shortlist.engine.themes.themes import ThemeSpec
from shortlist.server.db.models import ThemeHistory, User
from shortlist.server.services.themes import theme_rotation
from shortlist.server.services.themes.theme_author import ThemeDraft, ThemeStats
from shortlist.server.settings_store import SettingsStore


def _plex_jobs(client: TestClient) -> list[dict]:
    """Inspect actual persisted obligations, preserving ordered steps and physical job state.

    Schedule rebuilds are local work; they do not touch Plex. All other steps remain
    visible so a newly introduced external effect cannot disappear from these assertions.
    """
    jobs = sorted(client.get("/api/system/jobs").json(), key=lambda job: job["id"])
    return [
        {**job, "kind": step["kind"], "payload": step["payload"]}
        for job in jobs
        for step in (job["payload"]["steps"] if job["kind"] == "assistant.converge" else [job])
        if step["kind"] != "schedule.rebuild"
    ]


#: Every key `rows.serialize.poster_view` renders, nested under `poster`.
POSTER_KEYS = {"mode", "title", "subtitle", "style", "has_image", "image_version"}


def make_theme(client: TestClient, name: str = "Twist endings") -> int:
    body = {
        "name": name,
        "media": ["movie"],
        "genres": ["thriller"],
        "origin": "ai",
        "picks": [{"tmdb_id": 1, "media": "movie", "origin": "ai", "title": "Se7en"}],
    }
    r = client.post("/api/themes", json={"draft": body})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def ai_row(client: TestClient, theme_id: int | None, name: str = "Twist row", **extra) -> dict:
    r = client.post("/api/collections", json={"name": name, "theme_id": theme_id, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def plain_row(client: TestClient, name: str = "Plain row", **extra) -> dict:
    r = client.post("/api/collections", json={"name": name, **extra})
    assert r.status_code == 201, r.text
    return r.json()


def add_people(client: TestClient, *names: str) -> list[int]:
    with client.app.state.sessions() as session:
        users = [
            User(plex_account_id=1000 + i, username=n, slug=n, enabled=True, nickname=n.title())
            for i, n in enumerate(names)
        ]
        session.add_all(users)
        session.commit()
        return [u.id for u in users]


def history(client: TestClient, row_id: int, user_id: int, state: str, name: str, *, theme_id=None, days_ago=0):
    with client.app.state.sessions() as session:
        session.add(
            ThemeHistory(
                collection_id=row_id,
                user_id=user_id,
                theme_id=theme_id,
                theme_name=name,
                state=state,
                started_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=days_ago),
            )
        )
        session.commit()


@pytest.fixture
def explore(client: TestClient) -> dict:
    """An explore AI row with two people in its audience."""
    ann, bob = add_people(client, "ann", "bob")
    row = ai_row(client, make_theme(client), theme_mode="explore", theme_days=7)
    return {"row": row, "ann": ann, "bob": bob}


class _Author:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.error = error

    def __call__(self, **kwargs) -> ThemeDraft:
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        spec = ThemeSpec(
            slug="fresh-take",
            name="Fresh take",
            emoji=None,
            media=(MediaType.MOVIE,),
            tags=(),
            genres=("Thriller",),
            excluded_genres=(),
            collections=(),
            picks=(),
            rules=RowLimits(),
            min_votes=None,
        )
        return ThemeDraft(
            spec=spec,
            brief=kwargs["brief"],
            stats=ThemeStats(named=1, resolved=1, in_library=1, after_rules=1),
            tokens=88,
        )


@pytest.fixture
def author(client: TestClient, monkeypatch) -> _Author:
    recorder = _Author()
    service = client.app.state.run_service
    monkeypatch.setattr(service, "build_tmdb_only", lambda: SimpleNamespace(match_keywords=lambda q, limit=10: []))
    monkeypatch.setattr(service, "build_plex_reader", lambda: object())
    monkeypatch.setattr(
        service, "profile_with_history", lambda session, user_id: SimpleNamespace(username=f"profile-{user_id}")
    )
    monkeypatch.setattr(theme_rotation, "library_index", lambda plex, sessions, **kw: {})
    monkeypatch.setattr(theme_rotation, "author_theme", recorder)
    monkeypatch.setattr(
        "shortlist.server.services.runs.context_builder.make_curator",
        lambda provider, **kw: SimpleNamespace(name=provider),
    )
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("curator.provider", "anthropic")
        session.commit()
    return recorder
