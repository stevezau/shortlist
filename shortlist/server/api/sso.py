"""Single sign-on through an OpenID Connect provider.

Only the one connected `(iss, sub)` signs in, never an email or a name. Plex is the root of trust: saving a provider or
connecting an account takes a Plex sign-in. Every failure refuses.
"""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from itsdangerous import BadSignature, URLSafeTimedSerializer
from loguru import logger

from shortlist.server import oidc
from shortlist.server.auth import (
    check_csrf,
    rate_limit_pin,
    rate_limit_poll,
    require_browser_owner,
    require_plex_sign_in,
    set_session_cookie,
)
from shortlist.server.db.models import Event
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.settings_store import SettingsStore

router = APIRouter(prefix="/auth/sso", tags=["auth"])

FLOW_COOKIE = "shortlist_sso"
FLOW_MAX_AGE_S = 600
_CONNECTION_KEYS = ("sso.connected_owner", "sso.connected_issuer", "sso.connected_subject", "sso.connected_name")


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


def _config(store: SettingsStore) -> oidc.SsoConfig | None:
    config = oidc.SsoConfig(
        name=store.get("sso.name", ""),
        issuer=store.get("sso.issuer", ""),
        client_id=store.get("sso.client_id", ""),
        client_secret=store.get("sso.client_secret", ""),
    )
    return config if config.issuer and config.client_id and config.client_secret else None


def _saved_config(request: Request) -> oidc.SsoConfig | None:
    with request.app.state.sessions() as session:
        return _config(SettingsStore(session, request.app.state.secrets))


def _settings_out(request: Request) -> dict:
    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        connected = request.app.state.sso_identity() is not None
        return {
            "name": store.get("sso.name", ""),
            "issuer": store.get("sso.issuer", ""),
            "client_id": store.get("sso.client_id", ""),
            "has_secret": bool(store.get("sso.client_secret", "")),
            "callback_url": _callback_url(request),
            "connected_as": store.get("sso.connected_name", "") if connected else None,
        }


def _audit(session, scope: str) -> None:
    session.add(Event(scope=scope, level="info", message={"at": datetime.now(UTC).isoformat()}))
    session.commit()


@router.get("/settings", response_model=SsoSettingsOut, dependencies=[Depends(require_browser_owner)])
async def get_settings(request: Request) -> dict:
    return _settings_out(request)


@router.put("/settings", response_model=SsoSettingsOut, dependencies=[Depends(require_plex_sign_in)])
async def put_settings(body: SsoSettingsIn, request: Request) -> dict:
    """Save the provider once its discovery document passes. A blank secret keeps the one stored for that address."""
    client_id = body.client_id.strip()
    secret = body.client_secret.strip()
    try:
        issuer = oidc.normalise_issuer(body.issuer)
        if not client_id or not (secret or _has_secret_for(request, issuer)):
            raise oidc.OidcError("Enter the client ID and client secret for this provider address.")
        await oidc.discover(issuer)
    except oidc.OidcError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e

    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        # An account ID means nothing at another provider or application.
        if (issuer, client_id) != (store.get("sso.issuer", ""), store.get("sso.client_id", "")):
            for key in _CONNECTION_KEYS:
                store.unset_in_transaction(key)
        store.set_in_transaction("sso.name", body.name.strip())
        store.set_in_transaction("sso.issuer", issuer)
        store.set_in_transaction("sso.client_id", client_id)
        if secret:
            store.set_in_transaction("sso.client_secret", secret)
        _audit(session, "sso.settings")
    return _settings_out(request)


def _has_secret_for(request: Request, issuer: str) -> bool:
    """Whether the stored secret belongs to this address. A new address must never be sent the old provider's."""
    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        return store.get("sso.issuer", "") == issuer and bool(store.get("sso.client_secret", ""))


async def _start_flow(request: Request, config: oidc.SsoConfig, mode: str, response: Response) -> dict:
    """Begin a flow: set its cookie on `response` and return the provider URL."""
    app = oidc.client(config, await oidc.discover(config.issuer))
    request.scope["session"] = state = {}
    redirect_uri = _callback_url(request)
    authorize = await app.create_authorization_url(redirect_uri)
    await app.save_authorize_data(request, redirect_uri=redirect_uri, **authorize)
    response.set_cookie(
        FLOW_COOKIE,
        _flow_serializer(request).dumps({"mode": mode, "state": state}),
        max_age=FLOW_MAX_AGE_S,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
        path=_flow_path(request),
    )
    return {"url": authorize["url"]}


