"""The short clip a trailer row plays: two lines of text, drawn and written as a video Plex plays as it is.

The standard wording ships as a file, so it needs neither Pillow nor PyAV. Wording of the owner's own is made here.
"""

from __future__ import annotations

import hashlib
import io
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from shortlist.server.text import without_emoji

HEADING = "Not on this server yet"
LINE = "Add it to your Watchlist to ask for it"
MAX_HEADING_CHARS = 60
MAX_LINE_CHARS = 120

STANDARD_CLIP = Path(__file__).resolve().parents[2] / "assets" / "trailer-card.mp4"

_WIDTH, _HEIGHT = 1280, 720
_SECONDS, _FPS = 8, 24
_BACKGROUND, _WHITE, _AMBER = (13, 13, 15), (242, 242, 245), (249, 177, 37)
#: The last box of a clip: a `free` box, which players skip, holding this tag and the hash of all before it.
_TAG = b"shortlist-clip-1"
_BOX_SIZE = 8 + len(_TAG) + 32
_BOX_HEAD = _BOX_SIZE.to_bytes(4, "big") + b"free" + _TAG
#: The box before it, holding the hash of the title's folder name.
_TITLE_HEAD = _BOX_SIZE.to_bytes(4, "big") + b"free" + b"shortlist-title1"


@dataclass(frozen=True)
class Card:
    heading: str = HEADING
    line: str = LINE


def card_from(heading: str, line: str) -> Card:
    """The owner's wording without emoji, with the standard one where a line is blank."""
    heading, line = without_emoji(heading), without_emoji(line)
    return Card(heading or HEADING, line or LINE)


def signed(video: bytes) -> bytes:
    return video + _BOX_HEAD + hashlib.sha256(video).digest()


def is_signed(data: bytes) -> bool:
    """Whether ``data`` is a clip Shortlist made, unchanged since."""
    video, box = data[:-_BOX_SIZE], data[-_BOX_SIZE:]
    return bool(video) and box == _BOX_HEAD + hashlib.sha256(video).digest()


def for_title(video: bytes, folder: str) -> bytes:
    """``video`` as one title's own file. Plex takes a new file for an old one it still has in its trash when their
    contents are the same, and the new title then starts with the old one's locked date (PMS 1.43.6)."""
    unsigned = video[:-_BOX_SIZE] if is_signed(video) else video
    return signed(unsigned + _TITLE_HEAD + hashlib.sha256(folder.encode()).digest())


@lru_cache(maxsize=4)
def clip(card: Card) -> bytes:
    """The video for ``card``. Imports PyAV only for wording that is not the standard one."""
    return STANDARD_CLIP.read_bytes() if card == Card() else signed(_encode(_draw(card)))


def picture(card: Card) -> bytes:
    """What the clip shows, as a PNG."""
    out = io.BytesIO()
    _draw(card).save(out, format="PNG")
    return out.getvalue()


def _draw(card: Card):
    from PIL import Image, ImageDraw

    from shortlist.server.services.rows.poster_service import poster_font, wrap_text

    image = Image.new("RGB", (_WIDTH, _HEIGHT), _BACKGROUND)
    draw = ImageDraw.Draw(image)
    rows = []
    for text, size, colour in ((card.heading, 58, _WHITE), (card.line, 36, _AMBER)):
        font = poster_font(size)
        rows += [(row, font, size, colour) for row in wrap_text(draw, text, font, _WIDTH - 160)]
    height = sum(int(size * 1.5) for _, _, size, _ in rows)
    y = (_HEIGHT - height) // 2
    for row, font, size, colour in rows:
        # The shipped font has one weight, so a thin outline stands in for bold.
        draw.text((_WIDTH / 2, y), row, font=font, fill=colour, anchor="ma", stroke_width=1, stroke_fill=colour)
        y += int(size * 1.5)
    return image


def _encode(image) -> bytes:
    """``image`` for a few seconds with silence, as H.264 and AAC: every Plex app plays that without converting it."""
    import av

    # A real file: `faststart`, which puts the index first, has to open what it wrote again.
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "clip.mp4"
        with av.open(path, "w", format="mp4", options={"movflags": "+faststart"}) as container:
            video = container.add_stream(
                "libx264", rate=_FPS, options={"preset": "medium", "crf": "18", "tune": "stillimage"}
            )
            video.width, video.height, video.pix_fmt = _WIDTH, _HEIGHT, "yuv420p"
            video.codec_context.thread_count = 1
            audio = container.add_stream("aac", rate=48000, layout="stereo")
            frame = av.VideoFrame.from_image(image)
            for index in range(_SECONDS * _FPS):
                frame.pts = index
                container.mux(video.encode(frame))
            container.mux(video.encode(None))
            silence = av.AudioFrame(format="fltp", layout="stereo", samples=1024)
            for plane in silence.planes:
                plane.update(bytes(plane.buffer_size))
            silence.sample_rate = 48000
            for index in range(_SECONDS * 48000 // 1024):
                silence.pts = index * 1024
                container.mux(audio.encode(silence))
            container.mux(audio.encode(None))
        return path.read_bytes()
