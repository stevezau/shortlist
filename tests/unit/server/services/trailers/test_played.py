"""Which plays of a trailer clip may be taken back, replayed from a real server's answers."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from shortlist.engine.models import UserProfile, UserType
from shortlist.server.services.trailers import played
from tests.unit.engine.clients.play_history_support import _response, client  # noqa: F401

RECORDED = json.loads((Path(__file__).resolve().parents[4] / "fixtures" / "pms_trailer_clip_plays.json").read_text())
FILM = RECORDED["film_played_then_deleted"]


@pytest.mark.parametrize(
    ("recorded", "of", "library", "made_at", "takes_back"),
    [
        (FILM["its_clip_before_anyone_opened_it"], "clip", "1", 0, False),
        (FILM["its_clip_after_one_play"], "clip", "1", 0, False),
        (RECORDED["show_clip_played_once"], "show", "2", 0, True),
        (RECORDED["clip_played_again_after_unscrobble"], "clip", "1", 0, True),
        (RECORDED["clip_played_again_after_unscrobble"], "clip", "1", 1_900_000_000, False),
    ],
    ids=[
        "an old watch",
        "an old watch and the clip",
        "the show's clip",
        "the clip after a reset",
        "a play from before the clip",
    ],
)
def test_only_a_lone_play_of_the_clip_is_taken_back(client, recorded, of, library, made_at, takes_back):
    item = recorded[of]
    root = ET.Element("MediaContainer", totalSize=str(len(recorded["log"])))
    for row in recorded["log"]:
        ET.SubElement(root, "Video", {name: str(value) for name, value in row.items()})
    clip = played._Clip(
        item["type"], 1, int(item["ratingKey"]), library, item["title"], datetime.fromtimestamp(made_at, UTC)
    )
    owner = UserProfile("owner", 555, UserType.OWNER)
    answer = _response(ET.tostring(root, "unicode"))

    with patch("shortlist.engine.clients.plex_pms.http_retry.get", return_value=answer):
        done = played._is_the_clips_play(
            SimpleNamespace(plex=client), clip, owner, (item["viewCount"], item["lastViewedAt"])
        )

    assert done is takes_back
