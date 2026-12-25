"""The import bans in `shortlist/server/ruff.toml` cover what they are meant to."""

import tomllib
from pathlib import Path

SERVER = Path(__file__).resolve().parents[2] / "shortlist" / "server"


def test_every_router_is_on_the_banned_import_list():
    banned = tomllib.loads((SERVER / "ruff.toml").read_text())["lint"]["flake8-tidy-imports"]["banned-api"]

    routers = {
        f"shortlist.server.api.{path.stem}"
        for path in (SERVER / "api").glob("*.py")
        if "APIRouter(" in path.read_text()
    }

    assert routers
    assert routers - set(banned) == set()
