"""A person's own Plex profile picture, fetched by the server and shrunk for the web app.

The stored URL is plex.tv's, and what it answers is not trusted: the redirects are followed by hand
against a list of hosts, the body is capped, and only a re-encoded copy ever leaves this module.
Nothing is written to disk, so removing a person leaves no picture behind.
"""

from __future__ import annotations

import asyncio
import io
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

import httpx

_PLEX_HOST = "plex.tv"
_REDIRECT_HOSTS = frozenset({_PLEX_HOST, "assets.plex.tv", "secure.gravatar.com", "www.gravatar.com"})
_MAX_REDIRECTS = 2
_TIMEOUT_S = 5.0
_MAX_BYTES = 5 * 1024 * 1024
# Checked from the header before anything is decoded: a small file can declare gigabytes of pixels.
_MAX_PIXELS = 16_000_000
_SIDE = 96

_MAX_ENTRIES = 512
_FAILURE_KEEP_S = 300.0
# "No picture" is asked again after this: a passing 403 or 404 looks the same as having none.
_NONE_KEEP_S = 3600.0
# How long nobody's picture is asked for once plex.tv can't be reached.
_OUTAGE_S = 60.0
# Threads of their own: a page asks for everyone's picture at once, and a slow plex.tv would otherwise hold
# the threads every other endpoint runs on.
_threads = ThreadPoolExecutor(max_workers=4, thread_name_prefix="avatar")

Picture = tuple[bytes, str]


class AvatarUnavailable(Exception):
    """Plex could not be asked, so whether there is a picture is unknown."""


# URL -> (when to ask again; the picture, None for no picture, or the failure)
_cache: OrderedDict[str, tuple[float, Picture | AvatarUnavailable | None]] = OrderedDict()
_lock = threading.Lock()
_outage_until = 0.0


async def read_avatar(url: str) -> Picture | None:
    """:func:`avatar_for`, away from the event loop."""
    return await asyncio.get_running_loop().run_in_executor(_threads, avatar_for, url)


def avatar_for(url: str) -> Picture | None:
    """The person's own picture as a small WebP, or None when they have none.

    Args:
        url: The avatar URL stored for them by the user sync.

    Raises:
        AvatarUnavailable: the fetch failed. Remembered for a few minutes, so a page of people does not
            wait on an unreachable plex.tv on every load.
    """
    global _outage_until
    with _lock:
        ask_again_at, known = _cache.get(url, (0.0, None))
        outage = time.monotonic() < _outage_until
    if time.monotonic() < ask_again_at:
        if isinstance(known, AvatarUnavailable):
            raise AvatarUnavailable
        return known
    if outage:
        raise AvatarUnavailable
    # Fetched outside the lock: one slow picture must not hold up everyone else's.
    try:
        raw = _download(url)
    except (httpx.HTTPError, AvatarUnavailable) as failure:
        # Only plex.tv's own failure is everyone's: a network that blocks Gravatar still reaches the others.
        if isinstance(failure, httpx.TransportError) and failure.request.url.host == _PLEX_HOST:
            with _lock:
                _outage_until = time.monotonic() + _OUTAGE_S
        _remember(url, _FAILURE_KEEP_S, AvatarUnavailable())
        # `from None`: the httpx error quotes the URL, which must not reach a log.
        raise AvatarUnavailable from None
    picture = _shrink(raw) if raw is not None else None
    # A picture is kept for good: the stored URL changes when the picture does.
    _remember(url, float("inf") if picture else _NONE_KEEP_S, picture)
    return picture


def _remember(url: str, keep_s: float, answer: Picture | AvatarUnavailable | None) -> None:
    with _lock:
        _cache[url] = (time.monotonic() + keep_s, answer)
        _cache.move_to_end(url)
        while len(_cache) > _MAX_ENTRIES:
            _cache.popitem(last=False)


def _allowed(url: httpx.URL, hosts: frozenset[str]) -> bool:
    return url.scheme == "https" and url.host in hosts and url.port is None and not url.userinfo


def _download(url: str) -> bytes | None:
    """The original picture's bytes, or None when there is none this app will take.

    Raises:
        httpx.HTTPError: the request did not complete.
        AvatarUnavailable: the server answered 5xx or 429, or sent the picture too slowly.
    """
    try:
        target = httpx.URL(url)
    except httpx.InvalidURL:
        return None
    if not _allowed(target, frozenset({_PLEX_HOST})):
        return None
    deadline = time.monotonic() + _TIMEOUT_S
    for _ in range(_MAX_REDIRECTS + 1):
        # A one-off request each hop: no client to carry a cookie over, and no Plex token is ever added.
        with httpx.stream("GET", target, follow_redirects=False, timeout=_TIMEOUT_S) as response:
            if response.status_code >= 500 or response.status_code == 429:
                raise AvatarUnavailable
            if response.is_redirect:
                try:
                    target = target.join(response.headers.get("location", ""))
                except httpx.InvalidURL:
                    return None
                # plex.tv/avatars/ is Plex's own drawing of their initials, which is not their picture.
                if target.host == _PLEX_HOST and target.path.startswith("/avatars/"):
                    return None
                if not _allowed(target, _REDIRECT_HOSTS):
                    return None
                continue
            if response.status_code != 200:
                return None
            body = bytearray()
            for chunk in response.iter_bytes():
                body += chunk
                if len(body) > _MAX_BYTES:
                    return None
                # The client's timeout is per read, so a trickle would never trip it.
                if time.monotonic() > deadline:
                    raise AvatarUnavailable
            return bytes(body)
    return None


def _shrink(raw: bytes) -> Picture | None:
    """A square WebP of at most 96px, or None. The original bytes are never passed on."""
    try:
        from PIL import Image, ImageOps
    except ImportError:  # pragma: no cover - posters extra missing from the runtime
        return None
    try:
        image = Image.open(io.BytesIO(raw), formats=["PNG", "JPEG", "GIF", "WEBP"])
        if image.width * image.height > _MAX_PIXELS:
            return None
        image = ImageOps.exif_transpose(image).convert("RGBA")
        side = min(_SIDE, image.width, image.height)
        image = ImageOps.fit(image, (side, side))
        out = io.BytesIO()
        image.save(out, format="WEBP")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        # Pillow reports a broken file as any of these; an unreadable picture is simply no picture.
        return None
    return out.getvalue(), "image/webp"
