"""A stub OpenID Connect provider on a real loopback socket: discovery, authorize, token, userinfo, JWKS.

As strict as a real one about the client's side of the flow (credentials, exact redirect URI, single-use code, PKCE
S256). The attributes on `FakeOidc` make it lie about one thing at a time.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

from joserfc import jws
from joserfc.jwk import RSAKey

CLIENT_ID = "shortlist"
CLIENT_SECRET = "fake-oidc-client-secret-0123456789"
_KEY = RSAKey.generate_key(2048, parameters={"kid": "signing-key"})
_WRONG_KEY = RSAKey.generate_key(2048, parameters={"kid": "signing-key"})


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class FakeOidc:
    """One provider. Start it with `with FakeOidc() as provider:`."""

    def __init__(self) -> None:
        self.redirect_uri = "http://testserver/api/auth/sso/callback"
        self.subject = "provider-subject-owner"
        self.profile: dict[str, Any] = {"preferred_username": "steve"}
        self.userinfo_profile: dict[str, Any] = {"preferred_username": "steve-from-userinfo"}
        self.userinfo_subject: str | None = None
        #: Claims laid over the honest ID token. A value of None removes the claim.
        self.claims: dict[str, Any] = {}
        #: RS256, "none", "HS256-secret" or "HS256-public".
        self.alg = "RS256"
        self.wrong_key = False
        self.send_id_token = True
        #: Extra members of the token response, beside the honest ones.
        self.token_extra: dict[str, Any] = {}
        #: Laid over the discovery document. A value of None removes the member.
        self.metadata: dict[str, Any] = {}
        self.metadata_body: bytes | None = None
        self.metadata_status = 200
        #: Called once, on the next request for that path, before it is answered.
        self.during: dict[str, Callable[[], None]] = {}
        self.requests: list[str] = []
        self.issued: list[str] = []
        self.codes: dict[str, dict[str, str]] = {}
        self.access_tokens: set[str] = set()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.provider = self
        self.base = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.issuer = f"{self.base}/application/o/shortlist/"

    def __enter__(self) -> FakeOidc:
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *_exc) -> None:
        self._server.shutdown()
        self._server.server_close()

    def discovery(self) -> dict[str, Any]:
        document = {
            "issuer": self.issuer,
            "authorization_endpoint": f"{self.base}/authorize",
            "token_endpoint": f"{self.base}/token",
            "userinfo_endpoint": f"{self.base}/userinfo",
            "jwks_uri": f"{self.base}/jwks",
            "id_token_signing_alg_values_supported": ["RS256", "HS256"],
            "token_endpoint_auth_methods_supported": ["client_secret_basic", "client_secret_post"],
            **self.metadata,
        }
        return {key: value for key, value in document.items() if value is not None}

    def id_token(self, nonce: str) -> str:
        now = int(time.time())
        claims = {
            "iss": self.issuer,
            "sub": self.subject,
            "aud": CLIENT_ID,
            "iat": now,
            "exp": now + 300,
            "nonce": nonce,
            **self.profile,
            **self.claims,
        }
        claims = {key: value for key, value in claims.items() if value is not None}
        if self.alg == "RS256":
            key = _WRONG_KEY if self.wrong_key else _KEY
            return jws.serialize_compact({"alg": "RS256", "kid": "signing-key"}, json.dumps(claims), key)
        header = {"alg": self.alg.split("-")[0], "kid": "signing-key"}
        signing_input = f"{_b64(json.dumps(header).encode())}.{_b64(json.dumps(claims).encode())}"
        if self.alg == "none":
            return f"{signing_input}."
        secret = CLIENT_SECRET.encode() if self.alg == "HS256-secret" else _KEY.as_pem(private=False)
        return f"{signing_input}.{_b64(hmac.new(secret, signing_input.encode(), hashlib.sha256).digest())}"


class _Handler(BaseHTTPRequestHandler):
    disable_nagle_algorithm = True

    @property
    def provider(self) -> FakeOidc:
        return self.server.provider

    def log_message(self, *_args) -> None:
        pass

    def _send(self, status: int, body: bytes = b"", headers: dict[str, str] | None = None) -> None:
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", **(headers or {})}.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, payload: Any) -> None:
        self._send(status, json.dumps(payload).encode())

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        provider = self.provider
        provider.requests.append(url.path)
        provider.during.pop(url.path, lambda: None)()
        if url.path.endswith("/.well-known/openid-configuration"):
            body = provider.metadata_body
            if body is None:
                body = json.dumps(provider.discovery()).encode()
            self._send(provider.metadata_status, body, {"Location": f"{provider.base}/elsewhere"})
        elif url.path == "/authorize":
            self._authorize(dict(parse_qsl(url.query)))
        elif url.path == "/jwks":
            self._json(200, {"keys": [{**_KEY.as_dict(private=False), "use": "sig"}]})
        elif url.path == "/userinfo":
            token = self.headers.get("Authorization", "").removeprefix("Bearer ")
            if token not in provider.access_tokens:
                return self._json(401, {"error": "invalid_token"})
            self._json(200, {"sub": provider.userinfo_subject or provider.subject, **provider.userinfo_profile})
        else:
            self._json(404, {"error": "not_found"})

    def _authorize(self, query: dict[str, str]) -> None:
        provider = self.provider
        acceptable = (
            query.get("response_type") == "code"
            and query.get("client_id") == CLIENT_ID
            and query.get("redirect_uri") == provider.redirect_uri
            and query.get("code_challenge_method") == "S256"
            and query.get("code_challenge")
            and "openid" in query.get("scope", "").split()
            and query.get("state")
            and query.get("nonce")
        )
        if not acceptable:
            return self._json(400, {"error": "invalid_request"})
        code = secrets.token_urlsafe(24)
        provider.codes[code] = query
        provider.issued.append(code)
        back = urlencode({"code": code, "state": query["state"]})
        self._send(302, headers={"Location": f"{query['redirect_uri']}?{back}"})

    def _client_authenticated(self, form: dict[str, str]) -> bool:
        header = self.headers.get("Authorization", "")
        if header.startswith("Basic "):
            user, _, password = base64.b64decode(header[6:]).decode().partition(":")
            return (unquote(user), unquote(password)) == (CLIENT_ID, CLIENT_SECRET)
        return (form.get("client_id"), form.get("client_secret")) == (CLIENT_ID, CLIENT_SECRET)

    def do_POST(self) -> None:
        provider = self.provider
        provider.requests.append(self.path)
        provider.during.pop(self.path, lambda: None)()
        form = dict(parse_qsl(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode()))
        if self.path != "/token":
            return self._json(404, {"error": "not_found"})
        if not self._client_authenticated(form):
            return self._json(401, {"error": "invalid_client"})
        grant = provider.codes.pop(form.get("code", ""), None)
        challenge = _b64(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
        if (
            form.get("grant_type") != "authorization_code"
            or grant is None
            or form.get("redirect_uri") != grant["redirect_uri"]
            or challenge != grant["code_challenge"]
        ):
            return self._json(400, {"error": "invalid_grant"})
        access_token = secrets.token_urlsafe(24)
        provider.access_tokens.add(access_token)
        provider.issued.append(access_token)
        payload = {"access_token": access_token, "token_type": "Bearer", "expires_in": 300, **provider.token_extra}
        if provider.send_id_token:
            payload["id_token"] = provider.id_token(grant["nonce"])
            provider.issued.append(payload["id_token"])
        self._json(200, payload)
