"""What a View only and a Manage Shortlist connection may do."""

from __future__ import annotations

import pytest

from shortlist.server.assistant_auth import (
    AuthorizationDenied,
    Capability,
    GrantContext,
    ResourceSelection,
    require_authorized,
)
from shortlist.server.assistant_auth.policy import basic_role_capabilities

VIEW = {
    "instance.read",
    "config.read",
    "catalog.read",
    "people.read",
    "activity.read",
    "history.use",
    "history.export",
    "requests.read",
}
MANAGE = VIEW | {
    "changes.prepare",
    "history.providers",
    "rows.create",
    "rows.update",
    "rows.activate",
    "rows.delete",
    "audiences.write",
    "themes.write",
    "seasons.write",
    "config.write",
    "people.write",
    "schedules.write",
    "connections.manage",
    "runs.preview",
    "runs.execute",
    "jobs.cancel",
    "requests.manage",
    "requests.send",
    "maintenance.execute",
}


def _grant(
    role: str, capabilities: set[Capability] | None = None, destinations: set[str] | None = None
) -> GrantContext:
    return GrantContext(
        grant_id="grt_test",
        owner_account_id=42,
        client_id="client-test",
        name="Test assistant",
        access_role=role,
        capabilities=frozenset(basic_role_capabilities(role) if capabilities is None else capabilities),
        revision=1,
        destination_ids=frozenset(destinations or ()),
    )


@pytest.mark.parametrize(("role", "expected"), [("view", VIEW), ("manage", MANAGE)])
def test_each_role_has_a_closed_list_of_capabilities(role: str, expected: set[str]) -> None:
    assert {capability.value for capability in basic_role_capabilities(role)} == expected


def test_an_unknown_role_is_refused() -> None:
    with pytest.raises(ValueError, match="basic access role"):
        basic_role_capabilities("admin")


@pytest.mark.parametrize("capability", sorted(set(Capability) - {Capability(value) for value in MANAGE}))
def test_the_role_ceiling_holds_even_for_a_stored_capability(capability: Capability) -> None:
    grant = _grant("manage", set(Capability))

    with pytest.raises(AuthorizationDenied, match="access role"):
        require_authorized(grant, {capability})


def test_a_view_connection_cannot_change_anything_it_has_stored() -> None:
    grant = _grant("view", set(Capability))

    require_authorized(grant, {Capability.HISTORY_USE})
    for capability in (Capability.CHANGES_PREPARE, Capability.MAINTENANCE_EXECUTE, Capability.RUNS_EXECUTE):
        with pytest.raises(AuthorizationDenied, match="access role"):
            require_authorized(grant, {capability})


def test_a_capability_the_app_did_not_ask_for_is_missing() -> None:
    grant = _grant("manage", {Capability.INSTANCE_READ})

    with pytest.raises(AuthorizationDenied, match=r"config\.write"):
        require_authorized(grant, {Capability.CONFIG_WRITE})


def test_known_setting_groups_and_configured_destinations_are_covered() -> None:
    grant = _grant("manage", destinations={"http://localhost:8080"})

    require_authorized(
        grant,
        {Capability.CONFIG_WRITE},
        ResourceSelection(setting_groups=frozenset({"metadata"}), destination_ids=frozenset({"http://localhost:8080"})),
    )


@pytest.mark.parametrize(
    ("resources", "refusal"),
    [
        (ResourceSelection(setting_groups=frozenset({"invented"})), "setting group is outside this grant"),
        (ResourceSelection(destination_ids=frozenset({"https://elsewhere.invalid"})), "destination is outside"),
    ],
    ids=["unknown setting group", "unconfigured destination"],
)
@pytest.mark.parametrize("role", ["view", "manage"])
def test_an_unknown_setting_group_or_destination_is_refused(
    role: str, resources: ResourceSelection, refusal: str
) -> None:
    grant = _grant(role, destinations={"http://localhost:8080"})

    with pytest.raises(AuthorizationDenied, match=refusal):
        require_authorized(grant, {Capability.CONFIG_READ}, resources)
