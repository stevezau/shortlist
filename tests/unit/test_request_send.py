"""The one step that sends a claimed title, shared by the owner's inbox and the assistant."""

import pytest

from shortlist.server.services import request_send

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
