"""Explicit runtime wiring contract for the main FastAPI application."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlsplit

from sqlalchemy.orm import sessionmaker

from shortlist.server.assistant_auth.credentials import CredentialHasher
from shortlist.server.assistant_auth.oauth import OAuthService
from shortlist.server.assistant_auth.repository import AssistantAuthRepository
from shortlist.server.assistant_auth.verifier import AssistantTokenVerifier
from shortlist.server.net_guard import is_home_network, is_plain_http_url


@dataclass(frozen=True, slots=True)
class AssistantAuthSettings:
    """Opt-in canonical URLs; request headers never alter these values. Off as it comes."""

    enabled: bool = False
    issuer: str = ""
    resource: str = ""

    def validate(self) -> None:
        """Reject ambiguous or unsafe canonical OAuth URLs."""
        if not self.enabled:
            return
        for label, value in (("issuer", self.issuer), ("resource", self.resource)):
            if not is_plain_http_url(value):
                raise ValueError(
                    f"assistant OAuth {label} must be an absolute HTTP URL without user information, query or fragment"
                )
            parsed = urlsplit(value)
            if parsed.scheme == "http" and not is_home_network(parsed.hostname):
                raise ValueError(f"assistant OAuth {label} requires HTTPS outside your home network")
        if self.issuer.endswith("/"):
            raise ValueError("assistant OAuth issuer must not end with a slash")


@dataclass(frozen=True, slots=True)
class AssistantAuthRuntime:
    """Objects the main application mounts or passes to MCP."""

    repository: AssistantAuthRepository
    oauth: OAuthService
    token_verifier: AssistantTokenVerifier


def build_assistant_auth_runtime(
    *,
    sessions: sessionmaker,
    credential_hash_key: bytes,
    settings: AssistantAuthSettings,
) -> AssistantAuthRuntime | None:
    """Build assistant auth only when the owner enabled the feature."""
    settings.validate()
    if not settings.enabled:
        return None
    repository = AssistantAuthRepository(sessions, CredentialHasher(credential_hash_key))
    oauth = OAuthService(repository, issuer=settings.issuer, resource=settings.resource)
    return AssistantAuthRuntime(
        repository=repository,
        oauth=oauth,
        token_verifier=AssistantTokenVerifier(oauth),
    )
