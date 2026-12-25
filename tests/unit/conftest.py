"""Fixtures shared by the unit tests. A test that needs the database a real boot builds, seeded rows included, takes
`seeded_sessions` or `seeded_session`."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from shortlist.server.db.session import (
    install_connection_pragmas,
    make_engine,
    make_session_factory,
    run_migrations,
)
from tests.db_helpers import create_schema, disposing_engine


@pytest.fixture
def sessions() -> Iterator[sessionmaker]:
    """A session factory over an empty in-memory database with the full schema."""
    with disposing_engine(create_engine("sqlite://")) as engine:
        create_schema(engine)
        yield sessionmaker(engine)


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
    """In-memory sessions on a connection set up as the app sets up its own (`install_connection_pragmas`), plus
    the app's session factory, so objects stay readable after commit."""
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})

    event.listen(engine, "connect", lambda dbapi_conn, _record: install_connection_pragmas(dbapi_conn))

    with disposing_engine(engine):
        create_schema(engine)
        yield make_session_factory(engine)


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
