"""The mail server for an address: our own table, else Mozilla's public list.

Only the domain ever leaves this server, and only an encrypted mail server is ever suggested.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from xml.parsers import expat

import httpx
from loguru import logger

from shortlist.server.services.email import microsoft, providers, transport

AUTOCONFIG_URL = "https://autoconfig.thunderbird.net/v1.1/"
TIMEOUT_S = 5.0
MAX_BYTES = 64 * 1024

_DOMAIN = re.compile(
    r"(?=.{4,253}\Z)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+([a-z]{2,63}|xn--[a-z0-9-]{1,59})",
)
_SOCKETS = {"SSL": "tls", "STARTTLS": "starttls"}
_PASSWORD_SIGN_IN = {"password-cleartext", "password-encrypted", "plain", "secure"}


def server_for(address: str) -> dict | None:
    """``{server, port, security, username}`` for an address, or None when it is not known.

    ``provider`` is added when the address belongs to one with its own form, or one that takes no password while
    its sign-in is not offered (the server fields are then blank).
    """
    address = address.strip()
    if not transport.is_mail_address(address):
        return None
    local, _, domain = address.rpartition("@")
    domain = domain.lower()
    if not _DOMAIN.fullmatch(domain):
        return None
    provider = providers.by_domain(domain)
    if provider is not None:
        if provider.how == "sign_in":  # it takes no password, so there is no server to type one for
            if microsoft.CLIENT_ID:
                return None
            return {"server": "", "port": 0, "security": "", "username": "", "provider": provider.id}
        return {
            "server": provider.host,
            "port": provider.port,
            "security": provider.security,
            "username": address,
            "provider": provider.id,
        }
    try:
        body = _fetch(domain)
        if body is None:
            return None
        return _first_server(_parse(body), address, local, domain)
    except Exception as e:
        # The type only: the request's own message holds the domain.
        logger.debug("email: the mail server could not be looked up ({})", type(e).__name__)
        return None


def _fetch(domain: str) -> bytes | None:
    deadline = time.monotonic() + TIMEOUT_S
    body = b""
    with httpx.stream("GET", AUTOCONFIG_URL + domain, timeout=TIMEOUT_S, follow_redirects=False) as response:
        if response.status_code != 200:
            return None
        for chunk in response.iter_bytes():
            body += chunk
            # The timeout is per read, so a slow trickle needs its own limit.
            if len(body) > MAX_BYTES or time.monotonic() > deadline:
                return None
    return body


def _parse(body: bytes) -> ET.Element:
    """The XML, refusing any DOCTYPE: entities are only declared in one, and they can expand without limit."""

    def refuse(*_: object) -> None:
        raise ValueError("a DOCTYPE is not accepted")

    builder = ET.TreeBuilder()
    parser = expat.ParserCreate()
    parser.StartDoctypeDeclHandler = refuse
    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data
    parser.Parse(body, True)
    return builder.close()


def _first_server(root: ET.Element, address: str, local: str, domain: str) -> dict | None:
    def filled(value: str) -> str:
        for name, with_ in (("%EMAILADDRESS%", address), ("%EMAILLOCALPART%", local), ("%EMAILDOMAIN%", domain)):
            value = value.replace(name, with_)
        return value.strip()

    for server in root.iter("outgoingServer"):
        security = _SOCKETS.get((server.findtext("socketType") or "").strip())
        sign_in = {(a.text or "").strip() for a in server.findall("authentication")}
        if server.get("type") != "smtp" or security is None or not sign_in & _PASSWORD_SIGN_IN:
            continue
        host = filled(server.findtext("hostname") or "")
        port = int(server.findtext("port") or 0)
        if not 1 <= port <= 65535:
            continue
        transport.check_mail_host(host)
        username = filled(server.findtext("username") or "%EMAILADDRESS%")
        return {"server": host, "port": port, "security": security, "username": username}
    return None
