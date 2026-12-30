"""Guards for URLs the SERVER fetches on a user's say-so (SSRF).

Shortlist is a self-hosted Docker app, so the usual SSRF advice — block RFC1918, block loopback —
would break the entire product. Pointing at `http://192.168.1.50:32400`, `http://plex:32400`,
`http://localhost:11434` IS the normal configuration. A private-IP blocklist here would be a
security control that makes the app unusable, which is not a security control.

So this blocks only what is never a legitimate Plex / Tautulli / Radarr / Sonarr / Ollama target:

* **Cloud instance-metadata endpoints.** `169.254.169.254` and friends hand out IAM credentials to
  anything that can make an HTTP request from the instance. Nobody runs a media server there.
* **Non-HTTP schemes.** `file://`, `gopher://`, `ftp://` — protocol smuggling, local file reads.
* **Redirects**, at the call site: a permitted host can 302 to a blocked one, so the checks here are
  worthless unless the caller also refuses to follow redirects.

The result is narrow on purpose. It closes the "reach the metadata service" and "read a local file"
classes without touching the LAN addressing every self-hosted install depends on.

The check covers what a name resolves to when it is checked. A name repointed afterwards is not
covered: the fetch resolves it again.
"""

from __future__ import annotations

import ipaddress
import re
import socket
from urllib.parse import urlsplit

# Link-local (169.254.0.0/16, fe80::/10) carries the cloud metadata services: AWS, GCP, Azure, DO and
# Oracle all use 169.254.169.254. Alibaba uses 100.100.100.200. The IPv6 metadata addresses sit in the
# unique-local range that home and Docker networks use, so they are blocked one host at a time.
_BLOCKED_NETS = (
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("fd00:ec2::254/128"),  # AWS
    ipaddress.ip_network("fd20:ce::254/128"),  # Google Cloud
    ipaddress.ip_network("fd00:c1::a9fe:a9fe/128"),  # Oracle Cloud
)

# IPv6 ranges whose last 32 bits are an IPv4 address: IPv4-compatible and NAT64.
_IPV4_IN_LOW_BITS = (ipaddress.ip_network("::/96"), ipaddress.ip_network("64:ff9b::/96"))

# RFC 1918 and IPv6 private ranges, link-local, and the range Tailscale and carrier NAT hand out.
_HOME_NETS = tuple(
    ipaddress.ip_network(net)
    for net in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "169.254.0.0/16",
        "fc00::/7",
        "fe80::/10",
    )
)
_NUMERIC_HOST = re.compile(r"\d+|0x[0-9a-f]*", re.IGNORECASE)
_HOME_SUFFIXES = (".local", ".lan", ".home", ".internal", ".home.arpa", ".ts.net")

ALLOWED_SCHEMES = ("http", "https")


class BlockedUrl(ValueError):
    """A URL the server refuses to fetch on a user's behalf."""


def is_loopback(host: str | None) -> bool:
    """Whether ``host`` names this machine, where plain http is as private as https."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host or "").is_loopback
    except ValueError:
        return False


def is_home_network(host: str | None) -> bool:
    """Whether ``host`` can only be this machine or one on the owner's own network.

    Names are judged by their spelling and never looked up, so the answer cannot change with DNS.
    """
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        # A name with no dot is a machine or Docker service name, unless it is a whole IPv4 address as one number.
        if "." not in host:
            return not _NUMERIC_HOST.fullmatch(host)
        return host.lower().endswith(_HOME_SUFFIXES)
    return address.is_loopback or any(address in net for net in _HOME_NETS)


def has_unsafe_characters(value: str) -> bool:
    """Whether ``value`` holds a backslash, whitespace or a control character.

    Python, browsers and HTTP libraries split such an address differently, so the host that was checked need not
    be the host that is reached.
    """
    return any(char == "\\" or char.isspace() or not char.isprintable() for char in value)


def is_plain_http_url(value: str) -> bool:
    """Whether ``value`` is an absolute http(s) address with no username, password, query or fragment."""
    try:
        parts = urlsplit(value)
    except ValueError:  # an unclosed IPv6 bracket
        return False
    return (
        parts.scheme in ALLOWED_SCHEMES
        and bool(parts.hostname)
        and not (parts.username or parts.password or parts.query or parts.fragment)
    )


def _embedded_ipv4(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address ``address`` is another spelling of, if it is one."""
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if any(address in net for net in _IPV4_IN_LOW_BITS):
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def _is_blocked_ip(host: str) -> bool:
    """Is this an address we refuse to fetch, resolving a hostname if needed?

    A hostname is resolved because `metadata.google.internal` and any attacker-controlled DNS name
    can point at the metadata address. Resolution failure is NOT a block: the host may simply be
    down or not yet reachable, and refusing to save a URL because it does not resolve would make a
    broken connection unfixable from the UI.
    """
    candidates: list[str] = [host]
    try:
        ipaddress.ip_address(host)
    except ValueError:
        try:
            candidates = [info[4][0] for info in socket.getaddrinfo(host, None)]
        except OSError:
            return False  # unresolvable — let the request fail on its own terms
    for candidate in candidates:
        try:
            address = ipaddress.ip_address(candidate)
        except ValueError:
            continue
        # `::ffff:169.254.169.254` is the metadata address to the OS but is not "in" an IPv4 network.
        if isinstance(address, ipaddress.IPv6Address):
            address = _embedded_ipv4(address) or address
        if any(address in net for net in _BLOCKED_NETS):
            return True
    return False


def check_url(url: str, *, what: str = "That address") -> None:
    """Raise ``BlockedUrl`` if the server must not fetch ``url``.

    Deliberately permissive about private/loopback addresses — see the module docstring. Call this
    before any request built from a user-supplied URL, and pass ``follow_redirects=False`` on that
    request, or a permitted host can bounce you to a blocked one.
    """
    invalid = f"{what} is not a valid address."
    url = (url or "").strip()
    if has_unsafe_characters(url):  # before `urlsplit`, which drops tabs and newlines
        raise BlockedUrl(invalid)
    try:
        parts = urlsplit(url)
        _ = parts.port  # parsed on access: a non-numeric or out-of-range port raises here
    except ValueError as e:
        raise BlockedUrl(invalid) from e
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise BlockedUrl(f"{what} must start with http:// or https://")
    if not parts.hostname:
        raise BlockedUrl(f"{what} has no host")
    try:
        blocked = _is_blocked_ip(parts.hostname)
    except ValueError as e:  # UnicodeError: a host name the resolver cannot encode
        raise BlockedUrl(invalid) from e
    if blocked:
        raise BlockedUrl(
            f"{what} points at a cloud metadata address, which Shortlist will not request. "
            "Use your media server's own address."
        )
