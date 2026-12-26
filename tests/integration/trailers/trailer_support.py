"""A fake server with a third library, "Trailers", holding nothing but stand-in clips."""

from __future__ import annotations

from shortlist.engine.clients.plex_pms import PLACEHOLDER_LABEL, PlexClient
from tests.fakes.fake_plex import FakeMovie, FakePlexState

TRAILERS = 3
#: A title only the trailer library has.
ONLY_STAND_IN = 999001
STAND_IN_KEY = 900


def add_trailer_library(state: FakePlexState) -> None:
    section = state.add_section(TRAILERS, "movie", "Trailers")
    section.items[STAND_IN_KEY] = FakeMovie(
        rating_key=STAND_IN_KEY,
        title="Not Here Yet",
        year=2024,
        added_at=946684800,
        tmdb_id=ONLY_STAND_IN,
        audience_rating=7.0,
        labels=[PLACEHOLDER_LABEL],
        edition_title="Trailer",
    )


def trailer_client(state: FakePlexState, pms_url: str) -> PlexClient:
    plex = PlexClient(pms_url, state.owner_token)
    plex.trailer_library_keys = frozenset({str(TRAILERS)})
    return plex
