"""Setup API: server discovery, capability probe, server link, resumable wizard state.

The owner's Plex token never reaches the browser. It is minted by the PIN flow and held
server-side (``app.state.pending_plex_tokens``) until a server is linked, after which it lives
encrypted in the settings table. Every endpoint here takes the token from one of those two
places — the SPA never sends or sees it.

Before a server is linked there is no owner yet. `GET /state` is open on a truly empty instance
so the wizard renders before you sign in; every endpoint that touches a Plex token (`/servers`,
`/probe`, `/link`) and `PUT /state` require a signed-in account. The account that links the
server becomes the owner; afterwards, owner-only.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from loguru import logger
from pydantic import Field

from shortlist.engine.clients.plextv import PLEXTV
from shortlist.server.auth import owned_machine_ids, require_setup_access
from shortlist.server.db.models import Server
from shortlist.server.net_guard import BlockedUrl, check_url
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.linked_server import SWITCH_SERVERS_HELP, linked_server, read_machine_id
from shortlist.server.services.plex_reachability import (
    address_kind,
    describe_address,
    explain_unreachable,
    failure_reason,
)
from shortlist.server.services.setup_probe import run_capability_probe
from shortlist.server.services.setup_workflow import complete_setup_in_session, read_setup_libraries
from shortlist.server.settings_store import SettingsStore

# On the router, so a route added here is never open by omission.
router = APIRouter(prefix="/setup", tags=["setup"], dependencies=[Depends(require_setup_access)])

#: What `require_setup_access` let in. FastAPI runs it once per request, however many places ask.
SetupSession = Annotated[dict, Depends(require_setup_access)]


def _plex_token(request: Request, session: dict) -> str:
    """The token for this setup session: the one THIS caller minted at PIN login, or — only for the
    confirmed owner — the one already stored.

    This is the line that decides who can borrow a Plex token, and it is the exfiltration primitive
    if it is wrong. `/setup/probe` sends the token to a URL the caller supplies, so a token handed
    to the wrong person is a token mailed to an attacker's host. The rules:

    * A caller's OWN pending token (from their PIN sign-in this run) is always theirs to use.
    * The STORED token is the owner's. It is returned only when the caller IS the owner — never to
      a signed-in stranger on an unclaimed, secret-seeded instance, and never (as before) to an
      anonymous one. `pending_plex_tokens` is a per-process dict, so a stranger's pending entry is
      routinely absent (a restart, or another worker) — falling back to the stored token for them
      would be the whole hole.
    """
    account_id = session.get("account_id")
    if account_id is None:
        raise HTTPException(status_code=401, detail="Not signed in. Use Login with Plex.")
    pending = request.app.state.pending_plex_tokens.get(account_id)
    if pending:
        return pending
    if request.app.state.owner_account_id() != account_id:
        raise HTTPException(status_code=409, detail="The setup session expired. Sign in with Plex again.")
    with request.app.state.sessions() as db:
        token = SettingsStore(db, request.app.state.secrets).get("plex.token")
    if not token:
        raise HTTPException(status_code=409, detail="The setup session expired. Sign in with Plex again.")
    return token


class ServerConnectionOut(PassthroughModel):
    """One advertised address, with the answer to "does it work from inside the container?"."""

    uri: str
    local: bool
    relay: bool
    ok: bool


class PlexServerOut(PassthroughModel):
    """A server plex.tv says this account can reach, with every advertised address already tried."""

    name: str
    #: `clientIdentifier` straight off the plex.tv resource, with no fallback — null only if plex.tv
    #: ever omits it, which would leave an entry the picker cannot link.
    machine_id: str | None
    owned: bool
    version: str
    connections: list[ServerConnectionOut]


async def _account_resources(client_id: str, token: str) -> list[dict]:
    """What plex.tv lists for this token's account. Every unusable answer is a 502 that says what went wrong."""
    unreadable = "plex.tv returned an unreadable server list. Try again."
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(
                f"{PLEXTV}/api/v2/resources?includeHttps=1&includeRelay=1",
                headers={"X-Plex-Token": token, "Accept": "application/json", "X-Plex-Client-Identifier": client_id},
            )
        if response.status_code != 200:
            raise HTTPException(status_code=502, detail=f"plex.tv returned HTTP {response.status_code}")
        resources = response.json()
    except httpx.HTTPError as e:
        # The type only: an httpx error's text can carry the request URL.
        logger.warning("plex.tv could not list servers ({})", type(e).__name__)
        raise HTTPException(status_code=502, detail="Couldn't reach plex.tv. Try again in a moment.") from e
    except ValueError as e:  # a captive portal or proxy answering 200 with HTML
        logger.warning("plex.tv returned a non-JSON server list ({})", type(e).__name__)
        raise HTTPException(status_code=502, detail=unreadable) from e
    entries = [r for r in resources if isinstance(r, dict)] if isinstance(resources, list) else []
    # An empty list means the account has nothing. Anything else with no objects in it is not a server list.
    if resources != [] and not entries:
        logger.warning("plex.tv returned no resource objects in its server list")
        raise HTTPException(status_code=502, detail=unreadable)
    return entries


