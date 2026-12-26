"""The import bans in `shortlist/server/ruff.toml` cover what they are meant to."""

import re
import tomllib
from pathlib import Path

SERVER = Path(__file__).resolve().parents[3] / "shortlist" / "server"


def test_every_router_is_on_the_banned_import_list():
    banned = tomllib.loads((SERVER / "ruff.toml").read_text())["lint"]["flake8-tidy-imports"]["banned-api"]

    routers = {
        f"shortlist.server.api.{path.stem}"
        for path in (SERVER / "api").glob("*.py")
        if "APIRouter(" in path.read_text()
    }

    assert routers
    assert routers - set(banned) == set()


IMPORTS_API = re.compile(r"^\s*(from|import) shortlist\.server\.api\b", re.MULTILINE)


def test_only_the_app_factory_and_the_routers_import_from_api():
    """What the core and the assistant share with a router lives in `services/`, so a route change cannot break
    an assistant tool."""
    importers = [
        str(path.relative_to(SERVER))
        for path in SERVER.rglob("*.py")
        if path.relative_to(SERVER).parts[0] not in {"api", "main.py"} and IMPORTS_API.search(path.read_text())
    ]

    assert importers == []
