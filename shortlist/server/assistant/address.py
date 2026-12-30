"""The address AI assistants reach Shortlist at: the one the owner saved, or `SHORTLIST_MCP_URL`, which wins.

It is always an address the owner gave. A request's `Host` or forwarding headers never set it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from urllib.parse import urlsplit

from pydantic import AnyHttpUrl, ValidationError

from shortlist.server.assistant_auth.runtime import AssistantAuthSettings
from shortlist.server.net_guard import has_unsafe_characters, is_home_network, is_plain_http_url

URL_ENV = "SHORTLIST_MCP_URL"

_DEFAULT_PORTS = {"http": 80, "https": 443}
# The app puts the address in a command to paste in a terminal, so a host name holds nothing a shell would act on.
_HOST = re.compile(r"[a-z0-9._-]+|[0-9a-f:.]+")


class AddressError(ValueError):
    """An address assistants cannot use, in words for the owner."""


def normalise_address(raw: str, *, base_path: str) -> str:
    """The address an owner typed, as it will be saved.

    Args:
        raw: The address they open Shortlist at. A pasted `/mcp` address is trimmed back to it.
        base_path: The subpath Shortlist is served from, or "".

    Returns:
        The address with no trailing slash, spelled as a client's `Host` header spells it.

    Raises:
        AddressError: it is not a web address, is plain http outside the home network, or misses the subpath.
    """
    address = raw.strip().rstrip("/").removesuffix("/mcp")
    not_an_address = AddressError(
        "Enter the address you open Shortlist at, such as https://films.example.com or http://192.168.1.20:5959."
    )
    if len(address) > 500 or not address.isascii() or has_unsafe_characters(address) or not is_plain_http_url(address):
        raise not_an_address
    parts = urlsplit(address)
    try:
        port = parts.port
    except ValueError as error:  # not a number, or out of range
        raise not_an_address from error
    if not _HOST.fullmatch(parts.hostname):
        raise not_an_address
    if parts.scheme == "http" and not is_home_network(parts.hostname):
        raise AddressError(
            "Use an https:// address. An http:// one only works on your home network, such as http://192.168.1.20:5959."
        )
    if parts.path != base_path:
        raise AddressError(
            f"Shortlist runs under {base_path}, so its address has to end with that."
            if base_path
            else "Enter the address with nothing after the host name and port."
        )
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    shown_port = "" if port in (None, _DEFAULT_PORTS[parts.scheme]) else f":{port}"
    saved = f"{parts.scheme}://{host}{shown_port}{base_path}"
    try:
        AnyHttpUrl(saved)  # the MCP SDK reads it as one, and refuses hosts such as 192.168.1.300
    except ValidationError as error:
        raise not_an_address from error
    return saved


def settings_for_address(address: str, *, base_path: str) -> AssistantAuthSettings:
    """Assistant access at a saved address; off when there is none."""
    if not address:
        return AssistantAuthSettings(enabled=False, issuer="", resource="")
    address = normalise_address(address, base_path=base_path)
    return AssistantAuthSettings(enabled=True, issuer=f"{address}/assistant/oauth", resource=f"{address}/mcp")


def container_url(environ: Mapping[str, str]) -> str:
    """The `/mcp` address the container setting gives, or "" when it is unset."""
    return environ.get(URL_ENV, "").strip().rstrip("/")


def settings_from_environment(environ: Mapping[str, str], *, base_path: str) -> AssistantAuthSettings:
    """Assistant access as the container setting has it; off when it is unset."""
    resource = container_url(environ)
    if not resource:
        return AssistantAuthSettings(enabled=False, issuer="", resource="")
    if urlsplit(resource).path != f"{base_path}/mcp":
        raise ValueError(f"{URL_ENV} must end with APP_BASE_PATH followed by /mcp")
    settings = AssistantAuthSettings(
        enabled=True, issuer=resource.removesuffix("/mcp") + "/assistant/oauth", resource=resource
    )
    settings.validate()
    return settings
