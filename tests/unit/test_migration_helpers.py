"""`upgrade_to` refuses a database it cannot take to the revision asked for."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.migration_helpers import alembic_config, columns, run_migrations, upgrade_to

pytestmark = pytest.mark.real_migrations


def test_asking_for_a_revision_the_database_is_already_past_fails(tmp_path: Path):
    run_migrations(tmp_path)

    with pytest.raises(AssertionError, match="already past 0099"):
        upgrade_to(alembic_config(tmp_path), "0099")


def test_an_older_database_is_upgraded_and_asking_again_changes_nothing(tmp_path: Path):
    upgrade_to(alembic_config(tmp_path), "0098")

    upgrade_to(alembic_config(tmp_path), "0099")
    upgrade_to(alembic_config(tmp_path), "0099")

    assert "theme_mode" in columns(tmp_path, "collections")
