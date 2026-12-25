"""Fixtures shared by the unit tests. A test that needs the database a real boot builds, seeded rows included, takes
`seeded_sessions` or `seeded_session`."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.context import EngineContext
from shortlist.engine.models import EngineConfig
from shortlist.server.assistant.changes import ChangeService
from shortlist.server.assistant.request_adapter import RequestAdapter
from shortlist.server.assistant.setup_adapter import SetupAdapter
from shortlist.server.assistant_auth import Capability, GrantConstraints, GrantPreset
from shortlist.server.assistant_auth.credentials import CredentialHasher
from shortlist.server.assistant_auth.repository import AssistantAuthRepository
from shortlist.server.db.models import Collection, Server, User
from shortlist.server.db.session import (
    make_engine,
    make_session_factory,
    run_migrations,
)
from shortlist.server.services import jobs
from shortlist.server.services.run_service import RunService
from shortlist.server.services.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore
from tests.conftest import make_watched
from tests.db_helpers import app_memory_sessions, create_schema, disposing_engine, memory_sessions
from tests.engine_context import engine_context
from tests.unit.assistant_fixtures import candidate
from tests.unit.delivery_support import _section


@pytest.fixture
def isolate_handlers() -> Iterator[None]:
    """A test registers its own job handlers without leaking them into the next."""
    original = dict(jobs._HANDLERS)
    yield
    jobs._HANDLERS.clear()
    jobs._HANDLERS.update(original)


@pytest.fixture
def sessions() -> Iterator[sessionmaker]:
    """A session factory over an empty in-memory database with the full schema."""
    with memory_sessions() as factory:
        yield factory


@pytest.fixture
def session(sessions: sessionmaker) -> Iterator[Session]:
    """One open session from `sessions`."""
    with sessions() as open_session:
        yield open_session


@pytest.fixture
def threaded_sessions(tmp_path: Path) -> Iterator[sessionmaker]:
    """`sessions` for code that touches the database from a worker thread: a database file, so each thread gets
    its own connection.

    In memory, a second thread gets either its own empty database or, through `StaticPool`, the same connection,
    where one thread's session closing rolls back the other thread's write in flight.
    """
    url = f"sqlite:///{tmp_path / 'threaded.db'}"
    with disposing_engine(create_engine(url, connect_args={"check_same_thread": False})) as engine:
        create_schema(engine)
        yield sessionmaker(engine)


@pytest.fixture
def app_sessions() -> Iterator[sessionmaker]:
    """In-memory sessions on a connection set up as the app sets up its own (`app_memory_sessions`)."""
    with app_memory_sessions() as factory:
        yield factory


@pytest.fixture
def seeded_sessions(tmp_path: Path) -> Iterator[sessionmaker]:
    """The app's session factory over a migrated database file in `tmp_path`, with the rows a first boot seeds."""
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        yield make_session_factory(engine)


@pytest.fixture
def seeded_session(seeded_sessions: sessionmaker) -> Iterator[Session]:
    """One open session from `seeded_sessions`."""
    with seeded_sessions() as session:
        yield session


@pytest.fixture
def secrets(tmp_path: Path) -> SecretBox:
    return SecretBox(tmp_path)


@pytest.fixture
def state(seeded_sessions: sessionmaker, secrets: SecretBox) -> SimpleNamespace:
    """The little of app.state a queued job needs: a database and a SecretBox, and no run service."""
    return SimpleNamespace(sessions=seeded_sessions, secrets=secrets, run_service=None)


@pytest.fixture
def ctx(engine_config: EngineConfig, mock_plextv, mock_tmdb, mock_curator) -> EngineContext:
    """A mocked server with one Movies library holding a watched film and two candidates. A test file that
    needs a different server defines its own ``ctx``."""
    movie_section = MagicMock()
    movie_section.type = "movie"
    movie_section.title = "Movies"  # fills {library_name} in the default row title
    ctx = engine_context(
        engine_config,
        mock_plextv,
        mock_tmdb,
        mock_curator,
        sections=[movie_section],
        # watched item 900 (ratingKey 999) + candidates 10 and 20.
        library_index={900: 999, 10: 1010, 20: 1020},
    )
    # `extra` is the constant `shortlist` label, which now rides along in the SAME write on a
    # newly created row (one PUT instead of two).
    ctx.plex.stored_label.side_effect = lambda collection, label, *, extra=None, required=(): label.replace(
        "shortlist", "Shortlist", 1
    )
    ctx.history_source.fetch.return_value = [make_watched("Fargo", days_ago=i, rating_key=999) for i in range(1, 5)]
    # (item, affinity) pairs — see TmdbClient.suggestions. Affinity is not exercised here, so both sit at
    # the neutral top-of-list 1.0.
    mock_tmdb.suggestions.return_value = [
        ({"id": 10, "title": "Candidate Ten", "genre_ids": [], "vote_average": 8.0}, 1.0),
        ({"id": 20, "title": "Candidate Twenty", "genre_ids": [], "vote_average": 7.0}, 1.0),
    ]
    mock_tmdb.genre_names.return_value = {}
    return ctx


