"""Uninstall deletes every row of ours, by label or title marker, before it restores any share filter."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.delivery import row_marker
from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
from shortlist.server.db.models import Event, RestrictionSnapshotRow, Server, User
from tests.shared_app import app_for

OWNER_ID = 555000001
SARAH_ID = 555000100


@pytest.fixture
def client(tmp_path: Path):
    app = app_for(tmp_path)
    with TestClient(app) as test_client:
        with app.state.sessions() as session:
            session.add(
                Server(
                    machine_id="m1",
                    url="u",
                    token_enc="x",
                    version="1.43.3.10793",
                    owner_account_id=OWNER_ID,
                    plex_pass=True,
                    capabilities={},
                )
            )
            user = User(plex_account_id=SARAH_ID, username="sarah", slug="sarah", enabled=True)
            session.add(user)
            session.commit()
            session.add(
                RestrictionSnapshotRow(
                    user_id=user.id,
                    reason="initial",
                    filters_before={"filterMovies": "contentRating!=R", "filterTelevision": ""},
                    filters_after={},
                )
            )
            session.commit()
        cookie = session_serializer(app.state.session_secret).dumps({"account_id": OWNER_ID, "username": "owner"})
        test_client.cookies.set(SESSION_COOKIE, cookie)
        test_client.headers[CSRF_HEADER] = "1"
        yield test_client


class Library:
    """One movie library behind a real `PlexClient`, so ownership and deletes run the shipped code."""

    def __init__(self) -> None:
        self.rows: list[MagicMock] = []
        self.calls: list[str] = []
        self.section = MagicMock(key=1, type="movie")
        self.section.title = "Movies"
        self.section.collections.side_effect = lambda: list(self.rows)

    def add(self, title: str, *labels: str, survives_delete: bool = False) -> MagicMock:
        row = MagicMock(ratingKey=len(self.rows) + 1, labels=[SimpleNamespace(tag=tag) for tag in labels])
        row.title = title

        def delete() -> None:
            self.calls.append(f"delete {row.ratingKey}")
            if not survives_delete:
                self.rows.remove(row)

        row.delete.side_effect = delete
        self.rows.append(row)
        return row


@pytest.fixture
def server(client: TestClient, monkeypatch) -> tuple[Library, MagicMock]:
    library = Library()
    plex = PlexClient.__new__(PlexClient)
    plex._collections_cache = {}
    plex.sections = lambda types=("movie", "show"): [library.section]

    live = {"filterMovies": "contentRating!=R|label!=Shortlist_mike", "filterTelevision": ""}

    def put(_account_id: int, fields: dict[str, str]) -> None:
        library.calls.append("restore filters")
        live.update(fields)

    plextv = MagicMock()
    plextv.update_user_filters.side_effect = put
    plextv.get_user.side_effect = lambda _id: SimpleNamespace(filters=dict(live))
    plextv.list_users.side_effect = lambda: [SimpleNamespace(id=SARAH_ID, filters=dict(live))]

    monkeypatch.setattr(
        client.app.state.run_service,
        "build_context",
        lambda *, dry_run: SimpleNamespace(
            plex=plex,
            plextv=plextv,
            config=SimpleNamespace(dry_run=dry_run, filter_flush_gap_s=0.0),
            write_lock=threading.Lock(),
            clock=lambda: 0.0,
            sleep=lambda _s: None,
        ),
    )
    return library, plextv


def uninstall(client: TestClient, **body):
    return client.post("/api/system/uninstall", json=body or {"confirm": "UNINSTALL"})


class TestRowsWhoseLabelsReadEmpty:
    def test_a_marked_row_with_no_label_is_deleted_before_any_filter_is_restored(self, client, server):
        library, _ = server
        row = library.add("Picked for You" + row_marker(SARAH_ID))

        response = uninstall(client)

        assert response.status_code == 200, response.text
        assert library.calls == [f"delete {row.ratingKey}", "restore filters"]
        assert response.json()["collections_detail"] == [{"library": "Movies", "person": "sarah", "title": row.title}]

    def test_the_preview_lists_it_and_deletes_nothing(self, client, server):
        library, _ = server
        library.add("Popular on this server" + row_marker(0))

        body = uninstall(client, dry_run=True).json()

        assert [entry["person"] for entry in body["collections_detail"]] == ["Shared row"]
        assert library.calls == []

    def test_an_unmarked_unlabelled_collection_is_someone_elses_and_stays(self, client, server):
        library, _ = server
        library.add("Kometa Trending", "Overlay")

        assert uninstall(client).json()["collections_deleted"] == []
        assert library.calls == ["restore filters"]


class TestARowStillOnTheServer:
    def test_no_filter_is_restored_while_a_row_survives_its_delete(self, client, server):
        library, plextv = server
        library.add("Picked for You" + row_marker(SARAH_ID), "Shortlist_sarah", survives_delete=True)

        response = uninstall(client)

        assert response.status_code == 500
        assert "still on Plex" in response.json()["detail"]
        plextv.update_user_filters.assert_not_called()
        with client.app.state.sessions() as session:
            summary = session.query(Event).filter_by(scope="system.uninstall").one()
        assert "still on Plex" in summary.message["stopped_by"]
