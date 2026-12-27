"""Value types shared by assistant authentication and authorization."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Capability(StrEnum):
    """One independently enforceable assistant permission."""

    INSTANCE_READ = "instance.read"
    CONFIG_READ = "config.read"
    CATALOG_READ = "catalog.read"
    PEOPLE_READ = "people.read"
    ACTIVITY_READ = "activity.read"
    CHANGES_PREPARE = "changes.prepare"
    HISTORY_USE = "history.use"
    HISTORY_PROVIDERS = "history.providers"
    HISTORY_EXPORT = "history.export"
    ROWS_CREATE = "rows.create"
    ROWS_UPDATE = "rows.update"
    ROWS_ACTIVATE = "rows.activate"
    ROWS_DELETE = "rows.delete"
    AUDIENCES_WRITE = "audiences.write"
    THEMES_WRITE = "themes.write"
    SEASONS_WRITE = "seasons.write"
    CONFIG_WRITE = "config.write"
    PEOPLE_WRITE = "people.write"
    SCHEDULES_WRITE = "schedules.write"
    CONNECTIONS_MANAGE = "connections.manage"
    RUNS_PREVIEW = "runs.preview"
    RUNS_EXECUTE = "runs.execute"
    JOBS_CANCEL = "jobs.cancel"
    AI_GENERATE = "ai.generate"
    REQUESTS_READ = "requests.read"
    REQUESTS_MANAGE = "requests.manage"
    REQUESTS_SEND = "requests.send"
    MAINTENANCE_EXECUTE = "maintenance.execute"
    SECRETS_READ = "secrets.read"
    GRANTS_MANAGE = "grants.manage"


RESERVED_OWNER_CAPABILITIES = frozenset({Capability.SECRETS_READ, Capability.GRANTS_MANAGE})
ASSISTANT_CAPABILITIES = frozenset(Capability) - RESERVED_OWNER_CAPABILITIES


#: The client of the one built-in grant behind the Ask Shortlist panel. No app or credential may use it.
ASK_CLIENT_ID = "shortlist:ask"


@dataclass(frozen=True, slots=True)
class GrantContext:
    """Authenticated assistant principal passed to application services."""

    grant_id: str
    owner_account_id: int
    client_id: str
    name: str
    access_role: str
    capabilities: frozenset[Capability]
    revision: int
    expires_at: datetime | None = None
    #: The service endpoints configured when the grant was loaded; nothing else may be contacted.
    destination_ids: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class GrantSummary:
    """Owner-facing grant facts without bearer credential material."""

    context: GrantContext
    created_at: datetime
    updated_at: datetime
    revoked_at: datetime | None = None
    last_used_at: datetime | None = None
    local_credential_count: int = 0


@dataclass(frozen=True, slots=True)
class StoredGrantIdentity:
    """Backend-only persisted identity used for trusted approval and run rechecks."""

    grant_id: str
    owner_account_id: int
    client_id: str
    revision: int


@dataclass(frozen=True, slots=True)
class ResourceSelection:
    """The bounded resources an operation resolved server-side."""

    setting_groups: frozenset[str] = frozenset()
    destination_ids: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class VerifiedOAuthToken:
    """Opaque access-token facts established from server-side state."""

    grant: GrantContext
    token_id: int
    issuer: str
    client_id: str
    scopes: frozenset[str]
    resource: str
    expires_at: datetime
    issued_at: datetime
    claims: dict = field(default_factory=dict)
