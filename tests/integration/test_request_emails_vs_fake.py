"""Who hears that a title they asked for arrived, with what each account may see read from the fake Plex and plex.tv."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from shortlist.engine.library.reader import refresh_library
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import EngineConfig
from shortlist.server.db.models import Server, User, WatchlistTitle
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services.email import news, transport
from shortlist.server.services.requests import arrivals
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import disposing_engine
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import clients, engine_ctx
from tests.integration.engine.engine_vs_fake_support import fakes as fakes
from tests.unit.server.services.email.email_support import Mail, fake_smtp

FILM = 102


def test_only_people_who_can_see_the_film_are_told(fakes, tmp_path, monkeypatch):
    monkeypatch.delenv("SHORTLIST_DRY_RUN", raising=False)
    state, pms_url, _ = fakes
    film = state.movies[FILM]
    film.file, film.labels = "/media/films/A Film/A Film.mkv", ["Adult"]
    sarah, hidden, unshared = (user for user in state.users.values() if not user.restriction_profile)
    hidden.filters["filterMovies"] = "label!=Adult"
    unshared.shared_sections = {2}

    plex, plextv = clients(state, pms_url)
    table, mail = LibraryTable(tmp_path / "library.db"), Mail()
    refresh_library(table, plex, plex.sections())
    monkeypatch.setattr(transport.smtplib, "SMTP", fake_smtp(mail))
    service = SimpleNamespace(
        build_context=lambda **_: engine_ctx(state, plex, plextv, EngineConfig(), library_table=table),
        build_plex_reader=lambda: plex,
        build_tmdb_only=lambda: None,
        build_mdblist_only=lambda: None,
        library_table=table,
    )
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        sessions, secrets = make_session_factory(engine), SecretBox(tmp_path)
        with sessions() as session:
            store = SettingsStore(session, secrets)
            session.add(Server(machine_id="abc", url=pms_url))
            for key, value in {
                "plex.token": state.owner_token,
                "email.server": "127.0.0.1",
                "email.from_address": "films@example.org",
                "email.on_ready": True,
            }.items():
                store.set(key, value)
            for person in (sarah, hidden, unshared):
                user = User(plex_account_id=person.id, username=person.username, slug=person.username, enabled=True)
                user.user_type = "shared"
                session.add(user)
                session.flush()
                title = {"tmdb_id": film.tmdb_id, "media": "movie", "title": film.title}
                session.add(WatchlistTitle(user_id=user.id, arrival=arrivals.AWAITED, **title))
            session.commit()
        app = SimpleNamespace(
            sessions=sessions, secrets=secrets, run_service=service, client_id="x", config_dir=tmp_path, base_path=""
        )
        app.session_secret = "a-signing-secret"

        arrivals.note(app)
        result = news.run_news(app)

        assert result["detail"] == "Told 1 person a title is ready to watch"
        assert [(m["To"], m["Subject"]) for m in mail.sent] == [
            (f"{sarah.username}@example.com", f"{film.title} is ready to watch")
        ]
        with sessions() as session:
            assert {row.arrival for row in session.query(WatchlistTitle)} == {arrivals.DONE}
            told = [row for row in session.query(WatchlistTitle) if row.arrived_told_at is not None]
            assert len(told) == 1 and told[0].arrived_told_at <= datetime.now(UTC)
