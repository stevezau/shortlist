"""Two accounts linking a server at the same moment, each on its own database connection."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event

from shortlist.server.db.models import Server
from shortlist.server.db.session import install_connection_pragmas, make_session_factory
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.setup import server_link
from tests.db_helpers import create_schema, disposing_engine


def _choice(name: str, owner: int) -> SimpleNamespace:
    return SimpleNamespace(plex_url=f"http://{name}:32400", machine_id=name, owner_account_id=owner)


def test_the_second_of_two_simultaneous_links_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'link.db'}")
    event.listen(engine, "connect", lambda dbapi_conn, _record: install_connection_pragmas(dbapi_conn))
    secrets = SecretBox(tmp_path)
    refused: list[str] = []
    real_linked_server = server_link.linked_server

    with disposing_engine(engine):
        create_schema(engine)
        sessions = make_session_factory(engine)

        def link_second() -> None:
            try:
                with sessions() as db:
                    server_link.save_link(db, secrets, _choice("second", 2), "second-token")
            except server_link.LinkRefused as e:
                refused.append(e.reason)

        second = threading.Thread(target=link_second)

        def check_then_let_the_other_in(db):
            found = real_linked_server(db)
            if threading.current_thread() is not second:
                second.start()
                second.join(timeout=0.5)  # still waiting for the write lock when this returns
            return found

        monkeypatch.setattr(server_link, "linked_server", check_then_let_the_other_in)
        with sessions() as db:
            server_link.save_link(db, secrets, _choice("first", 1), "first-token")
        second.join(timeout=10)

        with sessions() as db:
            assert [server.machine_id for server in db.query(Server)] == ["first"]
    assert refused == ["already_linked"]
