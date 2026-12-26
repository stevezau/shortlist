"""What one bad read, one odd record or two copies of a title do to the "Your requests" ledger and picks."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients.arr import ArrError
from shortlist.engine.clients.seerr import SeerrError
from shortlist.engine.models import (
    MediaType,
    RequestSources,
)
from shortlist.engine.rows.requested import collect_requests
from tests.log_support import captured_messages
from tests.unit.engine.rows.requests_row_support import ARR, PERSON, SEERR, _item, _person_radarr, _request, _seerr


def _sonarr(items: list[dict]) -> MagicMock:
    client = MagicMock()
    client.app_name = "Sonarr"
    client.tags.return_value = {1: "11-person1"}
    client.series.return_value = items
    return client


@pytest.fixture
def logged():
    with captured_messages(format="{message}\n{exception}", diagnose=False) as lines:
        yield lines


class TestTheSettingsRead:
    """Only the setup screen reads the Radarr/Sonarr server list, so it can never cost a request."""

    @pytest.mark.parametrize("error", [SeerrError("HTTP 500"), ValueError("odd reply")])
    def test_a_failed_read_keeps_the_requests_and_the_ledger_complete(self, error):
        seerr = _seerr([_request()])
        seerr.arr_settings.side_effect = error

        ledger = collect_requests(RequestSources(overseerr=SEERR), [PERSON], seerr=seerr)

        assert [t.tmdb_id for t in ledger.titles] == [7]
        assert ledger.complete and ledger.unreadable == set()
        assert len(ledger.problems) == 1 and "settings could not be read" in ledger.problems[0]


class TestFailureLogging:
    def test_an_outage_is_left_for_the_caller_to_log(self, logged):
        seerr = _seerr([])
        seerr.user_identities.side_effect = SeerrError("down")
        radarr = _person_radarr([])
        radarr.tags.side_effect = ArrError("down")

        ledger = collect_requests(RequestSources(overseerr=SEERR, radarr=ARR), [PERSON], seerr=seerr, radarr=radarr)

        assert len(ledger.problems) == 2
        assert logged == []

    def test_an_unexpected_error_is_logged_with_its_traceback(self, logged):
        seerr = _seerr([])
        seerr.requests.side_effect = KeyError("boom")

        ledger = collect_requests(RequestSources(overseerr=SEERR), [PERSON], seerr=seerr)

        assert not ledger.complete
        assert "Traceback" in "".join(logged)


class TestOneMalformedArrRecord:
    def test_it_marks_only_that_source_unreadable_and_leaves_nothing_of_it_behind(self):
        sonarr = _sonarr([_item(3), {**_item(4), "statistics": {"episodeFileCount": "many"}}])

        ledger = collect_requests(
            RequestSources(overseerr=SEERR, radarr=ARR, sonarr=ARR),
            [PERSON],
            seerr=_seerr([_request()]),
            radarr=_person_radarr([_item(8)]),
            sonarr=sonarr,
        )

        assert not ledger.complete and ledger.unreadable == {"Sonarr"}
        assert sorted((t.media_type, t.tmdb_id) for t in ledger.titles) == [(MediaType.MOVIE, 7), (MediaType.MOVIE, 8)]

    def test_null_tags_read_as_no_tags(self):
        radarr = _person_radarr([_item(3, tags=None), _item("x", tags=None), _item(8)])

        ledger = collect_requests(RequestSources(radarr=ARR), [PERSON], radarr=radarr, seerr=_seerr([]))

        assert ledger.complete and [t.tmdb_id for t in ledger.titles] == [8]

    def test_a_zero_tmdb_id_is_no_id(self):
        radarr = _person_radarr([_item(0, "No Id One"), _item(0, "No Id Two")])

        ledger = collect_requests(RequestSources(radarr=ARR), [PERSON], radarr=radarr, seerr=_seerr([]))

        assert ledger.titles == []
        assert [p.split(" carries")[0] for p in ledger.problems] == ["No Id One", "No Id Two"]