@pytest.fixture
def movies() -> MagicMock:
    return _section("Movies", "movie", 1)


@pytest.fixture
def shows() -> MagicMock:
    return _section("TV Shows", "show", 2)


@pytest.fixture
def request_env(tmp_path):
    with disposing_engine(create_engine(f"sqlite:///{tmp_path / 'requests.db'}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        state = SimpleNamespace(sessions=sessions, secrets=SecretBox(tmp_path))
        state.run_service = SimpleNamespace(
            build_requests_context=lambda: pytest.fail("separate context during planning")
        )
        with sessions() as session:
            session.add(Server(machine_id="requests", url="http://unused.invalid", owner_account_id=42))
            session.add(User(id=1, slug="sarah", username="sarah", plex_account_id=10))
            session.add(Collection(id=1, slug="movies", name="Movies", library_keys=["1"]))
            item = candidate()
            item.row_slug = "movies"
            session.add(item)
            store = SettingsStore(session, state.secrets)
            for key, value in {
                "requests.enabled": True,
                "requests.target": "arr",
                "requests.radarr.url": "http://radarr.test",
                "requests.radarr.apikey": "private-request-key",
                "requests.radarr.quality_profile_id": 7,
                "requests.radarr.root_folder": "/movies",
                "requests.tag": "shortlist",
                "tmdb.apikey": "private-metadata-key",
            }.items():
                store.set_in_transaction(key, value)
            session.commit()
        repository = AssistantAuthRepository(sessions, CredentialHasher(b"request-test-key-0000000000000000"))
        principal = repository.create_grant(
            owner_account_id=42,
            client_id="requests-test",
            name="Requests test",
            preset=GrantPreset.OWNER_AUTOMATION,
            capabilities={
                Capability.CHANGES_PREPARE,
                Capability.REQUESTS_READ,
                Capability.REQUESTS_MANAGE,
                Capability.REQUESTS_SEND,
            },
            constraints=GrantConstraints(
                row_ids=frozenset({1}),
                person_ids=frozenset({1}),
                library_keys=frozenset({"1"}),
                destination_ids=frozenset({"radarr", "http://radarr.test"}),
                max_batch_size=25,
            ),
        )
        state.assistant_auth = SimpleNamespace(repository=repository)
        adapter = RequestAdapter(state)
        service = ChangeService(sessions, {"requests": adapter})
        yield SimpleNamespace(state=state, adapter=adapter, service=service, principal=principal, repository=repository)


@pytest.fixture
def run_env(tmp_path):
    with disposing_engine(create_engine(f"sqlite:///{tmp_path / 'runs.db'}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        with sessions() as session:
            session.add(User(id=1, plex_account_id=11, slug="alice", username="alice", enabled=True))
            session.add(User(id=2, plex_account_id=22, slug="bob", username="bob", enabled=True))
            session.add(Collection(id=1, slug="row-one", name="Picked", library_keys=["1"]))
            session.commit()
        state = SimpleNamespace(sessions=sessions, secrets=SecretBox(tmp_path), assistant_auth=object())
        state.run_service = RunService(sessions, SimpleNamespace(publish=lambda *a: None), state.secrets)
        state.run_service.state = state
        yield state


@pytest.fixture
def setup_env(tmp_path):
    with disposing_engine(create_engine(f"sqlite:///{tmp_path / 'setup.db'}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        with sessions() as session:
            session.add(Server(machine_id="setup", url="http://unused.invalid", owner_account_id=42))
            session.add(User(id=1, username="recipient", slug="recipient", plex_account_id=1))
            session.commit()
        repository = AssistantAuthRepository(sessions, CredentialHasher(b"setup-transaction-key-00000000000"))
        principal = repository.create_grant(
            owner_account_id=42,
            client_id="setup-test",
            name="Setup test",
            preset=GrantPreset.OWNER_AUTOMATION,
            constraints=GrantConstraints(person_ids=frozenset({1}), library_keys=frozenset({"1"})),
        )
        state = SimpleNamespace(sessions=sessions, secrets=SecretBox(tmp_path))
        adapter = SetupAdapter(state)
        service = ChangeService(sessions, {"setup": adapter})
        intent = {
            "theme": {"name": "Quiet comedy", "media": ["movie"], "genres": ["Comedy"]},
            "row": {
                "action": "create",
                "template_id": "picked-for-you",
                "values": {
                    "name": "Quiet night",
                    "audience": "subset",
                    "audience_user_ids": [1],
                    "library_keys": ["1"],
                },
            },
        }
        yield SimpleNamespace(
            sessions=sessions,
            repository=repository,
            principal=principal,
            adapter=adapter,
            service=service,
            intent=intent,
        )