@router.get("/servers", response_model=list[PlexServerOut])
async def list_servers(request: Request, session: SetupSession) -> list[dict]:
    """Every Plex server this account can reach, with each advertised address tested.

    Plex advertises several addresses per server (LAN, hostname, relay). Each is tried from where Shortlist
    runs, and the result is reported.
    """
    token = _plex_token(request, session)
    client_id = request.app.state.client_id

    resources = await _account_resources(client_id, token)
    servers = [r for r in resources if "server" in (r.get("provides") or "")]

    async def test(uri: str) -> dict:
        """One cheap /identity call — does this address actually answer from inside the container?

        No token: /identity is Plex's unauthenticated reachability endpoint, so the probe sends
        nothing secret. That matters because `verify=False` is required here (local connections
        advertise self-signed certs) — with the token attached, an on-path attacker on any advertised
        address could have MITM'd it off the wire (plex-safety rule 9). Without it, there's nothing
        to steal, so relaxed TLS only costs us a truthful reachability answer."""
        try:
            # plex.tv relays whatever a shared server advertises, so it is as untrusted as typed input.
            await asyncio.to_thread(check_url, uri)
            async with httpx.AsyncClient(timeout=4, verify=False) as client:
                r = await client.get(f"{uri}/identity")
            return {"ok": r.status_code == 200}
        except Exception as e:
            # "Shortlist can't reach my Plex URL" is the #1 first-run question — record the reason
            # (refused vs TLS vs timeout vs DNS) so it's answerable from the log, not just a bare False.
            # At info, and by KIND of address rather than the address: which one a setup landed on,
            # and why the local one lost, is what a support report needs and never had (#139).
            logger.info(
                "setup probe: a {} address did not answer ({}: {})",
                address_kind(uri),
                type(e).__name__,
                failure_reason(e) or "other",
            )
            return {"ok": False}

    async def describe(server: dict) -> dict:
        connections = [c for c in server.get("connections") or [] if c.get("uri")]
        results = await asyncio.gather(*(test(c["uri"]) for c in connections))
        return {
            "name": server.get("name") or "Plex Media Server",
            "machine_id": server.get("clientIdentifier"),
            "owned": bool(server.get("owned")),
            "version": server.get("productVersion") or "",
            "connections": [
                {"uri": c["uri"], "local": bool(c.get("local")), "relay": bool(c.get("relay")), "ok": result["ok"]}
                for c, result in zip(connections, results, strict=True)
            ],
        }

    # All servers at once: each unreachable address costs its full timeout.
    out = await asyncio.gather(*(describe(server) for server in servers))
    logger.info("server picker: {} server(s) discovered for setup", len(out))
    return out


class ProbeRequest(StrictRequestModel):
    plex_url: str
    tautulli_url: str | None = None
    tautulli_apikey: str | None = None


class ProbeCheckOut(PassthroughModel):
    """One line of the wizard's step 1 checklist: whether it passed, and what to say about it. `value` is
    optional and omitted when the probe has none.
    """

    # The one shape here with an optional field, which is why its route sets response_model_exclude_unset. Without
    # that flag, every check sent without a value, and the tautulli entry on a server that has none, would arrive
    # as an explicit null the handler never wrote.

    ok: bool
    message: str
    value: str | None = None  # only the version check carries one


