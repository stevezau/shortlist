"""The row rules the web app's two doors (PATCH and `/rename`) share with the assistant's edit
(tests/unit/server/assistant/adapters/test_assistant_row_rules.py holds the same cases)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import Collection, Theme


def _default(client: TestClient) -> dict:
    return next(row for row in client.get("/api/collections").json() if row["slug"] == "picked")


@pytest.mark.parametrize("door", ["patch", "patch_dry_run", "rename", "settings"])
def test_renaming_the_default_row_onto_another_rows_title_is_refused_at_every_door(client: TestClient, door: str):
    client.post("/api/collections", json={"name": "Quiet picks"})
    default = _default(client)
    before = client.get("/api/settings").json()["row.name_template"]

    if door == "rename":
        refused = client.post(f"/api/collections/{default['id']}/rename", json={"name_template": "Quiet picks"})
    elif door == "settings":
        refused = client.put("/api/settings", json={"values": {"row.name_template": "Quiet picks"}})
    else:
        body = {"name": "Quiet picks", "dry_run": door == "patch_dry_run"}
        refused = client.patch(f"/api/collections/{default['id']}", json=body)

    assert refused.status_code == 422, refused.text
    assert client.get("/api/settings").json()["row.name_template"] == before


def test_clearing_the_theme_of_a_row_with_an_explore_setting_resets_it_on_the_web(client: TestClient):
    with client.app.state.sessions() as session:
        theme = Theme(slug="fixed", name="Fixed")
        session.add(theme)
        session.flush()
        row = Collection(slug="ai", name="AI picks", theme_id=theme.id, theme_mode="explore", theme_days=7)
        session.add(row)
        session.commit()
        row_id = row.id

    saved = client.patch(f"/api/collections/{row_id}", json={"name": "AI picks", "theme_id": None})

    assert saved.status_code == 200, saved.text
    assert (saved.json()["theme_id"], saved.json()["theme_mode"], saved.json()["theme_days"]) == (None, "fixed", None)


def test_a_row_whose_title_already_clashes_can_change_media_on_the_web(client: TestClient):
    with client.app.state.sessions() as session:
        first = Collection(slug="one", name="Twins")
        session.add_all([first, Collection(slug="two", name="Twins")])
        session.commit()
        row_id = first.id

    saved = client.patch(f"/api/collections/{row_id}", json={"name": "Twins", "media": "movie"})

    assert saved.status_code == 200, saved.text


def test_a_new_theme_that_titles_the_row_like_another_is_refused_on_the_web(client: TestClient):
    with client.app.state.sessions() as session:
        theme = Theme(slug="heists", name="Heists")
        session.add(theme)
        session.flush()
        row = Collection(slug="one", name="{theme}", audience="subset")
        session.add_all([row, Collection(slug="two", name="Heists")])
        session.commit()
        row_id, theme_id = row.id, theme.id

    refused = client.patch(f"/api/collections/{row_id}", json={"name": "{theme}", "theme_id": theme_id})

    assert refused.status_code == 422, refused.text


def test_an_anchor_stored_on_a_row_does_not_block_an_edit_that_leaves_it_alone(client: TestClient):
    with client.app.state.sessions() as session:
        row = Collection(slug="one", name="Mine", hub_anchor={"1": {"row": "gone"}})
        session.add(row)
        session.commit()
        row_id = row.id

    saved = client.patch(f"/api/collections/{row_id}", json={"name": "Mine", "size": 12})

    assert saved.status_code == 200, saved.text
