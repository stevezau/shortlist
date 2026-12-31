"""E2E: a title a friend adds to their Watchlist is in Requests seconds later, with no wait for the half-hourly read."""

from __future__ import annotations

import ipaddress
import ssl
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from playwright.sync_api import Page, expect

from shortlist.server.services.requests import watchlist_feed
from tests.e2e.conftest import ShortlistApp
from tests.fakes.fake_plex import DEMO_REQUESTABLE, FakePlexState, FakeWatchlisted, make_fake_plextv
from tests.uvicorn_thread import UvicornThread

pytestmark = pytest.mark.e2e

LOAD = 20_000
SARAH = 201


def _certificate(directory: Path) -> tuple[Path, Path]:
    """A self-signed certificate for 127.0.0.1 and its key."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "fake plex feed")])
    now = datetime.now(UTC)
    usage = dict.fromkeys(
        ("content_commitment", "key_encipherment", "data_encipherment", "key_agreement", "crl_sign"), False
    )
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True, key_cert_sign=True, encipher_only=False, decipher_only=False, **usage
            ),
            True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), False)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = directory / "feed.pem", directory / "feed.key"
    cert_file.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    return cert_file, key_file


@pytest.fixture
def plex(reset_fake_plex: FakePlexState, tmp_path: Path, monkeypatch) -> Iterator[FakePlexState]:
    """Sarah is the owner's friend, and the Watchlist feeds are served. Ask for it before the app starts."""
    state = reset_fake_plex
    cert_file, key_file = _certificate(tmp_path)
    server = UvicornThread(make_fake_plextv(state))
    server.server.config.ssl_certfile = str(cert_file)
    server.server.config.ssl_keyfile = str(key_file)
    # A client's idle TLS connection would otherwise hold the stop open.
    server.server.config.timeout_graceful_shutdown = 1
    server.start()
    # The feed client takes only an https address, so it has to trust this one. `tests/conftest.py` has every client
    # skip loading certificates; without its override, Python's own loading is back.
    monkeypatch.setenv("SSL_CERT_FILE", str(cert_file))
    monkeypatch.delattr(ssl.SSLContext, "load_verify_locations")
    state.watchlist_feed_url = f"https://127.0.0.1:{server.port}"
    state.friends = {SARAH: "c-sarah"}
    state.watchlists = {SARAH: [FakeWatchlisted(990001, "Listed Before", 2024)]}
    for wait in ("CHECK_EVERY_S", "RETRY_S"):
        monkeypatch.setattr(watchlist_feed, wait, 1)
    yield state
    server.stop()


def test_a_title_a_friend_adds_reaches_requests_within_seconds(plex, page: Page, app: ShortlistApp):
    app.put_settings({"requests.enabled": True, "requests.watchlist_mode": "wait"})
    app.api_ok("POST", "/api/system/jobs", json={"kind": "watchlists.read"})  # everyone's list, not waiting its turn
    app.wait_for(
        lambda: app.api_ok("GET", "/api/requests/watchlists").json()["feed_checked_at"] is not None,
        "the Watchlist feeds were never read",
        20,
    )

    added = FakeWatchlisted(*DEMO_REQUESTABLE)
    plex.watchlists[SARAH] = [*plex.watchlists[SARAH], added]

    app.wait_for(
        lambda: added.title in app.api_ok("GET", "/api/requests").text, "the new title never reached Requests", 20
    )
    page.goto("/requests")
    expect(page.get_by_text(added.title).first).to_be_visible(timeout=LOAD)
