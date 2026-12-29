"""Regressions for shortlist/server/api/collections.py: rename previews, safe-mode cleanup, title checks on the
default row, when a save reads Plex, which poster is served and how theme authoring reports errors."""

# ruff: noqa: F811 -- a test requests an imported fixture by name, which reads as a redefinition
from __future__ import annotations

import asyncio
import io
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import DEFAULT_SLUG, Collection
from shortlist.server.services import jobs
from shortlist.server.services.rows import poster_service
from shortlist.server.services.themes import theme_rotation
from tests.integration.api.api_collections_support import add_people, ai_row, author, explore  # noqa: F401


def _default(client: TestClient) -> dict:
    return next(c for c in client.get("/api/collections").json() if c["slug"] == DEFAULT_SLUG)


def _fake_plex(monkeypatch, client) -> list[dict]:
    calls: list[dict] = []
    plex = MagicMock()
    plex.sections.return_value = [SimpleNamespace(title="Movies", key="1", type="movie")]
    plex.find_owned_collections.return_value = []

    def build_context(**kwargs):
        try:
            asyncio.get_running_loop()
            on_loop = True
        except RuntimeError:
            on_loop = False
        calls.append({**kwargs, "on_loop": on_loop})
        from shortlist.engine.models import EngineConfig

        return SimpleNamespace(plex=plex, config=EngineConfig(dry_run=kwargs.get("dry_run", False)))

    monkeypatch.setattr(client.app.state.run_service, "build_context", build_context)
    return calls


@pytest.mark.parametrize("which", ["ordinary", "default"])
def test_a_dry_run_rename_saves_nothing(client: TestClient, monkeypatch, which):
    _fake_plex(monkeypatch, client)
    row = _default(client) if which == "default" else client.post("/api/collections", json={"name": "Gems"}).json()
    setting = client.get("/api/settings").json()["row.name_template"]
    with client.app.state.sessions() as session:
        column = session.get(Collection, row["id"]).name_template

    r = client.post(f"/api/collections/{row['id']}/rename", json={"name_template": "Hidden Treasure", "dry_run": True})

    assert r.status_code == 200 and '"done": true' in r.text
    assert client.get("/api/settings").json()["row.name_template"] == setting
    with client.app.state.sessions() as session:
        assert session.get(Collection, row["id"]).name_template == column


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("which", ["ordinary", "default"])
def test_a_poster_that_carries_the_rows_name_follows_a_rename(client: TestClient, monkeypatch, which, dry_run):
    _fake_plex(monkeypatch, client)
    monkeypatch.delenv("SHORTLIST_DRY_RUN", raising=False)
    if which == "default":
        row = _default(client)
        name = client.get("/api/settings").json()["row.name_template"]
    else:
        row = client.post("/api/collections", json={"name": "Gems"}).json()
        name = "Gems"
    poster = {"mode": "text", "title": name}
    assert client.patch(f"/api/collections/{row['id']}", json={"name": name, "poster": poster}).status_code == 200

    body = {"name_template": "Hidden Treasure", "dry_run": dry_run}
    r = client.post(f"/api/collections/{row['id']}/rename", json=body)

    assert r.status_code == 200 and '"done": true' in r.text
    with client.app.state.sessions() as session:
        assert session.get(Collection, row["id"]).poster["title"] == (name if dry_run else "Hidden Treasure")


def test_cleanup_in_safe_mode_says_it_only_previewed(client: TestClient, monkeypatch):
    _fake_plex(monkeypatch, client)
    row = client.post("/api/collections", json={"name": "Gems"}).json()
    monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")
    lock = MagicMock()
    monkeypatch.setattr(jobs, "plex_writer_lock", lock)

    r = client.post(f"/api/collections/{row['id']}/cleanup", json={"dry_run": False})

    assert r.status_code == 200
    assert r.json()["dry_run"] is True
    assert r.json()["message"].startswith("Would remove")
    lock.assert_not_called()


def test_an_existing_clash_on_the_default_row_does_not_block_a_size_edit(client: TestClient):
    default = _default(client)
    template = client.get("/api/settings").json()["row.name_template"]
    other = client.post("/api/collections", json={"name": "Sunday Films"}).json()
    with client.app.state.sessions() as session:
        session.get(Collection, other["id"]).name_template = template
        session.commit()

    r = client.patch(f"/api/collections/{default['id']}", json={"name": template, "fallback_name": "", "size": 12})

    assert r.status_code == 200, r.text


