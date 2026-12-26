"""A fake server with two trailer libraries backed by real folders, and what `trailers.prepare` needs of the app."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.library.table import LibraryTable
from shortlist.server.db.models import Collection, MissingPick, User
from shortlist.server.db.session import make_session_factory
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.trailers import prepare
from shortlist.server.settings_store import SettingsStore
from tests.fakes.fake_plex import FakePlexState
from tests.integration.engine.engine_vs_fake_support import EngineConfig, clients, engine_ctx

FILMS, TV = 3, 4
FILM, SHOW = 555001, 555002


@dataclass
class App:
    """The fake server, the trailer folders and the app state the job reads."""

    server: FakePlexState
    pms_url: str
    films: Path
    tv: Path
    library_db: Path
    state: SimpleNamespace
    safe_mode: bool = False

    def context(self, **kwargs):
        plex, plextv = clients(self.server, self.pms_url)
        with self.state.sessions() as session:
            from shortlist.server.services.trailers import state as trailer_state

            plex.trailer_library_keys = trailer_state.library_keys(session)
        ctx = engine_ctx(
            self.server,
            plex,
            plextv,
            EngineConfig(dry_run=self.safe_mode or kwargs.get("dry_run", False)),
            library_table=LibraryTable(self.library_db),
        )
        ticks = iter(range(0, 10_000, 30))
        ctx.clock, ctx.sleep = lambda: next(ticks), lambda _seconds: None
        return ctx

    def prepare(self) -> dict:
        return prepare.run_prepare(self.state)

    def set(self, key: str, value) -> None:
        with self.state.sessions() as session:
            SettingsStore(session, self.state.secrets).set(key, value)

    def user_id(self, name: str) -> int:
        with self.state.sessions() as session:
            return session.query(User.id).filter(User.username == name).scalar()

    def clips(self) -> list[str]:
        return sorted(p.name for root in (self.films, self.tv) for p in root.rglob("*.mp4"))


def build_app(tmp_path: Path, engine, server: FakePlexState, pms_url: str) -> App:
    """Three shared people with a pool of one film and one show each, and one trailer row."""
    films, tv = tmp_path / "films", tmp_path / "tv"
    films.mkdir()
    tv.mkdir()
    for key, kind, title, location, disk in (
        (FILMS, "movie", "Trailers", "/data/trailers", films),
        (TV, "show", "TV trailers", "/data/tv-trailers", tv),
    ):
        section = server.add_section(key, kind, title)
        section.locations, section.disk = [location], str(disk)
    state = SimpleNamespace(sessions=make_session_factory(engine), secrets=SecretBox(tmp_path))
    app = App(server, pms_url, films, tv, tmp_path / "library.db", state)
    state.run_service = SimpleNamespace(
        build_context=app.context,
        build_request_sources_only=lambda: (None, [], {}),
        build_requests_context=lambda: (None, TmdbClient("test-key")),
    )
    plextv = clients(server, pms_url)[1]
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        for key, value in {
            "plex.token": server.owner_token,
            "requests.enabled": True,
            "requests.watchlist_mode": "wait",
            "trailers.movie_path": str(films),
            "trailers.movie_plex_path": "/data/trailers",
            "trailers.show_path": str(tv),
            "trailers.show_plex_path": "/data/tv-trailers",
        }.items():
            store.set(key, value)
        session.add(Collection(slug="trailers", name="Trailers", size=15, trailer_row=True, media="both"))
        for account in sorted(plextv.list_users(), key=lambda u: u.id):
            if account.restriction_profile:
                continue
            user = User(
                plex_account_id=account.id,
                username=account.username,
                slug=account.username,
                user_type="shared",
                enabled=True,
            )
            session.add(user)
            session.flush()
            for tmdb_id, media, title in ((FILM, "movie", "Far Away"), (SHOW, "show", "Long Gone")):
                session.add(
                    MissingPick(
                        user_id=user.id,
                        tmdb_id=tmdb_id,
                        media=media,
                        title=title,
                        year=2024,
                        rating=8.0,
                        votes=1000,
                        score=1.0,
                        seen_at=datetime.now(UTC),
                    )
                )
        session.commit()
    return app