class LibrarySectionOut(PassthroughModel):
    """One movie/show library the probe found."""

    #: plexapi casts a section's key to an INT (`utils.cast(int, …)`), and this handler passes it
    #: through unchanged — unlike `/system/libraries`, which stringifies it. Documented as what is
    #: actually sent rather than normalised here, because the wire shape is what the wizard reads.
    key: int
    title: str
    #: Closed by the same read that closes `/system/libraries`: `PlexClient.sections()` filters to
    #: `("movie", "show")`, so a music or photo library is never in this list.
    type: Literal["movie", "show"]
    #: `LibrarySection.totalSize` — one live count query per section, which Plex always answers.
    count: int


class ProbeChecksOut(PassthroughModel):
    """The checklist. `tautulli` runs only when the form supplied a Tautulli URL, so it can be absent."""

    # It needs a default; without one it would be required and every probe of a server with no Tautulli would fail
    # response validation with a 500.

    pms_version: ProbeCheckOut
    plex_pass: ProbeCheckOut
    libraries: ProbeCheckOut
    tautulli: ProbeCheckOut | None = None


class ProbeResultOut(PassthroughModel):
    """What `POST /setup/probe` answers: the checklist plus what it learned about the server."""

    checks: ProbeChecksOut
    machine_id: str
    server_name: str
    owner_account_id: int
    libraries: list[LibrarySectionOut]


@router.post("/probe", response_model=ProbeResultOut, response_model_exclude_unset=True)
async def probe(body: ProbeRequest, request: Request, session: SetupSession) -> dict:
    """Capability checklist for wizard step 1: version gate, Plex Pass, libraries, Tautulli."""
    token = _plex_token(request, session)
    client_id = request.app.state.client_id

    def run_probe() -> dict:
        return run_capability_probe(
            body.plex_url,
            token,
            client_id,
            tautulli_url=body.tautulli_url,
            tautulli_apikey=body.tautulli_apikey,
        )

    try:
        return await asyncio.get_running_loop().run_in_executor(None, run_probe)
    except BlockedUrl as e:
        # A refused address is the caller's mistake, not an unreachable server — say which, and say why.
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        detail = explain_unreachable(body.plex_url, e) or f"could not reach that server: {type(e).__name__}"
        raise HTTPException(status_code=502, detail=detail) from e


class LinkRequest(StrictRequestModel):
    plex_url: str
    machine_id: str
    server_name: str = ""
    version: str = ""
    owner_account_id: int
    plex_pass: bool = False


class LinkedOut(PassthroughModel):
    linked: bool
    server_name: str


@router.post("/link", response_model=LinkedOut)
async def link_server(body: LinkRequest, request: Request, session: SetupSession) -> dict:
    """Persist the chosen server; the authenticated account must be its owner, and the address must answer as it."""
    if "account_id" not in session:
        # Claiming an instance is the one thing that MUST be attributable to a Plex account: it is
        # what decides who owns it forever.
        raise HTTPException(status_code=401, detail="sign in with Plex to claim this instance")
    if session["account_id"] != body.owner_account_id:
        raise HTTPException(status_code=403, detail="you can only link a server your account owns")
    try:
        # check_url resolves the host; off the event loop so a slow resolver stalls only this request.
        await asyncio.to_thread(check_url, body.plex_url, what="The Plex URL")
    except BlockedUrl as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    state = request.app.state
    token = _plex_token(request, session)

    # `owner_account_id` above is the caller asserting they own it, checked only against their own
    # session — which is circular and passes for anyone. plex.tv is the authority: `/servers` lists
    # shared servers alongside owned ones, so without this a friend with a share on the owner's PMS
    # could link it, become this instance's owner, and have Shortlist write collections and share
    # filters on a server that isn't theirs.
    try:
        owned = await owned_machine_ids(state.client_id, token)
    except httpx.HTTPError as e:
        raise HTTPException(
            status_code=502, detail="Couldn't reach plex.tv to confirm you own that server. Try again."
        ) from e
    if body.machine_id not in owned:
        logger.warning("link rejected: account {} does not own server {}", session["account_id"], body.machine_id)
        raise HTTPException(status_code=403, detail="you can only link a Plex server your own account owns")

    # `machine_id` is what plex.tv vouched for. The address is only the caller's word until the server there says
    # which machine it is. No redirects: the caller is not yet the owner (see `net_guard`).
    try:
        answering = await asyncio.to_thread(read_machine_id, body.plex_url, token, follow_redirects=False)
    except Exception as e:
        detail = explain_unreachable(body.plex_url, e) or f"could not reach that server: {type(e).__name__}"
        raise HTTPException(status_code=502, detail=detail) from e
    if answering != body.machine_id:
        raise HTTPException(
            status_code=409,
            detail="That address answers as a different Plex server from the one chosen. Check it and try again.",
        )

    def save_link() -> None:
        with state.sessions() as db:
            _save_link(db, state.secrets, body, token)

    await asyncio.to_thread(save_link)
    # After the commit, so a failed save can be retried. There is an owner now: no other account's token can be
    # used again, and the owner's is stored encrypted.
    state.pending_plex_tokens.clear()
    logger.info("setup: linked Plex at {}", describe_address(body.plex_url))
    return {"linked": True, "server_name": body.server_name}


