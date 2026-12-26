"""The newest privacy reading is a run's or the half-hourly privacy sync's, whichever looked last."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from shortlist.engine.models import RunReport
from shortlist.server import notifications
from shortlist.server.db.models import Job, Run
from shortlist.server.services import jobs, notify

SARAH = {"555000100": {"username": "sarah", "found": [1, 2]}}
NOW = datetime.now(UTC)


def _run(session, *, ago: timedelta, unhideable: dict) -> None:
    session.add(Run(trigger="manual", status="ok", finished_at=NOW - ago, stats={"unhideable_rows": unhideable}))


def _sync(session, *, ago: timedelta, privacy: dict | None) -> Job:
    result = {} if privacy is None else {"privacy": {**privacy, "measured_at": (NOW - ago).isoformat()}}
    job = Job(kind="privacy.sync", status="done", finished_at=NOW - ago, result=result)
    session.add(job)
    session.flush()
    return job


def test_a_sync_that_found_an_exposure_raises_the_card_and_links_to_the_jobs(sessions):
    with sessions() as session:
        _run(session, ago=timedelta(hours=20), unhideable={})
        job = _sync(session, ago=timedelta(minutes=5), privacy={"unhideable_rows": SARAH})

        card = notifications._rows_we_cannot_hide(session)

        assert notifications.exposed_accounts(session) == {555000100}
        assert card["id"] == f"unhideable-rows-job-{job.id}"


def test_a_sync_that_found_nothing_clears_an_older_runs_finding(sessions):
    with sessions() as session:
        _run(session, ago=timedelta(hours=20), unhideable=SARAH)
        _sync(session, ago=timedelta(minutes=5), privacy={"unhideable_rows": {}})

        assert notifications._rows_we_cannot_hide(session) is None
        assert notifications.exposed_accounts(session) == set()


def test_a_run_newer_than_the_sync_wins(sessions):
    with sessions() as session:
        _sync(session, ago=timedelta(hours=1), privacy={"unhideable_rows": {}})
        _run(session, ago=timedelta(minutes=5), unhideable=SARAH)

        assert notifications.exposed_accounts(session) == {555000100}


@pytest.mark.parametrize("privacy", [None, {"filters_not_enforced": {}}], ids=["nothing", "another check"])
def test_a_sync_that_did_not_look_clears_nothing(sessions, privacy):
    with sessions() as session:
        _run(session, ago=timedelta(hours=20), unhideable=SARAH)
        _sync(session, ago=timedelta(minutes=5), privacy=privacy)

        assert notifications.exposed_accounts(session) == {555000100}


@pytest.mark.parametrize("dry_run", [True, False])
def test_only_a_real_sync_records_what_it_saw(monkeypatch, app_sessions, dry_run):
    report = RunReport(started_at=NOW, unhideable_measured=True, unhideable_rows={555000100: SARAH["555000100"]})
    monkeypatch.setattr(jobs, "_job_context", lambda state, payload: (None, dry_run))
    monkeypatch.setattr(jobs, "_merge_filters", lambda *a: report)
    monkeypatch.setattr(jobs, "_audit_hub_orderings", lambda *a, **k: None)

    result = jobs._HANDLERS["privacy.sync"](SimpleNamespace(sessions=app_sessions), {})

    if dry_run:
        assert "privacy" not in result
    else:
        assert result["privacy"]["unhideable_rows"] == {555000100: SARAH["555000100"]}
        assert "filters_not_enforced" not in result["privacy"], "the enforcement check did not measure"


def test_a_finished_sync_sends_the_exposure_webhook_without_waiting_for_a_run(monkeypatch, sessions):
    sent: list[str] = []
    monkeypatch.setattr(notify, "_queue", lambda _sessions, event, _item: sent.append(event))
    monkeypatch.setattr(notify, "_wanted", lambda _session, event: event == "privacy.exposure")
    with sessions() as session:
        job = Job(kind="privacy.sync", status="running")
        session.add(job)
        session.commit()
        job_id = job.id

    result = {"privacy": {"unhideable_rows": SARAH, "measured_at": NOW.isoformat()}}
    jobs._finish(sessions, job_id, result=result)

    assert sent == ["privacy.exposure"]
