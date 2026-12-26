"""Scoped authentication and authorization for named assistant connections."""

from shortlist.server.assistant_auth.policy import AuthorizationDenied, require_authorized
from shortlist.server.assistant_auth.repository import require_current_grant_in_session
from shortlist.server.assistant_auth.types import (
    Capability,
    GrantContext,
    GrantSummary,
    ResourceSelection,
    StoredGrantIdentity,
)

__all__ = [
    "AuthorizationDenied",
    "Capability",
    "GrantContext",
    "GrantSummary",
    "ResourceSelection",
    "StoredGrantIdentity",
    "require_authorized",
    "require_current_grant_in_session",
]
