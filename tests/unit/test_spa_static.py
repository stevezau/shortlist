"""The SPA fallback route must serve the app shell and its own bundle files — never anything
outside the web bundle. Regression for an unauthenticated path-traversal file read (a crafted
`../../config/secret.key` leaked the Fernet key + DB, collapsing the whole encryption design).
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from shortlist.server import main as main_module

SECRET = "SUPER-SECRET-FERNET-KEY-DO-NOT-LEAK"


async def _asgi_get(app, raw_path: str) -> tuple[int, bytes, dict[str, str]]:
    """Drive the ASGI app with an UN-normalized path — what a raw socket / `curl --path-as-is`
    sends. TestClient (httpx) would collapse `..` before it ever reached the app, hiding the bug."""
    status: dict[str, int] = {}
    headers: dict[str, str] = {}
    chunks: list[bytes] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            status["code"] = msg["status"]
            headers.update({k.decode().lower(): v.decode() for k, v in msg.get("headers", [])})
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": raw_path,
        "raw_path": raw_path.encode(),
        "query_string": b"",
        "headers": [],
        "server": ("test", 80),
        "client": ("1.2.3.4", 9999),
        "root_path": "",
    }
    await app(scope, receive, send)
    return status.get("code", 0), b"".join(chunks), headers


@pytest.fixture(scope="module")
def spa_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A web bundle in a temp dir, with a secret planted just outside it."""
    root = tmp_path_factory.mktemp("spa")
    web_dist = root / "web" / "dist"
    (web_dist / "assets").mkdir(parents=True)
    (web_dist / "index.html").write_text("<html>shortlist app shell</html>")
    (web_dist / "robots.txt").write_text("User-agent: *\n")
    (root / "config").mkdir()
    (root / "config" / "secret.key").write_text(SECRET)
    return root


@pytest.fixture(scope="module")
def spa_app(spa_root: Path):
    """A built app serving `spa_root`'s bundle. Read-only: one app serves every test."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(main_module, "WEB_DIST", spa_root / "web" / "dist")
        yield main_module.create_app(config_dir=spa_root / "config")


def _climb_to_secret(spa_root: Path, served_from: Path) -> str:
    """The `..` path from a served directory to the planted secret, checked to reach it."""
    relative = os.path.relpath(spa_root / "config" / "secret.key", served_from)
    assert (served_from / relative).resolve().read_text() == SECRET
    return relative


class TestSpaTraversal:
    def test_spa_traversal_falls_through_to_the_shell(self, spa_app, spa_root):
        raw_path = "/" + _climb_to_secret(spa_root, spa_root / "web" / "dist")

        status, body, _headers = asyncio.run(_asgi_get(spa_app, raw_path))

        # An escaped path is served the app shell, never the file outside the bundle.
        assert SECRET.encode() not in body
        assert b"app shell" in body
        assert status == 200

    def test_symlink_out_of_bundle_is_blocked(self, spa_app, spa_root):
        # A symlink *inside* the bundle pointing at a secret outside it: `.resolve()` follows it to
        # the real target, so containment still rejects it. Guards against a future refactor that
        # swaps `.resolve()` for a purely lexical normalize (which would silently reopen this).
        link = spa_root / "web" / "dist" / "leak.key"
        link.symlink_to(spa_root / "config" / "secret.key")
        try:
            status, body, _headers = asyncio.run(_asgi_get(spa_app, "/leak.key"))
        finally:
            link.unlink()
        assert SECRET.encode() not in body
        assert b"app shell" in body
        assert status == 200

    def test_assets_mount_traversal_is_blocked(self, spa_app, spa_root):
        # The /assets StaticFiles mount has its own containment check; a traversal there is
        # rejected outright (404) rather than falling through — either way, no leak.
        raw_path = "/assets/" + _climb_to_secret(spa_root, spa_root / "web" / "dist" / "assets")

        status, body, _headers = asyncio.run(_asgi_get(spa_app, raw_path))
        assert SECRET.encode() not in body
        assert status == 404

    def test_real_bundle_file_is_served(self, spa_app):
        status, body, _headers = asyncio.run(_asgi_get(spa_app, "/robots.txt"))
        assert status == 200
        assert b"User-agent" in body

    @pytest.mark.parametrize("raw_path", ["/\x00", "/" + "a" * 300], ids=["null-byte", "over-long-segment"])
    def test_a_path_the_filesystem_cannot_look_up_serves_the_shell(self, spa_app, raw_path):
        """Each raised inside the lookup, so an anonymous request got a 500 and a traceback in the log."""
        status, body, _headers = asyncio.run(_asgi_get(spa_app, raw_path))
        assert (status, b"app shell" in body) == (200, True)

    def test_unknown_route_serves_the_shell(self, spa_app):
        status, body, _headers = asyncio.run(_asgi_get(spa_app, "/settings/curation"))
        assert status == 200
        assert b"app shell" in body

    @pytest.mark.parametrize("raw_path", ["/api", "/api/", "/api/collections/seasons", "/api/no/such/endpoint"])
    def test_an_unknown_api_path_is_a_404_not_the_shell(self, spa_app, raw_path):
        """A removed or misspelt endpoint answered 200 with the app shell, so a client reading JSON got HTML
        and a check that an endpoint is gone passed or failed by whether the SPA had been built."""
        status, body, _headers = asyncio.run(_asgi_get(spa_app, raw_path))
        assert status == 404
        assert b"app shell" not in body

    def test_a_route_that_only_starts_with_api_still_serves_the_shell(self, spa_app):
        status, body, _headers = asyncio.run(_asgi_get(spa_app, "/apiary"))
        assert (status, b"app shell" in body) == (200, True)


class TestTheShellIsNeverServedFromCacheWithoutAsking:
    """`index.html` is the only file that NAMES the hashed bundles.

    Served with no `cache-control`, the browser guesses freshness from `last-modified` — and a
    browser that guesses "still fresh" keeps the old shell AND the old bundle it names, so a deploy
    is invisible. Reported 2026-08-25 by an owner looking straight at wording that had already
    shipped, on a server already running the new build.
    """

    def test_the_shell_must_be_revalidated(self, spa_app):
        status, body, headers = asyncio.run(_asgi_get(spa_app, "/dashboard"))

        assert status == 200
        assert b"app shell" in body
        assert "no-cache" in headers.get("cache-control", ""), (
            f"the shell may be reused without asking: cache-control={headers.get('cache-control')!r}"
        )

    def test_the_shell_by_its_own_name_is_treated_the_same(self, spa_app):
        """`/index.html` reaches the file branch rather than the fallback — same file, same rule."""
        status, _body, headers = asyncio.run(_asgi_get(spa_app, "/index.html"))

        assert status == 200
        assert "no-cache" in headers.get("cache-control", "")

    def test_a_sibling_file_is_not_forced_to_revalidate(self, spa_app):
        """Only the shell. Everything else under the bundle is content-addressed or static, and
        making it all no-cache would throw away the caching the hashed filenames exist to enable."""
        status, _body, headers = asyncio.run(_asgi_get(spa_app, "/robots.txt"))

        assert status == 200
        assert "no-cache" not in headers.get("cache-control", "")
