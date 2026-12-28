"""The OpenID Connect side of single sign-on: which provider addresses are accepted, and the client for one.

Authlib does state, nonce, PKCE, the code exchange, signing keys and the ID-token claims.
"""

from __future__ import annotations

import asyncio
import ssl
from typing import Any
from urllib.parse import urlsplit

import httpx
from authlib.integrations.starlette_client import StarletteIntegration, StarletteOAuth2App
from loguru import logger
from starlette.requests import Request

from shortlist.server.net_guard import BlockedUrl, check_url, is_loopback, is_plain_http_url
from shortlist.server.sso_store import SsoConfig

DISCOVERY_PATH = "/.well-known/openid-configuration"
# An allowlist: HS* would let anyone holding the client secret write an ID token, and `none` anyone at all.
_ASYMMETRIC_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)


UNTRUSTED_CERTIFICATE = (
    "Shortlist doesn't trust your provider's certificate. See SSL_CERT_FILE in the single sign-on guide."
)


class OidcError(Exception):
    """A single sign-on failure whose message is safe to show the owner."""


def is_certificate_failure(error: BaseException) -> bool:
    """Whether a certificate check is what caused `error`, however deeply httpx wrapped it."""
    seen: set[int] = set()
    cause: BaseException | None = error
    while cause is not None and id(cause) not in seen:
        if isinstance(cause, ssl.SSLCertVerificationError):
            return True
        seen.add(id(cause))
        cause = cause.__cause__ or cause.__context__
    return False


def _require_secure(url: str, what: str) -> None:
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError as e:
        raise OidcError(f"{what} is not a valid address.") from e
    if not host or not (parts.scheme == "https" or (parts.scheme == "http" and is_loopback(host))):
        raise OidcError(f"{what} must start with https://")


async def _require_fetchable(url: Any, what: str) -> None:
    if not isinstance(url, str) or not url:
        raise OidcError(f"Your provider gave no {what.lower()}.")
    _require_secure(url, what)
    try:
        await asyncio.to_thread(check_url, url, what=what)
    except BlockedUrl as e:
        raise OidcError(str(e)) from e


def normalise_issuer(raw: str) -> str:
    """The provider address as it will be saved.

    Args:
        raw: What the owner typed. A pasted discovery address is trimmed back to the issuer.

    Returns:
        The tidied address.

    Raises:
        OidcError: Not an https address (http is allowed on loopback), or it carries a sign-in, query or fragment.
    """
    issuer = raw.strip().removesuffix(DISCOVERY_PATH)
    _require_secure(issuer, "The provider address")
    if not is_plain_http_url(issuer):
        raise OidcError("Enter the provider address without a username, password, ? or #.")
    return issuer


async def discover(issuer: str) -> dict[str, Any]:
    """Read and check the provider's discovery document.

    Args:
        issuer: A normalised provider address.

    Returns:
        Only the members the sign-in uses, ready to hand to `client`.

    Raises:
        OidcError: The provider could not be read, or its document fails a check.
    """
    try:
        return await _read_discovery(issuer)
    except OidcError as e:
        # Our own message and a class name only: the underlying error's text can carry an address's query.
        logger.warning("single sign-on: discovery failed ({}): {}", type(e.__cause__ or e).__name__, e)
        raise


