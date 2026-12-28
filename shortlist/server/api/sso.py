"""Single sign-on through an OpenID Connect provider.

Only the one connected `(iss, sub)` signs in, never an email or a name. Plex is the root of trust: saving a provider or
connecting an account takes a Plex sign-in. Every failure refuses.
"""

from __future__ import annotations

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from joserfc.errors import ExpiredTokenError, InvalidClaimError
from loguru import logger

from shortlist.server import oidc, sso_store
from shortlist.server.auth import (
    BrowserOwner,
    BrowserOwnerDep,
    check_csrf,
    rate_limit_pin,
    require_browser_owner,
    require_plex_sign_in,
    set_private_cookie,
    set_session_cookie,
)
from shortlist.server.rate_limit import SlidingWindow
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/auth/sso", tags=["auth"])

FLOW_COOKIE = "shortlist_sso"
FLOW_MAX_AGE_S = 600
_CONNECT_FAILED = "/settings/system?sso=failed#single-sign-on"
_LOGIN_FAILED = "/login?sso=failed"

# Finishing a flow sends the provider a request that carries the client secret, and a flow cookie can be replayed until
# it expires. This cap is far above what one owner needs.
_REDEEM_MAX_PER_MINUTE = 60
_REDEEMED = SlidingWindow(_REDEEM_MAX_PER_MINUTE, 60)


class SsoSettingsIn(StrictRequestModel):
    name: str = ""
    issuer: str
    client_id: str
    client_secret: str = ""


class SsoSettingsOut(PassthroughModel):
    """The saved provider. The client secret is never returned, only whether one is stored."""

    name: str
    issuer: str
    client_id: str
    has_secret: bool
    callback_url: str
    connected_as: str | None


class SsoStartOut(PassthroughModel):
    """Where to send the browser to sign in at the provider."""

    url: str


def _callback_url(request: Request) -> str:
    # `base_path` and not `url_for`: a proxy that strips the prefix leaves `root_path` empty.
    return f"{request.url.scheme}://{request.url.netloc}{request.app.state.base_path}/api/auth/sso/callback"


def _flow_path(request: Request) -> str:
    return f"{request.app.state.base_path}/api/auth/sso"


def _flow_serializer(request: Request) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(request.app.state.session_secret, salt="shortlist-sso-flow")


def _saved_config(request: Request) -> sso_store.SsoConfig | None:
    with request.app.state.sessions() as session:
        return sso_store.read_config(SettingsStore(session, request.app.state.secrets))


def _settings_out(request: Request) -> dict:
    connection = request.app.state.sso_connection()
    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        issuer = store.get("sso.issuer", "")
        return {
            "name": store.get("sso.name", ""),
            "issuer": issuer,
            "client_id": store.get("sso.client_id", ""),
            "has_secret": sso_store.has_secret_for(store, issuer),
            "callback_url": _callback_url(request),
            "connected_as": connection.name if connection else None,
        }


@router.get("/settings", response_model=SsoSettingsOut, dependencies=[Depends(require_browser_owner)])
def get_settings(request: Request) -> dict:
    return _settings_out(request)


