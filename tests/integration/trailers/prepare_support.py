"""A fake server whose media folder is a real one, the app state Row in Plex needs, and what tests do to both."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import MediaType
from shortlist.server.db.models import Collection, MissingPick, TrailerFile, User
from shortlist.server.db.session import make_session_factory
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.trailers import folder, prepare, setup
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.settings_store import SettingsStore
from tests.fakes.fake_plex import FakePlexState
from tests.integration.engine.engine_vs_fake_support import EngineConfig, clients, engine_ctx

FILMS, TV = 1, 2
FILM, SHOW = 555001, 555002
#: The media folder as Plex names it. Shortlist has it under `App.media`.
#: A path no test machine has: an empty library folder is matched to one of the same name on this one.
PLEX_MEDIA = "/plexmedia"
CLIPS = f"{PLEX_MEDIA}/{folder.NAME}"


@dataclass
class App:
    """The fake server, the media folder and the app state the job reads."""

    server: FakePlexState
    pms_url: str
    media: Path
    library_db: Path
    state: SimpleNamespace
    safe_mode: bool = False
    #: What Overseerr is set up as, if it is.
    seerr: object = None
    #: Seconds the job's clock moves at each look.
    tick: int = 10
    waited: list[float] = field(default_factory=list)

    @property
    def films(self) -> Path:
        return self.media / folder.NAME / "films"

    @property
    def tv(self) -> Path:
        return self.media / folder.NAME / "tv"

    def context(self, **kwargs):
        plex, plextv = clients(self.server, self.pms_url)
        with self.state.sessions() as session:
            plex.clip_keys, plex.clips_waiting = trailer_state.clip_keys(session), trailer_state.clips_waiting(session)
        ctx = engine_ctx(
            self.server,
            plex,
            plextv,
            EngineConfig(dry_run=self.safe_mode or kwargs.get("dry_run", False)),
            library_table=LibraryTable(self.library_db),
        )
        now = [0.0]

        def clock() -> float:
            now[0] += self.tick
            return now[0]

        ctx.clock, ctx.sleep = clock, self.waited.append
        return ctx

    def turn_on(
        self, libraries: dict[MediaType, str] | None = None, *, given: str = "", emails: bool = False
    ) -> list[dict]:
        chosen = {MediaType.MOVIE: str(FILMS), MediaType.SHOW: str(TV)} if libraries is None else libraries
        return setup.turn_on(self.state, self.context(), libraries=chosen, given=given, emails=emails, actor={})

    def turn_off(self) -> list[dict]:
        return setup.turn_off(self.state, actor={})

    def prepare(self) -> dict:
        return prepare.run_prepare(self.state)

    def set(self, key: str, value) -> None:
        with self.state.sessions() as session:
            SettingsStore(session, self.state.secrets).set(key, value)

    def get(self, key: str):
        with self.state.sessions() as session:
            return SettingsStore(session, self.state.secrets).get(key)

    def saved(self) -> dict:
        with self.state.sessions() as session:
            return trailer_state.read(session)

    def records(self) -> dict[int, TrailerFile]:
        with self.state.sessions() as session:
            return {r.tmdb_id: r for r in session.query(TrailerFile)}

    def user_id(self, name: str) -> int:
        with self.state.sessions() as session:
            return session.query(User.id).filter(User.username == name).scalar()

    def clips(self) -> list[str]:
        return sorted(p.name for p in self.media.rglob("*.mp4"))

    def folders(self, section_key: int) -> list[str]:
        return self.server.sections[section_key].locations

    def clip_item(self, tmdb_id: int):
        return self.server.item(self.records()[tmdb_id].rating_key)

    def arrives(self, section_key: int, title: str, tmdb_id: int) -> Path:
        """A real copy lands in a library folder and Plex scans the library."""
        show = self.server.sections[section_key].type == "show"
        name = f"{title} (2024) {{tmdb-{tmdb_id}}}"
        inside = f"{name}/Season 01/{title} - S01E01.mkv" if show else f"{name}/{title}.mkv"
        file = self.media / ("TV" if show else "Movies") / inside
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"the real thing")
        self.context().plex.scan_library(section_key)
        return file


def build_app(tmp_path: Path, engine, server: FakePlexState, pms_url: str) -> App:
    """Three shared people with a pool of one film and one show each, and a server with the row still off."""
    media = tmp_path / "media"
    for key, name in ((FILMS, "Movies"), (TV, "TV")):
        (media / name).mkdir(parents=True)
        server.sections[key].locations = [f"{PLEX_MEDIA}/{name}"]
    server.mounts = {PLEX_MEDIA: str(media)}
    state = SimpleNamespace(sessions=make_session_factory(engine), secrets=SecretBox(tmp_path))
    app = App(server, pms_url, media, tmp_path / "library.db", state)
    state.run_service = SimpleNamespace(
        build_context=app.context,
        build_plex_reader=lambda: clients(server, pms_url)[0],
        build_request_sources_only=lambda: (app.seerr, [], {}),
        build_requests_context=lambda: (None, TmdbClient("test-key")),
        embedder=None,
    )
    plextv = clients(server, pms_url)[1]
    with state.sessions() as session:
        SettingsStore(session, state.secrets).set("plex.token", server.owner_token)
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
            for tmdb_id, kind, title in ((FILM, "movie", "Far Away"), (SHOW, "show", "Long Gone")):
                add_missing(session, user.id, tmdb_id, kind, title)
        session.commit()
    return app


def add_missing(session, user_id: int, tmdb_id: int, media: str, title: str) -> None:
    session.add(
        MissingPick(
            user_id=user_id,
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


def trailer_rows(session) -> list[Collection]:
    return session.query(Collection).filter(Collection.trailer_row).all()