def _save_link(db, secrets, body: LinkRequest, token: str) -> None:
    store = SettingsStore(db, secrets)
    server = linked_server(db)
    if server is not None and server.machine_id != body.machine_id:
        raise HTTPException(
            status_code=409, detail=f"Shortlist is already linked to another Plex server. {SWITCH_SERVERS_HELP}"
        )
    # One commit with the server row: a stored token with no owner is a half-linked instance.
    store.set_in_transaction("plex.url", body.plex_url)
    store.set_in_transaction("plex.token", token)
    if server is None:
        server = Server(
            machine_id=body.machine_id,
            url=body.plex_url,
            token_enc=secrets.encrypt(token),
            name=body.server_name,
            version=body.version,
            owner_account_id=body.owner_account_id,
            plex_pass=body.plex_pass,
            capabilities={},
        )
        db.add(server)
    else:
        server.url = body.plex_url
        server.token_enc = secrets.encrypt(token)
        server.version = body.version
        server.owner_account_id = body.owner_account_id
        server.plex_pass = body.plex_pass
    db.commit()


class WizardState(StrictRequestModel):
    step: int
    state: dict = Field(default_factory=dict)
    completed: bool = False


class WizardStateOut(PassthroughModel):
    """Resumable wizard progress. Every field has a settings-store default (step 0, {}, False), so a
    never-started instance answers with those rather than nulls."""

    step: int
    state: dict
    completed: bool


class WizardStateSavedOut(PassthroughModel):
    """The receipt for `PUT /state`. It does not echo `state` back."""

    step: int
    completed: bool


@router.get("/state", response_model=WizardStateOut)
def get_state(request: Request) -> dict:
    with request.app.state.sessions() as db:
        store = SettingsStore(db, request.app.state.secrets)
        return {
            "step": store.get("setup.step"),
            "state": store.get("setup.state", {}),
            "completed": store.get("setup.completed"),
        }


@router.put("/state", response_model=WizardStateSavedOut)
async def put_state(body: WizardState, request: Request, session: SetupSession) -> dict:
    if "account_id" not in session:
        # Nothing worth saving happens before you connect Plex (that's step 1), and this keeps an
        # anonymous caller from scribbling wizard progress — or flipping setup.completed — on an
        # empty instance. GET /state stays open so the wizard still renders pre-sign-in.
        raise HTTPException(status_code=401, detail="sign in with Plex first")
    state = request.app.state

    def save() -> None:
        libraries = None
        if body.completed:
            # Read in its own session: the saving one must not be open across a call to Plex.
            with state.sessions() as db:
                libraries = read_setup_libraries(db, state.secrets)
        with state.sessions() as db:
            store = SettingsStore(db, state.secrets)
            if body.completed:
                complete_setup_in_session(db, state.secrets, libraries)
            else:
                store.set_in_transaction("setup.completed", False)
            store.set_in_transaction("setup.step", body.step)
            store.set_in_transaction("setup.state", body.state)
            db.commit()

    try:
        await asyncio.to_thread(save)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"step": body.step, "completed": body.completed}
