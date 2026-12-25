"""The Your requests row's fixtures: the ledger file and the Radarr target."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from shortlist.engine.models import ArrTarget

FIX = Path(__file__).resolve().parents[1] / "fixtures"


RADARR = json.loads((FIX / "radarr_request_tags.json").read_text())


ARR = ArrTarget(url="http://arr", api_key="k", quality_profile_id=0, root_folder="", tag="shortlist")


def _radarr(items=None, tags=None) -> MagicMock:
    c = MagicMock()
    c.app_name = "Radarr"
    c.tags.return_value = {t["id"]: t["label"] for t in (tags or RADARR["tags"])}
    c.movies.return_value = RADARR["tagged_items"] if items is None else items
    return c
