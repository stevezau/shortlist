"""Shared by the requests API tests: a client with three queued titles, and the Sonarr/Radarr and TMDB fakes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.models import ArrTarget, RequestConfig
from shortlist.server.db.models import RequestCandidate


@pytest.fixture
def client(client: TestClient) -> TestClient:
    """The shared signed-in client, with two titles waiting (ids 1 and 2) and one already sent (id 3)."""
    with client.app.state.sessions() as session:
        # Explicit PK ids distinct from tmdb_ids — the API acts on the row id, and keeping them
        # different guards against any id/tmdb_id mix-up.
        session.add(
            RequestCandidate(
                id=1,
                tmdb_id=10,
                media_type="movie",
                title="Wanted Film",
                year=2024,
                rating=8.4,
                vote_count=1000,
                demand=2,
                tags=["kids", "sarah"],  # per-user + per-row tags recorded when it was queued
                wanters=["Sarah", "Mike"],  # the two people whose picks wanted it
                poster_path="/wanted-film.jpg",  # the inbox shows the artwork
                overview="Two people want this one.",  # ...and the synopsis, to judge it by
            )
        )
        session.add(
            RequestCandidate(
                id=2,
                tmdb_id=20,
                media_type="show",
                title="Wanted Show",
                year=2024,
                rating=8.9,
                vote_count=2000,
                demand=5,
            )
        )
        session.add(
            RequestCandidate(
                id=3, tmdb_id=30, media_type="movie", title="Sent Film", rating=8.0, vote_count=500, status="sent"
            )
        )
        session.commit()
    return client


def _inbox(client: TestClient) -> list[dict]:
    """Every visible title: the Waiting tab, then Sent, then Rejected, each in the list's own order."""
    rows: list[dict] = []
    for status in ("pending", "sent", "rejected"):
        page = client.get("/api/requests", params={"status": status, "limit": 200}).json()
        rows.extend(page["items"])
    return rows


class FakeArr:
    def __init__(self):
        self.movie_calls: list[tuple[int, bool]] = []
        self.series_calls: list[tuple[int, bool]] = []
        self.monitor_calls: list[str] = []  # the Sonarr monitor mode each approval was sent under
        self.tag_calls: list[set[str]] = []

    def add_movie(
        self, tmdb_id: int, *, dry_run: bool, extra_tags: set[str] | None = None
    ) -> tuple[str, str, str | None]:
        self.movie_calls.append((tmdb_id, dry_run))
        self.tag_calls.append(set(extra_tags or set()))
        return ("would_request" if dry_run else "requested", "queued in Radarr", f"movie-{tmdb_id}")

    def add_series(
        self,
        tvdb_id: int,
        *,
        dry_run: bool,
        extra_tags: set[str] | None = None,
        monitor: str = "all",
        season_count: int = 1,
        tmdb_seasons: dict[int, bool] | None = None,
    ) -> tuple[str, str, str | None]:
        self.series_calls.append((tvdb_id, dry_run))
        self.monitor_calls.append(monitor)
        self.tag_calls.append(set(extra_tags or set()))
        return ("would_request" if dry_run else "requested", "queued in Sonarr", f"series-{tvdb_id}")


class FakeTmdb:
    def tvdb_id(self, tmdb_id: int, media_type) -> int | None:
        return 7777

    def imdb_id(self, tmdb_id: int, media_type) -> str | None:
        return None

    def poster_path(self, tmdb_id: int, media_type) -> str:
        # Must exist: the engine's poster backfill runs inside a bare `except Exception`, so a stub
        # missing this method turns into a swallowed AttributeError rather than a failing test.
        return f"/poster-{tmdb_id}.jpg"

    def overview(self, tmdb_id: int, media_type) -> str:
        return f"synopsis for {tmdb_id}"  # must exist for the same reason poster_path must


def _fake_requests_ctx(cfg: RequestConfig | None):
    """Stand in for RunService.build_requests_context() -> (RequestConfig | None, TmdbClient)."""
    return (cfg, FakeTmdb())


_RADARR = ArrTarget(url="http://radarr", api_key="k", quality_profile_id=1, root_folder="/movies")