def test_an_editor_save_that_keeps_the_libraries_never_touches_plex(client: TestClient, monkeypatch):
    row = client.post("/api/collections", json={"name": "Gems", "media": "both"}).json()
    calls = _fake_plex(monkeypatch, client)

    r = client.patch(
        f"/api/collections/{row['id']}", json={"name": "Gems", "media": "both", "library_keys": [], "size": 15}
    )

    assert r.status_code == 200 and calls == []


def test_narrowing_a_row_reads_only_plex_and_off_the_event_loop(client: TestClient, monkeypatch):
    row = client.post("/api/collections", json={"name": "Gems", "media": "both"}).json()
    calls = _fake_plex(monkeypatch, client)
    monkeypatch.setattr(jobs, "drain_now", _no_drain)

    r = client.patch(f"/api/collections/{row['id']}", json={"name": "Gems", "media": "movie"})

    assert r.status_code == 200
    assert calls == [{"dry_run": True, "plex_only": True, "on_loop": False}]


async def _no_drain(*args, **kwargs) -> None:
    return None


def test_the_poster_image_follows_the_rows_mode(client: TestClient):
    from PIL import Image

    row = client.post("/api/collections", json={"name": "Gems"}).json()
    buffer = io.BytesIO()
    Image.new("RGB", (20, 30), "red").save(buffer, "PNG")
    base = f"/api/collections/{row['id']}"
    assert client.post(f"{base}/poster/upload", files={"file": ("a.png", buffer.getvalue())}).status_code == 200
    assert client.get(f"{base}/poster/image").headers["content-type"] == "image/jpeg"

    client.patch(base, json={"name": "Gems", "poster": {"mode": "text", "title": "Gems"}})
    assert client.get(f"{base}/poster/image").headers["content-type"] == "image/png"

    client.patch(base, json={"name": "Gems", "poster": {"mode": ""}})
    assert client.get(f"{base}/poster/image").status_code == 404

    client.patch(base, json={"name": "Gems", "poster": {"mode": "upload"}})
    assert client.get(f"{base}/poster/image").headers["content-type"] == "image/jpeg"


def test_a_bug_while_authoring_a_theme_is_not_reported_as_a_missing_person(
    client: TestClient, explore, author, monkeypatch
):
    def broken(*args, **kwargs):
        raise KeyError("picks")

    monkeypatch.setattr(theme_rotation, "author_theme", broken)

    r = client.post(f"/api/collections/{explore['row']['id']}/up-next/regenerate", json={"user_id": explore["ann"]})

    assert r.status_code == 500, r.text
    assert "no longer on the server" not in r.text


@pytest.mark.parametrize(("status", "named"), [(404, True), (500, False)])
def test_a_preview_names_the_image_model_the_provider_does_not_have(client: TestClient, monkeypatch, status, named):
    class ProviderError(Exception):
        status_code = status

    def refuse(*args, **kwargs):
        raise ProviderError("secret provider text")

    monkeypatch.setattr(poster_service, "preview_poster", refuse)
    client.put("/api/settings", json={"values": {"curator.provider": "openai", "curator.api_key": "k"}})
    row = client.post("/api/collections", json={"name": "Gems"}).json()

    r = client.post(f"/api/collections/{row['id']}/poster/preview", json={"mode": "ai", "title": "Gems"})

    assert r.status_code == 502
    assert (poster_service.OPENAI_IMAGE_MODEL in r.json()["detail"]) is named
    assert "secret provider text" not in r.text


def test_a_title_the_poster_font_cannot_draw_is_said_in_plain_words(client: TestClient):
    row = client.post("/api/collections", json={"name": "Gems", "poster": {"mode": "text", "title": "漢字"}}).json()

    preview = client.post(f"/api/collections/{row['id']}/poster/preview", json={"mode": "text", "title": "漢字"})

    assert preview.status_code == 422
    assert preview.json()["detail"] == (
        "The poster font can't draw some letters in this title. Use Latin, Greek or Cyrillic letters, or pick another "
        "poster."
    )
    assert row["poster"]["has_image"] is False
    assert client.get(f"/api/collections/{row['id']}/poster/image").status_code == 404
