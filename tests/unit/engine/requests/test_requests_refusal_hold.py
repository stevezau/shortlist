"""A refused title sits out auto-send only while it would be sent the same way again."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace

import pytest

from shortlist.engine.models import ArrTarget, MediaType, MissingTitle, RequestConfig, SeerrTarget
from shortlist.engine.requests.missing import Refusal, SendSetup, _auto_eligible
from shortlist.server.services.requests.actions import target_snapshot

RADARR = ArrTarget(url="http://radarr", api_key="k", quality_profile_id=1, root_folder="/films")
SEERR = SeerrTarget(url="http://seerr", api_key="k", request_as_user_id=3)
BY_ARR = RequestConfig(auto_send=True, radarr=RADARR)
BY_SEERR = RequestConfig(auto_send=True, target="overseerr", overseerr=SEERR)


def _eligible(cfg: RequestConfig, sent_as: RequestConfig) -> bool:
    film = MissingTitle(
        tmdb_id=1, title="Film", media_type=MediaType.MOVIE, year=2024, rating=9.0, vote_count=900, demand=5
    )
    refused = {(1, MediaType.MOVIE): Refusal("no", SendSetup.from_snapshot(target_snapshot(sent_as, "movie")))}
    eligible, _held = _auto_eligible(cfg, [film], Counter(), refused=refused)
    return bool(eligible)


@pytest.mark.parametrize(
    "now,before",
    [
        pytest.param(replace(BY_ARR, radarr=replace(RADARR, root_folder="/new")), BY_ARR, id="root-folder"),
        pytest.param(replace(BY_ARR, radarr=replace(RADARR, quality_profile_id=2)), BY_ARR, id="quality-profile"),
        pytest.param(
            replace(BY_SEERR, overseerr=replace(SEERR, request_as_user_id=4)), BY_SEERR, id="request-as-account"
        ),
    ],
)
def test_changing_what_the_send_was_refused_with_lifts_the_hold(now, before):
    assert _eligible(now, before)


@pytest.mark.parametrize("cfg", [BY_ARR, BY_SEERR], ids=["radarr", "overseerr"])
def test_an_unchanged_setup_stays_held(cfg):
    assert not _eligible(cfg, cfg)
