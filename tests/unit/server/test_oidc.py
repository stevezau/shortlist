"""The single sign-on provider rules: which addresses are accepted, and every discovery document that is refused."""

from __future__ import annotations

import asyncio
import datetime
import ipaddress
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from shortlist.server.oidc import OidcError, client, discover, normalise_issuer
from shortlist.server.sso_store import SsoConfig
from tests.fakes.fake_oidc import FakeOidc
from tests.log_support import captured_messages

SIGNING_KEY_MESSAGE = (
    "Your provider signs with the client secret. Choose a signing key for this application, then try again."
)


@pytest.fixture
def provider():
    with FakeOidc() as running:
        yield running


def _discover(issuer: str) -> dict:
    return asyncio.run(discover(issuer))


@pytest.fixture
def untrusted_https(tmp_path):
    """A provider address whose certificate nothing trusts: self-signed, on loopback."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
        .sign(key, hashes.SHA256())
    )
    pem = tmp_path / "server.pem"
    pem.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(pem)
    server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
    server.handle_error = lambda *_: None  # the client hanging up mid-handshake is the point
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    yield f"https://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


class TestNormaliseIssuer:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("  https://auth.example.com  ", "https://auth.example.com"),
            ("https://auth.example.com/application/o/app/", "https://auth.example.com/application/o/app/"),
            ("https://auth.example.com/.well-known/openid-configuration", "https://auth.example.com"),
            ("http://localhost:9000/o", "http://localhost:9000/o"),
            ("http://127.0.0.1:9000", "http://127.0.0.1:9000"),
            ("http://[::1]:9000", "http://[::1]:9000"),
        ],
    )
    def test_an_acceptable_address_is_tidied(self, raw: str, expected: str):
        assert normalise_issuer(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "",
            "auth.example.com",
            "http://auth.example.com",
            "http://192.168.1.10:9000",
            "http://localhost.example.com",
            "ftp://auth.example.com",
            "https://",
            "https://user:password@auth.example.com",
            "https://auth.example.com?x=1",
            "https://auth.example.com#x",
            "https://[::1",
        ],
    )
    def test_anything_else_is_refused(self, raw: str):
        with pytest.raises(OidcError):
            normalise_issuer(raw)


class TestDiscover:
    def test_a_certificate_that_is_not_trusted_says_so_and_is_logged(self, untrusted_https: str):
        with captured_messages() as lines, pytest.raises(OidcError) as refused:
            _discover(untrusted_https)

        assert str(refused.value) == (
            "Shortlist doesn't trust your provider's certificate. See SSL_CERT_FILE in the single sign-on guide."
        )
        assert any("discovery failed (ConnectError)" in line for line in lines), lines

    def test_a_refused_document_is_logged(self, provider: FakeOidc):
        provider.metadata_status = 404

        with captured_messages() as lines, pytest.raises(OidcError):
            _discover(provider.issuer)

        assert any("discovery failed (OidcError)" in line for line in lines), lines

    def test_keeps_only_what_the_sign_in_needs(self, provider: FakeOidc):
        provider.metadata = {"client_id": "someone-else", "verify": False}

        metadata = _discover(provider.issuer)

        assert set(metadata) == {
            "issuer",
            "authorization_endpoint",
            "token_endpoint",
            "jwks_uri",
            "userinfo_endpoint",
            "id_token_signing_alg_values_supported",
        }
        assert metadata["id_token_signing_alg_values_supported"] == ["RS256"]

    @pytest.mark.parametrize("ours", ["", "/"])
    def test_one_trailing_slash_is_ignored_and_the_providers_own_value_kept(self, provider: FakeOidc, ours: str):
        assert _discover(provider.issuer.rstrip("/") + ours)["issuer"] == provider.issuer

    def test_a_missing_algorithm_list_means_rs256(self, provider: FakeOidc):
        provider.metadata = {"id_token_signing_alg_values_supported": None}

        assert _discover(provider.issuer)["id_token_signing_alg_values_supported"] == ["RS256"]

    def test_every_asymmetric_algorithm_is_kept_and_nothing_else(self, provider: FakeOidc):
        offered = ["none", "HS256", "RS512", "PS256", "ES256", "EdDSA", "HS512", "RSA-made-up", 7]
        provider.metadata = {"id_token_signing_alg_values_supported": offered}

        metadata = _discover(provider.issuer)

        assert metadata["id_token_signing_alg_values_supported"] == ["RS512", "PS256", "ES256", "EdDSA"]

    @pytest.mark.parametrize("offered", [["HS256"], ["none"], [], "RS256", 7])
    def test_a_provider_that_only_signs_with_the_secret_is_refused(self, provider: FakeOidc, offered):
        provider.metadata = {"id_token_signing_alg_values_supported": offered}

        with pytest.raises(OidcError) as refused:
            _discover(provider.issuer)

        assert str(refused.value) == SIGNING_KEY_MESSAGE

    def test_post_authentication_is_chosen_when_it_is_the_only_one_listed(self, provider: FakeOidc):
        provider.metadata = {"token_endpoint_auth_methods_supported": ["client_secret_post"]}

        metadata = _discover(provider.issuer)

        assert metadata["token_endpoint_auth_method"] == "client_secret_post"
        app = client(SsoConfig(provider.issuer, "id", "secret"), metadata)
        assert app.client_kwargs["token_endpoint_auth_method"] == "client_secret_post"

    def test_the_client_asks_for_pkce_and_fetches_no_discovery_of_its_own(self, provider: FakeOidc):
        app = client(SsoConfig(provider.issuer, "id", "secret"), _discover(provider.issuer))

        assert app.client_kwargs == {"scope": "openid profile", "code_challenge_method": "S256", "timeout": 15}
        assert app.server_metadata["issuer"] == provider.issuer

    @pytest.mark.parametrize("status", [302, 404, 500])
    def test_anything_but_a_200_is_refused_and_no_redirect_is_followed(self, provider: FakeOidc, status: int):
        provider.metadata_status = status

        with pytest.raises(OidcError):
            _discover(provider.issuer)

        assert "/elsewhere" not in provider.requests

    @pytest.mark.parametrize("body", [b"<html>sign in</html>", b"[]", b'"text"'])
    def test_a_body_that_is_not_a_json_object_is_refused(self, provider: FakeOidc, body: bytes):
        provider.metadata_body = body

        with pytest.raises(OidcError):
            _discover(provider.issuer)

    @pytest.mark.parametrize("issuer", [None, 7, "https://someone-else.example.com"])
    def test_a_document_for_another_issuer_is_refused(self, provider: FakeOidc, issuer):
        provider.metadata = {"issuer": issuer}

        with pytest.raises(OidcError):
            _discover(provider.issuer)

    @pytest.mark.parametrize("endpoint", ["authorization_endpoint", "token_endpoint", "jwks_uri"])
    @pytest.mark.parametrize(
        "value", [None, 7, "http://provider.example.com/x", "file:///etc/passwd", "https://169.254.169.254/x"]
    )
    def test_a_missing_or_unsafe_endpoint_is_refused(self, provider: FakeOidc, endpoint: str, value):
        provider.metadata = {endpoint: value}

        with pytest.raises(OidcError):
            _discover(provider.issuer)

    def test_an_unsafe_userinfo_endpoint_is_dropped(self, provider: FakeOidc):
        provider.metadata = {"userinfo_endpoint": "https://169.254.169.254/x"}

        assert "userinfo_endpoint" not in _discover(provider.issuer)

    def test_a_blocked_issuer_is_never_requested(self):
        with pytest.raises(OidcError, match="metadata address"):
            _discover("https://169.254.169.254")

    def test_an_unreachable_provider_is_refused(self):
        with pytest.raises(OidcError, match="Couldn't reach"):
            _discover("http://127.0.0.1:1")

    @pytest.mark.parametrize("issuer", ["https://auth.example.com:99999", "https://auth\x00.example.com"])
    def test_a_malformed_address_is_refused_rather_than_crashing(self, issuer: str):
        with pytest.raises(OidcError):
            _discover(issuer)

    def test_a_host_name_the_resolver_cannot_encode_is_refused_as_invalid(self, monkeypatch: pytest.MonkeyPatch):
        blocked_lookup = socket.getaddrinfo  # tests/conftest.py fails every lookup off this machine

        def lookup(host, *args, **kwargs):
            host.encode("idna")  # the real resolver does this first, and raises UnicodeError on an empty label
            return blocked_lookup(host, *args, **kwargs)

        monkeypatch.setattr(socket, "getaddrinfo", lookup)

        with pytest.raises(OidcError, match="not a valid address"):
            _discover("https://auth..example.com")
