"""The write clock belongs to a server: rows whose Radarr targets have different URLs are paced separately.

The sharing half (one URL, one clock) is in ``test_requests.py``.
"""

from __future__ import annotations

from unittest.mock import MagicMock

from shortlist.engine.models import ArrTarget, MediaType, MissingTitle, RequestConfig
from shortlist.engine.requests import missing as requests_mod


def test_targets_on_different_servers_get_their_own_write_clock(monkeypatch):
    clocks: dict[str, list[float]] = {}

    def factory(target, **kwargs):
        clocks[target.url] = kwargs["write_clock"]
        radarr = MagicMock()
        radarr.add_movie.return_value = ("requested", "added", None)
        return radarr

    monkeypatch.setattr(requests_mod, "RadarrClient", factory)
    targets = {
        row: ArrTarget(url=f"http://{row}.test", api_key="k", quality_profile_id=1, root_folder="/movies")
        for row in ("kids", "main")
    }

    requests_mod.request_titles_by_row(
        {row: RequestConfig(enabled=True, radarr=target) for row, target in targets.items()},
        MagicMock(),
        [
            (row, MissingTitle(index, "film", MediaType.MOVIE, 2020, rating=8, vote_count=1000))
            for index, row in enumerate(targets, start=1)
        ],
        dry_run=False,
    )

    assert set(clocks) == {"http://kids.test", "http://main.test"}
    assert clocks["http://kids.test"] is not clocks["http://main.test"]
