"""The one Plex server this install is linked to.

The delivery ledger, the watch cache and the share filter snapshots all belong to that machine, so there is never
a second `server` row: setup refuses to link another one, and every reader comes through here. Another machine
takes this one's place only through `server_replace`, which retires those records.
"""

from __future__ import annotations

from xml.etree import ElementTree

import httpx
from sqlalchemy.orm import Session

from shortlist.server.db.models import Server

#: The one route to another Plex server, said the same way wherever one is refused.
SWITCH_SERVERS_HELP = (
    "If you reinstalled or replaced Plex, open Settings → System → Danger zone and choose Connect a replacement."
)


def linked_server(session: Session) -> Server | None:
    """The linked server's row, or None before setup has linked one."""
    # A database written before a second server was refused can hold two; every reader takes the same first one.
    return session.query(Server).first()


def ask_identity(url: str) -> httpx.Response:
    """GET `/identity`. It needs no token, so none is sent to an address that may be anybody's."""
    return httpx.get(f"{url.rstrip('/')}/identity", timeout=5, verify=False, follow_redirects=False)


def machine_id_of(identity: httpx.Response) -> str | None:
    """The machine an `/identity` answer names.

    Raises:
        ElementTree.ParseError: The answer is not XML.
    """
    return ElementTree.fromstring(identity.content).get("machineIdentifier")


def _machine_id_without_token(url: str) -> str | None:
    try:
        return machine_id_of(ask_identity(url))
    except (httpx.HTTPError, httpx.InvalidURL, ElementTree.ParseError):
        return None


def read_machine_id(url: str, token: str, *, follow_redirects: bool = True, expected: str | None = None) -> str:
    """Which machine answers at this Plex address.

    Args:
        url: The Plex address.
        token: An admin token for it.
        follow_redirects: False where the address is not yet trusted (see `net_guard`).
        expected: The machine the caller takes this to be. The address is asked without the token first, and one
            that names another machine is never sent it.

    Raises:
        Exception: Whatever plexapi raises when the address does not answer as a Plex server.
    """
    from shortlist.engine.clients.plex_pms import PlexClient

    if expected is not None:
        answering = _machine_id_without_token(url)
        if answering and answering != expected:
            return answering
    return PlexClient(url, token, follow_redirects=follow_redirects).machine_id