@router.post("/connect", response_model=SsoStartOut, dependencies=[Depends(require_plex_sign_in)])
async def start_connect(request: Request, response: Response) -> dict:
    config = _saved_config(request)
    if config is None:
        raise HTTPException(status_code=409, detail="Save your provider's details first.")
    try:
        return await _start_flow(request, config, "connect", response)
    except oidc.OidcError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e


@router.delete("/connect", response_model=SsoSettingsOut, dependencies=[Depends(require_browser_owner)])
async def disconnect(request: Request) -> dict:
    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        for key in _CONNECTION_KEYS:
            store.unset_in_transaction(key)
        _audit(session, "sso.disconnect")
    return _settings_out(request)


@router.post("/login", response_model=SsoStartOut)
async def start_login(request: Request, response: Response) -> dict:
    check_csrf(request)
    rate_limit_pin(request)
    config = _saved_config(request)
    if config is None or request.app.state.sso_identity() is None:
        raise HTTPException(status_code=404, detail="Single sign-on isn't set up.")
    try:
        return await _start_flow(request, config, "login", response)
    except oidc.OidcError as e:
        # The caller is anonymous, so the reason goes to the log only.
        logger.warning("single sign-on could not start: the provider's discovery failed ({})", type(e).__name__)
        raise HTTPException(status_code=502, detail="Single sign-on isn't available. Sign in with Plex instead.") from e


@router.get("/callback", status_code=303, response_class=RedirectResponse)
async def callback(request: Request) -> RedirectResponse:
    """Where the provider sends the browser back to. Finishes a connect or a sign-in and always redirects."""
    rate_limit_poll()
    flow = _read_flow(request)
    if flow is None:
        logger.warning("single sign-on refused: no flow cookie, or it expired")
        response = _redirect(request, "/login?sso=failed")
    elif f"_state_oidc_{request.query_params.get('state')}" not in flow["state"]:
        # Checked before anything is fetched, so a stray request reaches no provider.
        logger.warning("single sign-on refused: the answer is not for the flow this browser started")
        response = _redirect(request, "/login?sso=failed")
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


def _redirect(request: Request, path: str) -> RedirectResponse:
    return RedirectResponse(request.app.state.base_path + path, status_code=303)


async def _redeem(request: Request, flow: dict) -> tuple[oidc.SsoConfig, oidc.StarletteOAuth2App, dict]:
    config = _saved_config(request)
    if config is None:
        raise oidc.OidcError("no provider is saved")
    app = oidc.client(config, await oidc.discover(config.issuer))
    request.scope["session"] = flow["state"]
    return config, app, await oidc.redeem(app, request)


async def _finish_connect(request: Request, flow: dict) -> RedirectResponse:
    failed = _redirect(request, "/settings/system?sso=failed#single-sign-on")
    try:
        owner = require_plex_sign_in(request)
    except HTTPException:
        logger.warning("single sign-on connect refused: the browser is no longer signed in with Plex")
        return failed
    try:
        config, app, token = await _redeem(request, flow)
        name = await oidc.display_name(app, token)
    except Exception as e:
        # The type only: a provider's error text can carry the code or a token.
        logger.warning("single sign-on connect failed ({})", type(e).__name__)
        return failed
    claims = token["userinfo"]
    with request.app.state.sessions() as session:
        store = SettingsStore(session, request.app.state.secrets)
        if _config(store) != config:
            logger.warning("single sign-on connect failed: the provider's details changed while signing in")
            return failed
        connection = (owner.account_id, claims["iss"], claims["sub"], name)
        for key, value in zip(_CONNECTION_KEYS, connection, strict=True):
            store.set_in_transaction(key, value)
        _audit(session, "sso.connect")
    return _redirect(request, "/settings/system?sso=connected#single-sign-on")


async def _finish_login(request: Request, flow: dict) -> RedirectResponse:
    failed = _redirect(request, "/login?sso=failed")
    try:
        _, _, token = await _redeem(request, flow)
    except Exception as e:
        logger.warning("single sign-on sign-in failed ({})", type(e).__name__)
        return failed
    claims = token["userinfo"]
    connected = request.app.state.sso_identity()
    if connected is None:
        logger.warning("single sign-on sign-in failed: no account is connected")
        return failed
    if (claims["iss"], claims["sub"]) != connected:
        logger.warning("single sign-on refused: that provider account is not the connected one")
        return _redirect(request, "/login?sso=refused")
    with request.app.state.sessions() as session:
        name = SettingsStore(session, request.app.state.secrets).get("sso.connected_name", "")
    response = _redirect(request, "/")
    set_session_cookie(
        request,
        response,
        {
            "account_id": request.app.state.owner_account_id(),
            "username": name,
            "via": "oidc",
            "iss": claims["iss"],
            "sub": claims["sub"],
        },
    )
    return response
