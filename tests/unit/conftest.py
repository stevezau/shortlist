"""Fixtures shared by the unit tests. A module that needs a seeded database defines its own `sessions`."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from shortlist.server.db.session import install_connection_pragmas, make_session_factory
from tests.db_helpers import create_schema, disposing_engine


@pytest.fixture
def sessions() -> Iterator[sessionmaker]:
    """A session factory over an empty in-memory database with the full schema."""
    with disposing_engine(create_engine("sqlite://")) as engine:
        create_schema(engine)
        yield sessionmaker(engine)


@pytest.fixture
def threaded_sessions() -> Iterator[sessionmaker]:
    """`sessions`, but one shared connection, for code that touches the database from a worker thread.

    SQLite's default pooling hands a new thread its OWN connection, which for `sqlite://` means its own
    empty in-memory database: without `StaticPool` the writes land somewhere nothing can read.
    """
    with disposing_engine(
        create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    ) as engine:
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
