"""The one Plex server this instance is linked to."""

from __future__ import annotations

from sqlalchemy.orm import Session

from shortlist.server.db.models import Server


def linked_server(session: Session) -> Server | None:
    """The linked server, or None before setup.

    There is only ever one: setup refuses to link a second, because the delivery ledger, watch cache and filter
    snapshots all belong to one machine.
    """
    return session.query(Server).first()
