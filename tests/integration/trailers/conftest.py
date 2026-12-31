"""The `app` the trailer tests share: Row in Plex set up and turned on."""

from __future__ import annotations

import pytest

from shortlist.server.db.session import make_engine, run_migrations
from shortlist.server.services.trailers import folder
from tests.db_helpers import disposing_engine
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes
from tests.integration.trailers.prepare_support import build_app


@pytest.fixture
def server_app(tmp_path, fakes, monkeypatch):
    """The server and Shortlist, with the row still off."""
    state, pms_url, _ = fakes
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        built = build_app(tmp_path, engine, state, pms_url)
        monkeypatch.setattr(folder, "mounted", lambda: [str(built.media)])
        yield built


@pytest.fixture
def app(server_app):
    server_app.turn_on()
    server_app.waited.clear()
    return server_app
