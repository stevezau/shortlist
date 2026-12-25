"""0131 ticks `run.partial` on a saved webhook list that has `run.failed`, which used to cover those runs."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from tests.migration_helpers import alembic_config, db_file, run_migrations, upgrade_to, write_setting

_KEY = "notify.webhook.events"


def _stored(config_dir: Path) -> str | None:
    with closing(sqlite3.connect(db_file(config_dir))) as con:
        row = con.execute("SELECT value FROM settings WHERE key = ?", (_KEY,)).fetchone()
    return row[0] if row else None


@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        (["run.failed"], '{"v": ["run.partial", "run.failed"]}'),
        (
            ["run.started", "run.failed", "privacy.exposure"],
            '{"v": ["run.started", "run.partial", "run.failed", "privacy.exposure"]}',
        ),
        (["run.failed", "run.partial"], '{"v": ["run.failed", "run.partial"]}'),
        (["run.finished"], '{"v": ["run.finished"]}'),
        ([], '{"v": []}'),
        (None, '{"v": null}'),
    ],
)
def test_a_saved_list_gains_the_alert_only_where_it_had_run_failed(tmp_path: Path, saved, expected):
    upgrade_to(alembic_config(tmp_path), "0130")
    write_setting(tmp_path, _KEY, saved)

    run_migrations(tmp_path)

    assert _stored(tmp_path) == expected


@pytest.mark.parametrize("raw", ["run.failed", '["run.failed"]', '{"v": "run.failed"}', None])
def test_a_missing_or_unreadable_value_is_left_alone(tmp_path: Path, raw):
    upgrade_to(alembic_config(tmp_path), "0130")
    if raw is not None:
        write_setting(tmp_path, _KEY, [])
        with closing(sqlite3.connect(db_file(tmp_path))) as con:
            con.execute("UPDATE settings SET value = ? WHERE key = ?", (raw, _KEY))
            con.commit()

    run_migrations(tmp_path)

    assert _stored(tmp_path) == raw
