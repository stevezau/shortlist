"""0132 clears a copied watch date only where the account has provably watched the title again since the copy."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from tests.migration_helpers import alembic_config, db_file, run_migrations, upgrade_to

_SOURCE = "2024-01-01 20:00:00.000000"
_COPY = "2026-06-01 10:00:00.000000"
#: What the copy's own scrobble left in Plex's date.
_COPIED = "2026-06-01 09:59:00.000000"
_LATER = "2026-07-15 21:00:00.000000"


def _insert(con: sqlite3.Connection, table: str, **values: object) -> None:
    columns = ", ".join(values)
    con.execute(f"INSERT INTO {table} ({columns}) VALUES ({', '.join('?' * len(values))})", list(values.values()))


def _user(con: sqlite3.Connection, user_id: int) -> None:
    name = f"person{user_id}"
    _insert(
        con,
        "users",
        id=user_id,
        plex_account_id=user_id + 100,
        username=name,
        slug=name,
        avatar_url="",
        user_type="managed",
        enabled=1,
        cold_start=0,
        label=f"shortlist_{name}",
        request_tag="",
        prefs="{}",
    )


def _title(con: sqlite3.Connection, user_id: int, key: int, viewed_at: str, source: str | None) -> None:
    _insert(
        con,
        "watched_titles",
        user_id=user_id,
        section_key="1",
        rating_key=key,
        media_type="movie",
        title=f"Film {key}",
        watch_count=1,
        viewed_at=viewed_at,
        source_viewed_at=source,
        updated_at=viewed_at,
    )


def _copied_event(con: sqlite3.Connection, user_id: int) -> None:
    _insert(
        con,
        "watch_events",
        plex_account_id=user_id + 100,
        rating_key=1,
        media_type="movie",
        viewed_at=_SOURCE,
        source="transfer",
        history_key=f"transfer:{user_id + 100}:1",
        created_at=_COPY,
    )


def _snapshot(con: sqlite3.Connection, user_id: int, restored_at: str | None = None) -> None:
    taken = _COPY if restored_at is None else _SOURCE
    _insert(con, "watch_state_snapshots", user_id=user_id, taken_at=taken, restored_at=restored_at, state="[]")


def _audit(con: sqlite3.Connection, user_id: int, scope: str = "watching_account.transfer", **message) -> None:
    body = json.dumps({"to_user_id": user_id, **message})
    _insert(con, "events", ts=_COPY, level="info", scope=scope, message=body)


def _restored(con: sqlite3.Connection, user_id: int) -> None:
    _snapshot(con, user_id, restored_at=_COPY)


def _upgraded(config_dir: Path, seed) -> dict[tuple[int, int], str | None]:
    upgrade_to(alembic_config(config_dir), "0131")
    with closing(sqlite3.connect(db_file(config_dir))) as con:
        seed(con)
        con.commit()
    run_migrations(config_dir)
    with closing(sqlite3.connect(db_file(config_dir))) as con:
        rows = con.execute("SELECT user_id, rating_key, source_viewed_at FROM watched_titles").fetchall()
    return {(user_id, key): source for user_id, key, source in rows}


@pytest.mark.parametrize(
    "evidence",
    [
        _copied_event,
        _snapshot,
        _restored,
        _audit,
        lambda con, user_id: _audit(con, user_id, "watching_account.undo", dry_run=False),
    ],
    ids=["copied-play-event", "snapshot-taken", "snapshot-restored", "copy-audit", "undo-audit"],
)
def test_only_a_title_watched_again_after_the_copy_loses_the_copied_date(tmp_path: Path, evidence):
    def seed(con):
        _user(con, 1)
        evidence(con, 1)
        _title(con, 1, 1, _LATER, _SOURCE)
        _title(con, 1, 2, _COPIED, _SOURCE)
        # A long copy, or one retried the same day: not clearly later than what is on record.
        _title(con, 1, 3, "2026-06-01 18:00:00.000000", _SOURCE)
        # Copied without telling Plex (versions 1.2 to 1.7), so both dates are the source's.
        _title(con, 1, 4, _SOURCE, _SOURCE)
        _title(con, 1, 5, _LATER, None)

    assert _upgraded(tmp_path, seed) == {(1, 1): None, (1, 2): _SOURCE, (1, 3): _SOURCE, (1, 4): _SOURCE, (1, 5): None}


def test_the_latest_write_is_the_one_that_counts(tmp_path: Path):
    """A second copy re-scrobbles, so a date from before it is not the person's own watching."""

    def seed(con):
        _user(con, 1)
        _copied_event(con, 1)
        _insert(con, "watch_state_snapshots", user_id=1, taken_at=_LATER, state="[]")
        _title(con, 1, 1, _LATER, _SOURCE)

    assert _upgraded(tmp_path, seed) == {(1, 1): _SOURCE}


def test_an_account_with_no_record_of_its_copy_is_left_alone(tmp_path: Path):
    """Another account's records and a preview's audit row say nothing about when this one was written."""

    def seed(con):
        _user(con, 1)
        _user(con, 2)
        _snapshot(con, 2)
        _audit(con, 1, dry_run=True)
        _title(con, 1, 1, _LATER, _SOURCE)

    assert _upgraded(tmp_path, seed) == {(1, 1): _SOURCE}
