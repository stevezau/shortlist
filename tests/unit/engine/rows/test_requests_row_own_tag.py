"""Shortlist's own request tag is recognised in the form Radarr/Sonarr store it."""

from __future__ import annotations

import pytest

from shortlist.engine.clients.arr import sanitize_tag
from shortlist.engine.rows.requested import RequestSources, collect_requests
from tests.unit.engine.rows.ledger_rows_support import ledger_person
from tests.unit.engine.rows.requests_row_support import ARR, _radarr


@pytest.mark.parametrize("setting", ["Shortlist.Auto", "Shortlist + AI", "my  tag"])
def test_a_title_shortlist_added_is_not_one_the_person_asked_for(setting: str):
    person = ledger_person(1)
    tags = [{"id": 1, "label": sanitize_tag(setting)}, {"id": 2, "label": "req-person1"}]
    ours = {"tmdbId": 11, "tags": [1, 2], "hasFile": True, "movieFile": {}, "title": "Added by Shortlist"}
    asked = {"tmdbId": 12, "tags": [2], "hasFile": True, "movieFile": {}, "title": "Asked for"}
    sources = RequestSources(radarr=ARR, shortlist_tag=setting)

    ledger = collect_requests(
        sources, [person], radarr=_radarr(items=[ours, asked], tags=tags), patterns=frozenset({"req-{username}"})
    )

    assert [t.tmdb_id for t in ledger.titles] == [12]
