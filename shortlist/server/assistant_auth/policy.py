"""Access role ceilings and fail-closed authorization."""

from __future__ import annotations

from collections.abc import Iterable

from shortlist.server.assistant_auth.types import Capability, GrantContext, ResourceSelection


class AuthorizationDenied(PermissionError):
    """The authenticated assistant grant does not authorize an operation."""


_VIEW_CAPABILITIES = frozenset(
    {
        Capability.INSTANCE_READ,
        Capability.CONFIG_READ,
        Capability.CATALOG_READ,
        Capability.PEOPLE_READ,
        Capability.ACTIVITY_READ,
        Capability.HISTORY_USE,
        Capability.HISTORY_EXPORT,
        Capability.REQUESTS_READ,
    }
)

# Listed one by one so that a new capability is never granted by default. AI generation is absent: it spends money,
# so the owner approves each row or setting that turns it on. Starting a run of rows already set up needs no approval.
_MANAGE_CAPABILITIES = _VIEW_CAPABILITIES | {
    Capability.CHANGES_PREPARE,
    Capability.HISTORY_PROVIDERS,
    Capability.ROWS_CREATE,
    Capability.ROWS_UPDATE,
    Capability.ROWS_ACTIVATE,
    Capability.ROWS_DELETE,
    Capability.AUDIENCES_WRITE,
    Capability.THEMES_WRITE,
    Capability.SEASONS_WRITE,
    Capability.CONFIG_WRITE,
    Capability.PEOPLE_WRITE,
    Capability.SCHEDULES_WRITE,
    Capability.CONNECTIONS_MANAGE,
    Capability.RUNS_PREVIEW,
    Capability.RUNS_EXECUTE,
    Capability.JOBS_CANCEL,
    Capability.REQUESTS_MANAGE,
    Capability.REQUESTS_SEND,
    Capability.MAINTENANCE_EXECUTE,
}


def basic_role_capabilities(role: str) -> set[Capability]:
    """Return the closed authority ceiling for an access role."""
    if role == "view":
        return set(_VIEW_CAPABILITIES)
    if role == "manage":
        return set(_MANAGE_CAPABILITIES)
    raise ValueError("invalid basic access role")


def require_authorized(
    grant: GrantContext,
    required: Iterable[Capability],
    resources: ResourceSelection | None = None,
) -> None:
    """Raise unless a grant covers every capability and resolved resource.

    Args:
        grant: Authenticated named assistant connection.
        required: Union of capabilities derived from the operation's real effects.
        resources: Setting groups and destinations resolved by server application code.

    Raises:
        AuthorizationDenied: The grant lacks a capability, or a resource is outside what it may reach.
    """
    required_set = set(required)
    if not basic_role_capabilities(grant.access_role).issuperset(required_set):
        raise AuthorizationDenied("the selected access role does not permit this operation")
    missing = required_set - grant.capabilities
    if missing:
        names = ", ".join(sorted(capability.value for capability in missing))
        raise AuthorizationDenied(f"missing permission: {names}")
    if resources is None:
        return

    from shortlist.server.catalogs.settings import get_settings_catalog

    if resources.setting_groups - {setting.group.value for setting in get_settings_catalog()}:
        raise AuthorizationDenied("setting group is outside this grant")
    if resources.destination_ids - grant.destination_ids:
        raise AuthorizationDenied("destination is outside this grant")
