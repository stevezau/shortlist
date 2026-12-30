"""The emails the design tests compare: every mix of parts, with and without the link that stops them."""

from __future__ import annotations

import io
import json
from pathlib import Path

from PIL import Image

from shortlist.server.services.email.message import MailTitle, Words, words_for

#: What these emails were before the email had a design, by `name`. See `tests/fixtures/README.md`.
BEFORE = Path(__file__).resolve().parents[4] / "fixtures" / "email_before_design.json"
STOP_URL = "https://shortlist.example.com/api/email/stop?t=token"
NOTE = 'Hello & welcome.\n\n   \nNew this week: 5 * 3 * 2 "films" <for you>.'

_ASK = [
    MailTitle(
        "The Paper Lighthouse",
        2021,
        "movie",
        "Because you watched A Quiet Harbour & liked it.",
        "/paper.jpg",
        "https://watch.plex.tv/movie/the-paper-lighthouse",
        ("Drama", "Mystery", "Romance"),
        "tt1234567",
    ),
    MailTitle("Night Bus to Vega", None, "show", "A slow, funny road story.", "", "https://watch.plex.tv/show/vega"),
]
_READY = [
    MailTitle(
        "Seven Copper Kettles",
        1998,
        "movie",
        "It's from the top of your own row.",
        "/kettles.jpg",
        "https://app.plex.tv/desktop/#!/server/abc/details?key=%2Flibrary%2Fmetadata%2F7",
        ("Comedy",),
        "tt7654321",
        phone_url="https://watch.plex.tv/movie/seven-copper-kettles",
        rating_key=7,
    ),
]
PARTS = {"ask": (_ASK, []), "ready": ([], _READY), "both": (_ASK, _READY)}


def name(parts: str, stop: bool) -> str:
    return f"{parts}-{'stop' if stop else 'reply'}"


def scenario(parts: str, stop: bool) -> tuple[Words, list[MailTitle], list[MailTitle], str]:
    """The words, the titles to request, the ones ready to watch and the stop link of one email."""
    titles, ready = PARTS[parts]
    words = words_for("Alex", "Den", "wait", titles, ready=ready, note=NOTE, stop_link=stop)
    return words, titles, ready, STOP_URL if stop else ""


def before(parts: str, stop: bool) -> dict[str, str]:
    """The ``html`` and ``text`` of that email as it was sent before."""
    return json.loads(BEFORE.read_text(encoding="utf-8"))[name(parts, stop)]


def picture(size: tuple[int, int], mode: str = "RGB", colour=(200, 30, 30)) -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, colour).save(out, "PNG")
    return out.getvalue()
