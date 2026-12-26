"""Shared by the ``test_rows_*`` modules."""

from shortlist.engine.models import MediaType, Pick


def make_pick(tmdb_id: int, rank: int = 1, media_type: MediaType = MediaType.MOVIE, seed_id: int | None = None) -> Pick:
    return Pick(
        tmdb_id=tmdb_id,
        rating_key=tmdb_id * 10,
        title=f"t{tmdb_id}",
        rank=rank,
        reason="",
        media_type=media_type,
        seed_tmdb_id=seed_id,
    )
