"""Schedules that name only dates no year has. The page answers the same list (`web/src/test/lib/cron.test.ts`)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from shortlist.server.scheduler import crontab_trigger, never_runs

CASES = json.loads((Path(__file__).parents[3] / "web/src/test/lib/schedules-never-run.json").read_text())


@pytest.mark.parametrize(("cron", "never"), [(c, kind == "never") for kind, crons in CASES.items() for c in crons])
def test_a_schedule_never_runs_only_when_its_day_is_in_none_of_its_months(cron: str, never: bool):
    crontab_trigger(cron)  # each is a schedule the scheduler takes

    assert never_runs(cron) is never
