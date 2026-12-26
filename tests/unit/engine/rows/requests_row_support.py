"""The Your requests row's fixtures: the ledger file, the arr target, and one person's Overseerr request."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from shortlist.engine.models import ArrTarget, SeerrTarget, UserProfile, UserType

FIX = Path(__file__).resolve().parents[3] / "fixtures"


RADARR = json.loads((FIX / "radarr_request_tags.json").read_text())


ARR = ArrTarget(url="http://arr", api_key="k", quality_profile_id=0, root_folder="", tag="shortlist")
SEERR = SeerrTarget(url="http://seerr.test", api_key="k")
PERSON = UserProfile(username="person1", plex_account_id=100001, user_type=UserType.SHARED, slug="person1")


def _radarr(items=None, tags=None) -> MagicMock:
    c = MagicMock()
    c.app_name = "Radarr"
    c.tags.return_value = {t["id"]: t["label"] for t in (tags or RADARR["tags"])}
    c.movies.return_value = RADARR["tagged_items"] if items is None else items
    return c


def _person_radarr(items: list[dict]) -> MagicMock:
    """A Radarr whose one tag is the one Overseerr puts on ``PERSON``'s requests."""
    return _radarr(items, [{"id": 1, "label": "11-person1"}])


def _request(tmdb_id: int = 7, *, kind: str = "movie", status: int = 5, season: str = "", **media) -> dict:
    row = {
        "status": status,
        "type": kind,
        "createdAt": "2026-09-01T00:00:00.000Z",
        "requestedBy": {"id": 11, "plexId": PERSON.plex_account_id},
        "media": {"tmdbId": tmdb_id, "status": 5, "mediaAddedAt": "2026-09-02T00:00:00.000Z", **media},
    }
    if season:
        row["seasons"] = [{"status": status, "updatedAt": season}]
    return row


def _seerr(requests: list[dict]) -> MagicMock:
    client = MagicMock()
    client.user_identities.return_value = {11: {"created_at": None, "plex_id": PERSON.plex_account_id}}
    client.requests.return_value = requests
    client.arr_settings.return_value = {"radarr": [], "sonarr": []}
    client.media_dates.return_value = {}
    return client


def _item(tmdb_id: object, title: str = "Alpha", tags: object = (1,)) -> dict:
    return {
        "tmdbId": tmdb_id,
        "title": title,
        "tags": list(tags) if isinstance(tags, tuple) else tags,
        "added": "2026-09-01T00:00:00Z",
        "hasFile": True,
    }
