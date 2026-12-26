"""The one step that sends a claimed title, shared by the owner's inbox and the assistant."""

import pytest

from shortlist.engine.clients.arr import RadarrClient
from shortlist.engine.models import RequestConfig
from shortlist.server.services.requests import send as request_send
from tests.unit.engine.requests.requests_support import RADARR

ENTRY = {
    "candidate_id": 7,
    "row_slug": "picked",
    "title": {
        "tmdb_id": 101,
        "title": "Made-up Film",
        "media_type": "movie",
        "year": 2001,
        "rating": 7.0,
        "vote_count": 100,
        "language": "en",
        "demand": 1,
        "tags": [],
    },
}


@pytest.fixture
def calls(monkeypatch) -> list:
    made: list = []

    def fail(*args, **kwargs):
        made.append(kwargs)
        raise TimeoutError("vendor said apikey=SECRETKEY")

    monkeypatch.setattr(request_send, "request_titles_by_row", fail)
    return made


def test_safe_mode_refuses_a_real_send_before_the_app_is_asked(calls, monkeypatch):
    monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")

    outcome = request_send.send_entry({}, None, ENTRY, dry_run=False, batch=None)

    assert calls == []
    assert outcome.status == "skipped_not_sent"


def test_a_failed_send_is_uncertain_and_repeats_none_of_the_apps_text(calls, monkeypatch):
    monkeypatch.delenv("SHORTLIST_DRY_RUN", raising=False)

    outcome = request_send.send_entry({}, None, ENTRY, dry_run=False, batch=None)

    assert calls == [{"dry_run": False, "batch": None}]
    assert outcome.status == "error"
    assert "uncertain" in outcome.detail and "SECRETKEY" not in outcome.detail


@pytest.mark.parametrize(
    ("dry_run", "expected"),
    [
        (True, "The preview failed; nothing was sent."),
        (False, "The acquisition outcome is uncertain; check the destination before retrying."),
    ],
)
def test_a_bug_inside_the_arr_client_says_uncertain_only_for_a_real_send(monkeypatch, dry_run, expected):
    monkeypatch.delenv("SHORTLIST_DRY_RUN", raising=False)

    def broken(self, *args, **kwargs):
        raise TypeError("unexpected apikey=SECRETKEY")

    monkeypatch.setattr(RadarrClient, "add_movie", broken)
    configs = {"picked": RequestConfig(enabled=True, radarr=RADARR)}

    outcome = request_send.send_entry(configs, None, ENTRY, dry_run=dry_run, batch=None)

    assert (outcome.status, outcome.detail) == ("error", expected)