async def _read_discovery(issuer: str) -> dict[str, Any]:
    url = issuer.removesuffix("/") + DISCOVERY_PATH
    await _require_fetchable(url, "The provider address")
    try:
        async with httpx.AsyncClient(timeout=10, follow_redirects=False) as http:
            response = await http.get(url)
    except (httpx.HTTPError, httpx.InvalidURL) as e:
        if is_certificate_failure(e):
            raise OidcError(UNTRUSTED_CERTIFICATE) from e
        raise OidcError("Couldn't reach your provider. Check the address and try again.") from e
    if response.status_code != 200:
        raise OidcError(f"Your provider answered {response.status_code}. Check the provider address.")
    try:
        document = response.json()
    except ValueError as e:
        raise OidcError("That address is not an OpenID Connect provider.") from e
    if not isinstance(document, dict):
        raise OidcError("That address is not an OpenID Connect provider.")

    published = document.get("issuer")
    if not isinstance(published, str) or published.removesuffix("/") != issuer.removesuffix("/"):
        raise OidcError("Your provider names a different address. Enter the issuer exactly as the provider shows it.")
    metadata: dict[str, Any] = {"issuer": published}
    for key, what in (
        ("authorization_endpoint", "Authorization endpoint"),
        ("token_endpoint", "Token endpoint"),
        ("jwks_uri", "Signing key address"),
    ):
        await _require_fetchable(document.get(key), what)
        metadata[key] = document[key]
    try:
        await _require_fetchable(document.get("userinfo_endpoint"), "Userinfo endpoint")
        metadata["userinfo_endpoint"] = document["userinfo_endpoint"]
    except OidcError:
        pass  # Optional: it only supplies a display name.

    offered = document.get("id_token_signing_alg_values_supported", ["RS256"])
    offered = offered if isinstance(offered, list) else []
    algorithms = [a for a in offered if isinstance(a, str) and a in _ASYMMETRIC_ALGORITHMS]
    if not algorithms:
        raise OidcError(
            "Your provider signs with the client secret. Choose a signing key for this application, then try again."
        )
    metadata["id_token_signing_alg_values_supported"] = algorithms

    methods = document.get("token_endpoint_auth_methods_supported")
    if isinstance(methods, list) and "client_secret_post" in methods and "client_secret_basic" not in methods:
        metadata["token_endpoint_auth_method"] = "client_secret_post"
    return metadata


def client(config: SsoConfig, metadata: dict[str, Any]) -> StarletteOAuth2App:
    """The Authlib client for one provider, given what `discover` returned so it fetches no discovery of its own."""
    server_metadata = dict(metadata)
    client_kwargs: dict[str, Any] = {"scope": "openid profile", "code_challenge_method": "S256", "timeout": 15}
    if method := server_metadata.pop("token_endpoint_auth_method", None):
        client_kwargs["token_endpoint_auth_method"] = method
    return StarletteOAuth2App(
        StarletteIntegration("oidc"),
        "oidc",
        client_id=config.client_id,
        client_secret=config.client_secret,
        client_kwargs=client_kwargs,
        **server_metadata,
    )


async def redeem(app: StarletteOAuth2App, request: Request) -> dict:
    """Exchange the callback's code and verify the ID token.

    Args:
        app: The client the flow was started with.
        request: The callback request, with the flow's state in `request.session`.

    Returns:
        The token response. `token["userinfo"]` holds the verified ID-token claims.

    Raises:
        OidcError: The provider sent no ID token.
        Exception: Whatever Authlib raises for a failed state, exchange, signature or claim.
    """
    token = await app.authorize_access_token(
        request,
        claims_options={
            "iss": {"essential": True, "value": app.server_metadata["issuer"]},
            # Authlib alone accepts a token for another audience when `azp` names us.
            "aud": {"essential": True, "value": app.client_id},
            "sub": {"essential": True},
        },
    )
    # Without an `id_token` Authlib adds no `userinfo`, and leaves whatever the provider put under that name.
    if not token.get("id_token") or not token.get("userinfo"):
        raise OidcError("Your provider sent no ID token.")
    return token


async def display_name(app: StarletteOAuth2App, token: dict) -> str:
    """What to call the connected account. Shown to the owner, never used to decide who may sign in."""
    claims = token["userinfo"]
    if name := _name_in(claims):
        return name
    # Authelia leaves both names out of the ID token.
    if "userinfo_endpoint" in app.server_metadata:
        try:
            info = await app.userinfo(token=token)
            if info.get("sub") == claims["sub"] and (name := _name_in(info)):
                return name
        except Exception as e:
            logger.debug("single sign-on: userinfo not read ({})", type(e).__name__)
    return "your account"


def _name_in(claims: dict) -> str | None:
    for key in ("preferred_username", "name"):
        value = claims.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None