@router.put("/settings", response_model=SsoSettingsOut)
async def put_settings(
    body: SsoSettingsIn, request: Request, owner: Annotated[BrowserOwner, Depends(require_plex_sign_in)]
) -> dict:
    """Save the provider once its discovery document passes. A blank secret keeps the one stored for that address."""
    client_id = body.client_id.strip()
    secret = body.client_secret.strip()
    try:
        issuer = oidc.normalise_issuer(body.issuer)
        await oidc.discover(issuer)
    except oidc.OidcError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    def save() -> None:
        with request.app.state.sessions() as session:
            # Saves run in worker threads, so the check and the write share one write lock.
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            store = SettingsStore(session, request.app.state.secrets)
            # Checked here and not before discovery, which another save can finish during.
            if not client_id or not (secret or sso_store.has_secret_for(store, issuer)):
                raise HTTPException(
                    status_code=422, detail="Enter the client ID and client secret for this provider address."
                )
            before = {"issuer": store.get("sso.issuer", ""), "client_id": store.get("sso.client_id", "")}
            after = {"issuer": issuer, "client_id": client_id}
            # The audit row says only that the secret changed, never what it was or is.
            stored = store.readable_secret("sso.client_secret")
            secret_changed = bool(secret) and secret != stored
            # An account ID means nothing at another provider or application, and a new secret is unproven until the
            # account is connected again: a wrong one would leave the login page offering a sign-in that fails.
            # With no readable old secret (secret.key was replaced) a re-entered one can't be told from a new one.
            if after != before or (secret_changed and stored is not None):
                sso_store.disconnect(store)
            store.set_in_transaction("sso.name", body.name.strip())
            store.set_in_transaction("sso.issuer", issuer)
            store.set_in_transaction("sso.client_id", client_id)
            if secret:
                store.set_in_transaction("sso.client_secret", secret)
            add_audit(
                session,
                "sso.settings",
                "info",
                before=before,
                after=after,
                secret_changed=secret_changed,
                actor=actor_of({"account_id": owner.account_id}, request),
            )
            session.commit()

    await asyncio.to_thread(save)
    return _settings_out(request)


async def _start_flow(request: Request, response: Response, config: sso_store.SsoConfig, **flow: str) -> dict:
    """Begin a flow: set its cookie, holding `flow`, on `response` and return the provider URL."""
    app = oidc.client(config, await oidc.discover(config.issuer))
    request.scope["session"] = state = {}
    redirect_uri = _callback_url(request)
    authorize = await app.create_authorization_url(redirect_uri)
    await app.save_authorize_data(request, redirect_uri=redirect_uri, **authorize)
    signed = _flow_serializer(request).dumps({**flow, "state": state})
    set_private_cookie(request, response, FLOW_COOKIE, signed, max_age=FLOW_MAX_AGE_S, path=_flow_path(request))
    response.headers["Cache-Control"] = "no-store"
    return {"url": authorize["url"]}


@router.post("/connect", response_model=SsoStartOut, dependencies=[Depends(require_plex_sign_in)])
async def start_connect(request: Request, response: Response) -> dict:
    config = _saved_config(request)
    if config is None:
        raise HTTPException(status_code=409, detail="Save your provider's details first.")
    try:
        return await _start_flow(request, response, config, mode="connect")
    except oidc.OidcError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e


@router.delete("/connect", response_model=SsoSettingsOut)
def disconnect(request: Request, owner: BrowserOwnerDep) -> dict:
    with request.app.state.sessions() as session:
        sso_store.disconnect(SettingsStore(session, request.app.state.secrets))
        add_audit(session, "sso.disconnect", "info", actor=actor_of({"account_id": owner.account_id}, request))
        session.commit()
    return _settings_out(request)


@router.post("/login", response_model=SsoStartOut)
async def start_login(request: Request, response: Response) -> dict:
    check_csrf(request)
    rate_limit_pin(request)
    config, connection = _saved_config(request), request.app.state.sso_connection()
    if config is None or connection is None:
        raise HTTPException(status_code=404, detail="Single sign-on isn't set up.")
    try:
        return await _start_flow(request, response, config, mode="login", connection=connection.id)
    except oidc.OidcError as e:
        # The caller is anonymous, so the reason goes to the log only.
        logger.warning("single sign-on could not start: {}", e)
        raise HTTPException(status_code=502, detail="Single sign-on isn't available. Sign in with Plex instead.") from e


@router.get("/callback", status_code=303, response_class=RedirectResponse)
async def callback(request: Request) -> RedirectResponse:
    """Where the provider sends the browser back to. Finishes a connect or a sign-in and always redirects."""
    flow = _read_flow(request)
    if flow is None:
        logger.warning("single sign-on refused: no flow cookie, or it expired")
        response = _redirect(request, _LOGIN_FAILED)
    elif f"_state_oidc_{request.query_params.get('state')}" not in flow["state"]:
        # Checked before anything is fetched, so a stray request reaches no provider.
        logger.warning("single sign-on refused: the answer is not for the flow this browser started")
        response = _redirect(request, _LOGIN_FAILED)
    elif not _REDEEMED.try_record():
        logger.warning("single sign-on refused: too many attempts in the last minute")
        response = _redirect(request, _CONNECT_FAILED if flow["mode"] == "connect" else _LOGIN_FAILED)
    elif flow["mode"] == "connect":
        response = await _finish_connect(request, flow)
    else:
        response = await _finish_login(request, flow)
    response.delete_cookie(FLOW_COOKIE, path=_flow_path(request))
    response.headers["Cache-Control"] = "no-store"
    return response


