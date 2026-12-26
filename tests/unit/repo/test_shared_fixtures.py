"""The shared fixtures in tests/conftest.py stand in for the real objects."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.server.settings_store import ENV_SEEDS

_REPO_ROOT = Path(__file__).resolve().parents[3]


def test_mock_plex_has_every_field_the_constructor_sets(mock_plex) -> None:
    with patch("shortlist.engine.clients.plex_pms.PlexServer"):
        real = PlexClient("http://pms:32400", "token")

    assert vars(mock_plex).keys() == vars(real).keys()


def test_the_app_settings_in_the_callers_shell_do_not_reach_a_test(tmp_path) -> None:
    """A developer's PLEX_TOKEN would be seeded into every test app, and SHORTLIST_DRY_RUN would make
    every run a test starts a dry run."""
    names = [*ENV_SEEDS, "APP_BASE_PATH", "SHORTLIST_CONFIG", "SHORTLIST_DRY_RUN", "SHORTLIST_MCP_URL"]
    env = {key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")}
    env.update(dict.fromkeys(names, "from-the-shell"), PYTHONPATH=str(_REPO_ROOT))
    code = f"import os, tests.conftest; print([n for n in {names!r} if n in os.environ])"

    result = subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60, check=True
    )

    assert result.stdout.strip() == "[]"
