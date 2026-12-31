"""The fake server with a clip of ours in an ordinary film library, beside its real films."""

from __future__ import annotations

from pathlib import Path

from shortlist.engine.clients.plex_clips import PLACEHOLDER_LABEL
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.server.services.trailers import card
from tests.fakes.fake_plex import FakeMovie, FakePlexState

FILMS = 1
#: A title the server has only as our clip.
ONLY_CLIP = 999001
CLIP_KEY = 900
CLIP_TITLE = "Not Here Yet"


def add_clip(state: FakePlexState) -> None:
    state.sections[FILMS].items[CLIP_KEY] = FakeMovie(
        rating_key=CLIP_KEY,
        title=CLIP_TITLE,
        year=2024,
        added_at=946684800,
        tmdb_id=ONLY_CLIP,
        audience_rating=10.0,
        labels=[PLACEHOLDER_LABEL],
        file="/media/clips/x {edition-Trailer}.mp4",
    )


def clip_client(state: FakePlexState, pms_url: str) -> PlexClient:
    plex = PlexClient(pms_url, state.owner_token)
    plex.clip_keys = frozenset({CLIP_KEY})
    return plex


def plays(file: Path, video: bytes) -> bool:
    """Whether a title's clip is ``video``, with the title's own mark in it."""
    title = file.parent.parent if file.parent.name == "Season 00" else file.parent
    return file.read_bytes() == card.for_title(video, title.name)
