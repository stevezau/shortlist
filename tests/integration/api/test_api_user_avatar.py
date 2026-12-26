"""`GET /api/users/{id}/avatar`: a person's own picture, or 204."""

from __future__ import annotations

import io
import threading
from datetime import UTC, datetime

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from PIL import Image

from shortlist.server.db.models import User
from shortlist.server.services.people import avatars

STORED = "https://plex.tv/users/sarah/avatar?c=1"


@pytest.fixture(autouse=True)
def _empty_cache():
    avatars._cache.clear()
    avatars._outage_until = 0.0
    yield
    avatars._outage_until = 0.0
    avatars._cache.clear()


def _sarah(client: TestClient, **values) -> int:
    with client.app.state.sessions() as session:
        user = session.query(User).filter(User.slug == "sarah").one()
        for name, value in {"avatar_url": STORED, **values}.items():
            setattr(user, name, value)
        session.commit()
        return user.id


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (10, 10), "red").save(out, format="PNG")
    return out.getvalue()


@respx.mock
def test_a_picture_is_served_re_encoded_and_checked_every_time(client: TestClient):
    user_id = _sarah(client)
    respx.get(STORED).respond(200, content=_png())

    response = client.get(f"/api/users/{user_id}/avatar")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    assert response.headers["cache-control"] == "private, no-cache"
    assert Image.open(io.BytesIO(response.content)).format == "WEBP"


@respx.mock
def test_the_browsers_copy_is_reused_until_the_id_has_another_picture(client: TestClient):
    user_id = _sarah(client)
    respx.get(STORED).respond(200, content=_png())
    seen = {"If-None-Match": client.get(f"/api/users/{user_id}/avatar").headers["etag"]}

    assert client.get(f"/api/users/{user_id}/avatar", headers=seen).status_code == 304

    other = STORED.replace("sarah", "mike")
    respx.get(other).respond(200, content=_png())
    _sarah(client, avatar_url=other)
    assert client.get(f"/api/users/{user_id}/avatar", headers=seen).status_code == 200

    _sarah(client, removed_at=datetime.now(UTC))
    assert client.get(f"/api/users/{user_id}/avatar", headers=seen).status_code == 204


@respx.mock
def test_slow_pictures_leave_the_other_endpoints_their_threads(client: TestClient):
    user_id = _sarah(client)
    ran_on = []

    def answer(request):
        ran_on.append(threading.current_thread().name)
        return httpx.Response(200, content=_png())

    respx.get(STORED).mock(side_effect=answer)
    client.get(f"/api/users/{user_id}/avatar")

    assert [name.startswith("avatar") for name in ran_on] == [True]


@respx.mock
def test_no_picture_is_an_empty_204(client: TestClient):
    user_id = _sarah(client)
    respx.get(STORED).respond(302, headers={"location": "https://plex.tv/avatars/letters"})

    response = client.get(f"/api/users/{user_id}/avatar")

    assert (response.status_code, response.content) == (204, b"")


@respx.mock
def test_a_failed_fetch_is_a_204_the_browser_does_not_keep(client: TestClient):
    user_id = _sarah(client)
    respx.get(STORED).mock(side_effect=httpx.ConnectError("down"))

    response = client.get(f"/api/users/{user_id}/avatar")

    assert response.status_code == 204
    assert response.headers["cache-control"] == "no-store"


@respx.mock
def test_an_unknown_or_removed_person_gets_204_and_nothing_is_fetched(client: TestClient):
    user_id = _sarah(client, removed_at=datetime.now(UTC))

    for asked in (user_id, 999_999):
        assert client.get(f"/api/users/{asked}/avatar").status_code == 204
    assert len(respx.calls) == 0


@respx.mock
def test_it_needs_the_owner(client: TestClient):
    user_id = _sarah(client)
    client.cookies.clear()

    assert client.get(f"/api/users/{user_id}/avatar").status_code == 401
    assert len(respx.calls) == 0