def _read_flow(request: Request) -> dict | None:
    try:
        return _flow_serializer(request).loads(request.cookies.get(FLOW_COOKIE, ""), max_age=FLOW_MAX_AGE_S)
    except BadSignature:
        return None


def _reason(error: Exception) -> str:
    """What to log. Any other error's text can carry the code or a token, so only its type is safe."""
    if isinstance(error, oidc.OidcError):
        return str(error)
    if oidc.is_certificate_failure(error):
        return oidc.UNTRUSTED_CERTIFICATE
    # joserfc's two errors for a token whose times don't fit, which a wrong clock on either side causes.
    if isinstance(error, (InvalidClaimError, ExpiredTokenError)) and error.claim in ("iat", "nbf", "exp"):
        return f"{type(error).__name__} ({error.claim}), check the clock on this server"
    return type(error).__name__


def _redirect(request: Request, path: str) -> RedirectResponse:
    return RedirectResponse(request.app.state.base_path + path, status_code=303)


async def _redeem(request: Request, flow: dict) -> tuple[sso_store.SsoConfig, oidc.StarletteOAuth2App, dict]:
    config = _saved_config(request)
    if config is None:
        raise oidc.OidcError("No provider is saved.")
    app = oidc.client(config, await oidc.discover(config.issuer))
    request.scope["session"] = flow["state"]
    return config, app, await oidc.redeem(app, request)


async def _finish_connect(request: Request, flow: dict) -> RedirectResponse:
    failed = _redirect(request, _CONNECT_FAILED)
    try:
        owner = require_plex_sign_in(request)
    except HTTPException:
        logger.warning("single sign-on connect refused: the browser is no longer signed in with Plex")
        return failed
    try:
        config, app, token = await _redeem(request, flow)
        name = await oidc.display_name(app, token)
    except Exception as e:
        logger.warning("single sign-on connect failed: {}", _reason(e))
        return failed
    claims = token["userinfo"]

    def save() -> bool:
        with request.app.state.sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # checked against the saved provider, then written
            store = SettingsStore(session, request.app.state.secrets)
            if sso_store.read_config(store) != config:
                return False
            sso_store.connect(store, owner=owner.account_id, issuer=claims["iss"], subject=claims["sub"], name=name)
            add_audit(session, "sso.connect", "info", actor=actor_of({"account_id": owner.account_id}, request))
            session.commit()
            return True

    if not await asyncio.to_thread(save):
        logger.warning("single sign-on connect failed: the provider's details changed while signing in")
        return failed
    return _redirect(request, "/settings/system?sso=connected#single-sign-on")


async def _finish_login(request: Request, flow: dict) -> RedirectResponse:
    failed = _redirect(request, _LOGIN_FAILED)
    try:
        _, _, token = await _redeem(request, flow)
    except Exception as e:
        logger.warning("single sign-on sign-in failed: {}", _reason(e))
        return failed
    claims = token["userinfo"]
    connection = request.app.state.sso_connection()
    if connection is None or connection.id != flow["connection"]:
        logger.warning("single sign-on sign-in failed: the account was disconnected while signing in")
        return failed
    if (claims["iss"], claims["sub"]) != (connection.issuer, connection.subject):
        logger.warning("single sign-on refused: that provider account is not the connected one")
        return _redirect(request, "/login?sso=refused")
    response = _redirect(request, "/")
    set_session_cookie(
        request,
        response,
        {
            "account_id": connection.owner,
            "username": connection.name,
            "via": "oidc",
            "connection": connection.id,
        },
    )
    return response
