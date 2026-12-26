"""Whose picture is taken from where: redirects, limits and the in-memory cache.

No test touches the network: `respx` intercepts every httpx call.
"""

from __future__ import annotations

import io
import struct
import zlib

import httpx
import pytest
import respx
from PIL import Image

from shortlist.server.services.people import avatars
from shortlist.server.services.people.avatars import AvatarUnavailable, avatar_for

STORED = "https://plex.tv/users/abc/avatar?c=1"
ASSET = "https://assets.plex.tv/avatars/abc.png"


@pytest.fixture(autouse=True)
def _faked_network():
    avatars._cache.clear()
    avatars._outage_until = 0.0
    with respx.mock:
        yield
    avatars._cache.clear()
    avatars._outage_until = 0.0


def png(width: int = 200, height: int = 120) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(out, format="PNG")
    return out.getvalue()


def huge_png_header() -> bytes:
    """A PNG that declares 100,000 x 100,000 pixels in a few bytes."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", 100_000, 100_000, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\0")) + chunk(b"IEND", b"")


def redirect(location: str) -> httpx.Response:
    return httpx.Response(302, headers={"location": location})


class TestWhatCountsAsAPicture:
    def test_a_direct_answer_is_cropped_square_and_re_encoded(self):
        respx.get(STORED).respond(200, content=png())

        body, content_type = avatar_for(STORED)

        image = Image.open(io.BytesIO(body))
        assert (content_type, image.format, image.size) == ("image/webp", "WEBP", (96, 96))

    def test_a_small_picture_is_not_scaled_up(self):
        respx.get(STORED).respond(200, content=png(40, 50))

        body, _ = avatar_for(STORED)

        assert Image.open(io.BytesIO(body)).size == (40, 40)

    @pytest.mark.parametrize(
        "target",
        [
            ASSET,
            "https://secure.gravatar.com/avatar/abc",
            "https://www.gravatar.com/avatar/abc",
            "https://plex.tv/users/abc/photo",
        ],
    )
    def test_a_redirect_to_an_allowed_host_is_followed(self, target):
        respx.get(STORED).mock(return_value=redirect(target))
        respx.get(target).respond(200, content=png())

        assert avatar_for(STORED) is not None

    @pytest.mark.parametrize("target", ["https://plex.tv/avatars/letters?c=1", "/avatars/letters"])
    def test_plex_drawn_letters_are_no_picture_and_are_not_fetched(self, target):
        respx.get(STORED).mock(return_value=redirect(target))

        assert avatar_for(STORED) is None
        assert len(respx.calls) == 1

    @pytest.mark.parametrize(
        "target",
        [
            "https://evil.example/a.png",
            "https://assets.plex.tv.evil.example/a.png",
            "http://assets.plex.tv/avatars/abc.png",
            "https://assets.plex.tv:8443/a.png",
            "https://user:pass@assets.plex.tv/a.png",
        ],
    )
    def test_a_redirect_anywhere_else_is_not_followed(self, target):
        respx.get(STORED).mock(return_value=redirect(target))

        assert avatar_for(STORED) is None
        assert len(respx.calls) == 1

    def test_no_more_than_two_redirects_are_followed(self):
        respx.get(STORED).mock(return_value=redirect("https://plex.tv/one"))
        respx.get("https://plex.tv/one").mock(return_value=redirect("https://plex.tv/two"))
        respx.get("https://plex.tv/two").mock(return_value=redirect(ASSET))

        assert avatar_for(STORED) is None
        assert len(respx.calls) == 3

    @pytest.mark.parametrize(
        "url", ["http://plex.tv/users/abc/avatar", "https://assets.plex.tv/a.png", "https://evil.example/a", "", "x"]
    )
    def test_only_an_https_plex_tv_url_is_fetched_at_all(self, url):
        assert avatar_for(url) is None
        assert len(respx.calls) == 0

    def test_an_oversized_body_is_refused(self):
        # A valid picture padded past the cap, so only the size can be what refuses it.
        respx.get(STORED).respond(200, content=png() + b"\0" * (5 * 1024 * 1024))

        assert avatar_for(STORED) is None

    @pytest.mark.parametrize(
        "body", [b"<html>sign in</html>", huge_png_header(), png()[:40]], ids=["html", "huge", "truncated"]
    )
    def test_a_body_that_is_not_a_readable_picture_is_refused(self, body):
        respx.get(STORED).respond(200, content=body)

        assert avatar_for(STORED) is None

    def test_no_token_cookie_or_credential_is_sent(self, monkeypatch):
        monkeypatch.setenv("PLEX_TOKEN", "secret-token")
        respx.get(STORED).mock(
            return_value=httpx.Response(302, headers={"location": ASSET, "set-cookie": "s=1; Domain=plex.tv"})
        )
        respx.get(ASSET).respond(200, content=png())

        avatar_for(STORED)

        assert len(respx.calls) == 2
        for call in respx.calls:
            headers = call.request.headers
            assert not {"authorization", "cookie", "x-plex-token"} & set(headers)
            assert "secret-token" not in str(call.request.url)


class TestTheCache:
    @pytest.mark.parametrize("status", [200, 404])
    def test_a_real_answer_is_asked_for_once(self, status):
        route = respx.get(STORED).respond(status, content=png())

        assert avatar_for(STORED) == avatar_for(STORED)
        assert route.call_count == 1

    @pytest.mark.parametrize(
        "failure",
        [httpx.ConnectTimeout("slow"), httpx.Response(503), httpx.Response(429)],
        ids=["timeout", "503", "429"],
    )
    def test_a_failure_is_remembered_only_for_a_few_minutes(self, failure, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(avatars.time, "monotonic", lambda: now[0])
        route = respx.get(STORED)
        route.side_effect = [failure, httpx.Response(200, content=png())]

        for _ in range(2):
            with pytest.raises(AvatarUnavailable):
                avatar_for(STORED)
        assert route.call_count == 1

        now[0] += 301
        assert avatar_for(STORED) is not None

    def test_no_picture_is_asked_again_after_an_hour(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(avatars.time, "monotonic", lambda: now[0])
        respx.get(STORED).side_effect = [httpx.Response(404), httpx.Response(200, content=png())]

        assert avatar_for(STORED) is None
        now[0] += 3599
        assert avatar_for(STORED) is None
        now[0] += 2
        assert avatar_for(STORED) is not None

    def test_nobody_elses_picture_is_asked_for_while_plex_cannot_be_reached(self, monkeypatch):
        now = [1000.0]
        monkeypatch.setattr(avatars.time, "monotonic", lambda: now[0])
        other = STORED.replace("abc", "xyz")
        respx.get(STORED).mock(side_effect=httpx.ConnectTimeout("slow"))
        route = respx.get(other).respond(200, content=png())

        for url in (STORED, other):
            with pytest.raises(AvatarUnavailable):
                avatar_for(url)
        assert route.call_count == 0

        now[0] += 61
        assert avatar_for(other) is not None

    def test_a_blocked_gravatar_leaves_everyone_elses_picture(self):
        gravatar = "https://www.gravatar.com/avatar/abc"
        other = STORED.replace("abc", "xyz")
        respx.get(STORED).mock(return_value=redirect(gravatar))
        respx.get(gravatar).mock(side_effect=httpx.ConnectError("blocked"))
        respx.get(other).respond(200, content=png())

        with pytest.raises(AvatarUnavailable):
            avatar_for(STORED)
        assert avatar_for(other) is not None

    def test_the_oldest_entry_is_dropped_when_full(self, monkeypatch):
        monkeypatch.setattr(avatars, "_MAX_ENTRIES", 2)
        respx.get(url__startswith="https://plex.tv/").respond(404)

        for stamp in range(3):
            avatar_for(f"https://plex.tv/users/abc/avatar?c={stamp}")

        assert [url[-1] for url in avatars._cache] == ["1", "2"]
