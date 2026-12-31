"""Send now twice at once, and a custom schedule that would email more than once a week, through every way in."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi import HTTPException

from shortlist.server.db.models import Job
from shortlist.server.services.email import recipients, sender
from shortlist.server.services.settings.mutations import prepare_settings_in_session
from shortlist.server.settings_store import SettingsStore

REFUSED = "email.send_cron: An email goes once a week at most. Choose one day a week, or dates 7 days or more apart."


def save(client, **body):
    return client.put("/api/settings", json=body)


def held(client, key: str):
    with client.app.state.sessions() as session:
        return SettingsStore(session, client.app.state.secrets).get(key)


def put_in_place(client, **values) -> None:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        for key, value in values.items():
            store.set(key.replace("_", ".", 1), value)


def test_two_sends_pressed_at_once_queue_one(client, monkeypatch):
    uid = next(u["id"] for u in client.get("/api/users").json() if u["username"] == "sarah")
    monkeypatch.setattr(sender.EmailConfig, "connected_as", "films@example.org")
    monkeypatch.setattr("shortlist.server.services.jobs.drain_in_background", lambda *args: None)
    together = threading.Barrier(2, timeout=20)
    real = recipients.people

    def people(session):
        found = real(session)
        together.wait()
        return found

    monkeypatch.setattr(recipients, "people", people)

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda _: client.post("/api/email/send", json={"user_ids": [uid]}), range(2)))

    assert sorted(answer.status_code for answer in answers) == [202, 409]
    refused = next(answer for answer in answers if answer.status_code == 409)
    assert refused.json()["detail"] == "An email is being sent already. Try again when it has finished."
    with client.app.state.sessions() as session:
        assert session.query(Job).filter_by(kind="email.send").count() == 1


@pytest.mark.parametrize(
    "cron",
    ["0 6 * * *", "0 6 * * 1,4", "0 6 * * 1-5", "0 6,18 * * 1", "*/5 6 * * 1", "0 6 1,3 * *", "0 6 1,29 * *",
     "0 6 1 * 1"],
)  # fmt: skip
def test_a_custom_schedule_more_than_weekly_is_refused_by_the_settings_page(client, cron):
    answer = save(client, values={"email.when": "custom", "email.send_cron": cron})

    assert answer.status_code == 422 and answer.json()["detail"] == REFUSED
    assert held(client, "email.when") == "weekly"


@pytest.mark.parametrize("cron", ["0 6 * * 1", "30 7 * * fri", "0 6 1 * *", "0 6 1,8,15,22 * *", "0 6 15 3 *"])
def test_a_weekly_or_rarer_custom_schedule_is_saved(client, cron):
    answer = save(client, values={"email.when": "custom", "email.send_cron": cron})

    assert answer.status_code == 200, answer.text


def test_the_jobs_page_cannot_give_a_custom_email_a_daily_time(client):
    put_in_place(client, email_when="custom", email_send_cron="0 6 * * 1")

    answer = save(client, values={"email.send_cron": "0 6 * * *"})

    assert answer.status_code == 422 and answer.json()["detail"] == REFUSED


def test_choosing_custom_is_judged_with_the_time_already_saved(client):
    put_in_place(client, email_send_cron="0 6 * * *")

    answer = save(client, values={"email.when": "custom"})

    assert answer.status_code == 422 and answer.json()["detail"] == REFUSED


def test_resetting_a_custom_time_goes_back_to_a_daily_one_so_it_is_refused(client):
    put_in_place(client, email_when="custom", email_send_cron="0 6 * * 1")

    answer = save(client, values={}, resets=["email.send_cron"])

    assert answer.status_code == 422 and answer.json()["detail"] == REFUSED


def test_a_daily_time_is_fine_while_the_day_is_chosen_by_the_week(client):
    assert save(client, values={"email.send_cron": "0 9 * * *"}).status_code == 200


def test_saved_values_sent_back_still_save(client):
    put_in_place(client, email_when="custom", email_send_cron="0 6 * * *")

    answer = save(client, values={"email.when": "custom", "email.send_cron": "0 6 * * *"})

    assert answer.status_code == 200, answer.text


def test_an_assistant_cannot_give_a_custom_email_a_daily_time(client):
    put_in_place(client, email_when="custom", email_send_cron="0 6 * * 1")

    with client.app.state.sessions() as session, pytest.raises(HTTPException) as refused:
        prepare_settings_in_session(session, client.app.state.secrets, {"email.send_cron": "0 6 * * *"})

    assert refused.value.detail == REFUSED


def test_the_jobs_api_does_not_send_to_chosen_people(client):
    answer = client.post("/api/system/jobs", json={"kind": "email.send", "payload": {"send": "x", "user_ids": [1]}})

    assert answer.status_code == 422 and "/api/email/send" in answer.json()["detail"]
    with client.app.state.sessions() as session:
        assert session.query(Job).filter_by(kind="email.send").count() == 0
