"""The `app` the trailer tests share: the Titles to ask for row set up and turned on."""

from __future__ import annotations

import pytest

from shortlist.server.db.models import Job, MissingPick, User
from shortlist.server.db.session import make_engine, run_migrations
from shortlist.server.services.trailers import ask_ai, folder
from tests.db_helpers import disposing_engine
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes
from tests.integration.trailers.ask_ai_support import BY_SCORE, FakeAI, want
from tests.integration.trailers.prepare_support import build_app, trailer_rows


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


@pytest.fixture
def ai(monkeypatch) -> FakeAI:
    fake = FakeAI()

    def saved(*_args, within_s, **_how):
        fake.within_s = within_s
        return fake

    monkeypatch.setattr(ask_ai, "saved_curator", saved)
    return fake


@pytest.fixture
def people(app) -> list[int]:
    """Everyone's id. Each wants the same six films, and their row holds two."""
    app.set("recommendations.recency", 0.0)
    with app.state.sessions() as session:
        session.query(MissingPick).delete()
        session.query(Job).delete()
        everyone = [user_id for (user_id,) in session.query(User.id).order_by(User.id)]
        for user_id in everyone:
            for place, tmdb_id in enumerate(BY_SCORE):
                want(session, user_id, tmdb_id, score=20.0 - place)
        [row] = trailer_rows(session)
        row.size = 2
        session.commit()
    return everyone
