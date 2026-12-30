"""When the schedule will next send an email."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

import pytest

from shortlist.server.scheduler import crontab_trigger
from shortlist.server.services.email import sender
from shortlist.server.settings_store import DEFAULTS

#: A Thursday. The default `email.day` is Friday.
NOW = datetime(2026, 12, 24, 12, 0)
DAILY = "0 7 * * *"


def config(**chosen) -> sender.EmailConfig:
    saved = sender.read_config(DEFAULTS.get, signed_in=False)
    return replace(saved, **{"enabled": True, "ready_count": 3, **chosen})


def when(cfg, last_on=None, wanted=(1,), cron=DAILY, now=NOW):
    trigger = crontab_trigger(cron) if cron else None
    return sender.next_send(cfg, last_on or {}, wanted, trigger, now)


#: The Friday after its run has gone by.
FRIDAY_NOON = datetime(2026, 12, 25, 12, 0)


@pytest.mark.parametrize(
    ("chosen", "last_on", "cron", "now", "expected"),
    [
        ({}, {}, DAILY, NOW, datetime(2026, 12, 25, 7, 0)),
        ({}, {}, DAILY, FRIDAY_NOON, datetime(2027, 1, 1, 7, 0)),
        ({"when": "fortnightly"}, {1: date(2026, 12, 18)}, DAILY, NOW, datetime(2027, 1, 1, 7, 0)),
        ({"when": "monthly"}, {}, DAILY, NOW, datetime(2027, 1, 1, 7, 0)),
        ({"when": "custom", "send_cron": "30 19 * * 2"}, {}, "30 19 * * 2", NOW, datetime(2026, 12, 29, 19, 30)),
    ],
    ids=["weekly", "weekly-after-todays", "fortnightly-just-sent", "monthly", "custom"],
)
def test_it_is_the_first_time_the_job_fires_on_a_day_the_email_is_due(chosen, last_on, cron, now, expected):
    assert when(config(**chosen), last_on, cron=cron, now=now) == expected


def test_somebody_who_was_not_tried_lately_brings_it_forward():
    last_on = {1: date(2026, 12, 18)}

    assert when(config(when="fortnightly"), last_on, wanted=(1, 2)) == datetime(2026, 12, 25, 7, 0)


@pytest.mark.parametrize(
    ("chosen", "wanted", "cron"),
    [
        ({"enabled": False}, (1,), DAILY),
        ({}, (), DAILY),
        ({}, (1,), ""),
        ({"ready_count": 0, "count": 0}, (1,), DAILY),
        ({"when": "custom", "send_cron": ""}, (1,), DAILY),
        # The job runs on Mondays only, and the email is for Fridays.
        ({}, (1,), "0 7 * * 1"),
    ],
    ids=["off", "nobody", "unscheduled", "no-titles", "custom-without-a-schedule", "never-on-the-day"],
)
def test_there_is_none_when_nothing_would_be_sent(chosen, wanted, cron):
    assert when(config(**chosen), wanted=wanted, cron=cron) is None
