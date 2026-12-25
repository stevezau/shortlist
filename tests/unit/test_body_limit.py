"""The server-wide limit on request bodies (`shortlist.server.body_limit`)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI, File, Request, UploadFile
from starlette.testclient import TestClient

from shortlist.server.body_limit import MAX_BODY_BYTES, BodyLimitMiddleware
from shortlist.server.services.poster_service import MAX_UPLOAD_BYTES
from tests.shared_app import app_for

LIMIT = 1024


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = FastAPI()
    app.add_middleware(BodyLimitMiddleware, max_bytes=LIMIT)
    app.state.handled = []

    @app.post("/json")
    async def as_json(request: Request) -> dict:
        app.state.handled.append("json")
        return {"size": len(await request.body())}

    @app.post("/upload")
    async def upload(file: UploadFile = File()) -> dict:  # noqa: B008
        app.state.handled.append("upload")
        return {"size": len(await file.read())}

    with TestClient(app) as test_client:
        yield test_client


def _chunks(total: int) -> Iterator[bytes]:
    """A body sent without a Content-Length."""
    for _ in range(total // 256):
        yield b"x" * 256


class TestBodyLimit:
    def test_a_declared_length_over_the_limit_is_refused_before_the_app_runs(self, client: TestClient):
        response = client.post("/upload", files={"file": ("big.png", b"x" * LIMIT, "image/png")})

        assert response.status_code == 413
        assert "MB" in response.json()["detail"]
        assert client.app.state.handled == []

    def test_a_body_with_no_declared_length_is_refused_once_it_passes_the_limit(self, client: TestClient):
        response = client.post("/json", content=_chunks(LIMIT * 4))

        assert response.status_code == 413

    def test_an_upload_with_no_declared_length_is_refused_before_the_handler(self, client: TestClient):
        head = b'--b\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n'

        def multipart() -> Iterator[bytes]:
            yield head
            yield from _chunks(LIMIT * 4)
            yield b"\r\n--b--\r\n"

        response = client.post(
            "/upload", content=multipart(), headers={"content-type": "multipart/form-data; boundary=b"}
        )

        assert response.status_code == 413
        assert client.app.state.handled == []

    @pytest.mark.parametrize("body", [b"x" * LIMIT, _chunks(LIMIT)], ids=["declared", "chunked"])
    def test_a_body_at_the_limit_passes(self, client: TestClient, body):
        response = client.post("/json", content=body)

        assert response.json() == {"size": LIMIT}


@pytest.mark.integration
def test_the_app_refuses_a_huge_upload_before_it_asks_who_is_sending_it(tmp_path: Path):
    with TestClient(app_for(tmp_path)) as anonymous:
        oversized = b"x" * (MAX_BODY_BYTES + 1)

        response = anonymous.post(
            "/api/collections/1/poster/upload", files={"file": ("big.png", oversized, "image/png")}
        )

        assert response.status_code == 413
        assert response.headers["x-content-type-options"] == "nosniff"


def test_the_limit_leaves_room_for_the_largest_poster():
    assert MAX_BODY_BYTES > MAX_UPLOAD_BYTES + 4096
