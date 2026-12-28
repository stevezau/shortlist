"""Authorization contracts for transaction-owned assistant changes."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime
from typing import Protocol

from sqlalchemy.orm import Session

from shortlist.server.assistant_auth import Capability, GrantContext, ResourceSelection, require_authorized
from shortlist.server.assistant_auth.types import ASK_CLIENT_ID
from shortlist.server.services.setup.linked_server import linked_server


class ChangeError(ValueError):
    """A stable, safe error suitable for the assistant tool boundary."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def dispatch_enabled(state, client_id: str) -> bool:
    """Whether queued work of this client may still go out: MCP is on, or the owner asked for it in the app."""
    return getattr(state, "assistant_auth", None) is not None or client_id == ASK_CLIENT_ID


class Principal(Protocol):
    grant_id: str
    owner_account_id: int
    client_id: str
    revision: int


def owns(principal: Principal, record: object) -> bool:
    """Whether a stored change, operation or run actor belongs to this connection."""
    keys = ("grant_id", "client_id", "owner_account_id")
    if isinstance(record, dict):
        return all(record[key] == getattr(principal, key) for key in keys)
    return all(getattr(record, key) == getattr(principal, key) for key in keys)


@dataclass(frozen=True)
class AccessRequirements:
    """The union of capabilities and resolved resources a domain operation needs."""

    capabilities: tuple[str, ...] = ()
    row_ids: tuple[int, ...] = ()
    # Connections are not restricted by row, person or library: those and the ``dynamic_`` flags record what a
    # change affects, for the owner's review. Only setting groups and destinations are checked.
    person_ids: tuple[int, ...] = ()
    library_keys: tuple[str, ...] = ()
    setting_groups: tuple[str, ...] = ()
    destination_ids: tuple[str, ...] = ()
    dynamic_rows: bool = False
    dynamic_audience: bool = False
    dynamic_libraries: bool = False
    requires_approval: bool = False

    @classmethod
    def from_stored(cls, stored: dict) -> AccessRequirements:
        """Read saved requirements, ignoring fields an earlier version recorded."""
        return cls(**{item.name: stored[item.name] for item in fields(cls) if item.name in stored})

    def selection(self) -> ResourceSelection:
        """Translate the exact domain targets into the shared auth policy's selection."""
        return ResourceSelection(
            setting_groups=frozenset(self.setting_groups),
            destination_ids=frozenset(self.destination_ids),
        )


class AuthorizationPolicy(Protocol):
    """Identity checks run in the mutation transaction; effect checks cannot widen identity."""

    def current_grant(self, session: Session, principal: Principal, now: datetime) -> GrantContext: ...

    def authorize(self, grant: GrantContext, requirements: AccessRequirements) -> None: ...


class AuthGrantPolicy:
    """Use the same current-grant and resource policy as assistant authentication."""

    def current_grant(self, session: Session, principal: Principal, now: datetime) -> GrantContext:
        from shortlist.server.assistant_auth.repository import require_current_grant_in_session

        try:
            server = linked_server(session)
            owner_id = server.owner_account_id if server else None
            if owner_id is None:
                raise ChangeError("missing_permission", "The installation must have a verified owner.")
            return require_current_grant_in_session(session, principal, now=now, current_owner_account_id=owner_id)
        except PermissionError as exc:
            raise ChangeError("missing_permission", "This assistant connection is no longer authorized.") from exc

    def authorize(self, grant: GrantContext, requirements: AccessRequirements) -> None:
        try:
            require_authorized(
                grant, (Capability(value) for value in requirements.capabilities), requirements.selection()
            )
        except (PermissionError, ValueError) as exc:
            raise ChangeError("missing_permission", "The connection does not authorize these effects.") from exc
