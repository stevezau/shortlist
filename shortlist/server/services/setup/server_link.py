"""Linking the Plex server this install manages: plex.tv confirms the caller owns it, the address confirms it is
that machine, and only then are the address, the token and the server row saved together.
"""

from __future__ import annotations

import asyncio
from typing import Literal, Protocol

import httpx
from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.server.auth import owned_machine_ids
from shortlist.server.db.models import Server
from shortlist.server.services.setup.linked_server import SWITCH_SERVERS_HELP, linked_server, read_machine_id
from shortlist.server.services.setup.plex_reachability import describe_address, explain_unreachable
from shortlist.server.settings_store import SettingsStore

#: Why a link was refused, for the route to choose its status by.
LinkRefusal = Literal["plextv_unreachable", "not_owned", "server_unreachable", "other_server", "already_linked"]


class LinkRefused(Exception):
    """The server was not linked; the message says why and is safe to show."""

    def __init__(self, reason: LinkRefusal, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class ServerChoice(Protocol):
    """The server the caller picked, with the account they say owns it."""

    plex_url: str
    machine_id: str
    owner_account_id: int


async def confirm_choice(state: State, choice: ServerChoice, *, token: str) -> None:
    """Prove that ``choice`` is a server this token's account owns and that its address answers as it.

    Raises:
        LinkRefused: the account doesn't own that server, the address doesn't answer as it, or plex.tv or the
            server couldn't be asked.
    """
    # `owner_account_id` is the caller asserting they own it, checked only against their own
    # session — which is circular and passes for anyone. plex.tv is the authority: `/servers` lists
    # shared servers alongside owned ones, so without this a friend with a share on the owner's PMS
    # could link it, become this instance's owner, and have Shortlist write collections and share
    # filters on a server that isn't theirs.
    try:
        owned = await owned_machine_ids(state.client_id, token)
    except httpx.HTTPError as e:
        raise LinkRefused(
            "plextv_unreachable", "Couldn't reach plex.tv to confirm you own that server. Try again."
        ) from e
    if choice.machine_id not in owned:
        logger.warning("link rejected: account {} does not own server {}", choice.owner_account_id, choice.machine_id)
        raise LinkRefused("not_owned", "That server belongs to another Plex account. Choose one your own account owns.")

    # `machine_id` is what plex.tv vouched for. The address is only the caller's word until the server there says
    # which machine it is. No redirects: the caller is not yet the owner (see `net_guard`).
    try:
        answering = await asyncio.to_thread(
            read_machine_id, choice.plex_url, token, follow_redirects=False, expected=choice.machine_id
        )
    except Exception as e:
        detail = explain_unreachable(choice.plex_url, e) or f"could not reach that server: {type(e).__name__}"
        raise LinkRefused("server_unreachable", detail) from e
    if answering != choice.machine_id:
        raise LinkRefused(
            "other_server",
            "That address answers as a different Plex server from the one chosen. Check it and try again.",
        )


async def link_chosen_server(state: State, choice: ServerChoice, *, token: str) -> None:
    """Link ``choice`` as this install's server.

    The caller has checked that the address is allowed and that ``choice.owner_account_id`` is the signed-in account.

    Raises:
        LinkRefused: the account doesn't own that server, the address doesn't answer as it, plex.tv or the server
            couldn't be asked, or another server is already linked.
    """
    await confirm_choice(state, choice, token=token)

    def save() -> None:
        with state.sessions() as db:
            save_link(db, state.secrets, choice, token)

    await asyncio.to_thread(save)
    # After the commit, so a failed save can be retried. There is an owner now: no other account's token can be
    # used again, and the owner's is stored encrypted.
    state.pending_plex_tokens.clear()
    logger.info("setup: linked Plex at {}", describe_address(choice.plex_url))


def save_link(db: Session, secrets, choice: ServerChoice, token: str) -> None:
    """Save the address, token and server row in one commit.

    Raises:
        LinkRefused: another server is already linked.
    """
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")  # no other link between the check and the write
    server = linked_server(db)
    if server is not None and server.machine_id != choice.machine_id:
        raise LinkRefused(
            "already_linked", f"Shortlist is already linked to another Plex server. {SWITCH_SERVERS_HELP}"
        )
    write_link(db, secrets, server, choice, token)
    db.commit()


def write_link(db: Session, secrets, server: Server | None, choice: ServerChoice, token: str) -> None:
    """Write the server row, address and token. The caller owns the transaction.

    One commit for all three: a stored token with no owner is a half-linked instance.
    """
    store = SettingsStore(db, secrets)
    store.set_in_transaction("plex.url", choice.plex_url)
    store.set_in_transaction("plex.token", token)
    if server is None:
        server = Server()
        db.add(server)
    server.machine_id = choice.machine_id
    server.url = choice.plex_url
    server.owner_account_id = choice.owner_account_id
