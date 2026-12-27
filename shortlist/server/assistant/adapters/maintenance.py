"""Closed, approval-gated maintenance plans over existing owned resources."""

from __future__ import annotations

from typing import Literal

from loguru import logger
from pydantic import Field, model_validator
from sqlalchemy import select

from shortlist.engine.models import LABEL_PREFIX
from shortlist.server.assistant.changes import (
    AccessRequirements,
    ChangeError,
    DomainPlan,
    DomainResult,
    EffectIntent,
    convergence_effect,
    fingerprint,
)
from shortlist.server.assistant.contracts import StrictModel
from shortlist.server.assistant.snapshots import people_snapshot, settings_revision, snapshot, table_snapshot
from shortlist.server.assistant_auth import Capability
from shortlist.server.catalogs.templates import ROW_INPUT_DEFAULTS
from shortlist.server.db.models import Collection, Server, User
from shortlist.server.services.convergence import cache_invalidate_step, reconcile_step, schedule_rebuild_step
from shortlist.server.services.rows import title_clashes
from shortlist.server.services.rows.views import row_display_name
from shortlist.server.services.setup.workflow import (
    PLEX_READ_FAILED,
    SetupNotReady,
    complete_setup_in_session,
    read_setup_libraries,
    rows_without_a_schedule,
    setup_readiness_in_session,
)

_LIBRARIES = "assistant_setup_libraries"


class MaintenanceIntent(StrictModel):
    task: Literal["cache.refresh", "row.cleanup", "uninstall", "people.sync", "setup.complete"]
    row_id: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_shape(self) -> MaintenanceIntent:
        needs_row = self.task == "row.cleanup"
        if needs_row != (self.row_id is not None):
            raise ValueError(f"{self.task} {'requires' if needs_row else 'does not accept'} row_id")
        return self


class MaintenanceAdapter:
    kind = "maintenance"

    def __init__(self, state) -> None:
        self.state = state

    def gather(self, session, intent: dict) -> dict:
        """Read Plex's libraries for a setup completion, the one task whose plan depends on them."""
        if MaintenanceIntent.model_validate(intent).task != "setup.complete":
            return {}
        return {_LIBRARIES: read_setup_libraries(session, self.state.secrets)}

    def prepare(self, session, intent: dict) -> DomainPlan:
        body = MaintenanceIntent.model_validate(intent)
        if body.task == "uninstall":
            raise ChangeError(
                "browser_required",
                "Uninstall changes Plex share filters and has no transaction-owned assistant boundary. "
                "Open Shortlist Settings → Danger zone to preview and confirm it in the owner browser.",
            )
        row_ids: tuple[int, ...] = ()
        person_ids: tuple[int, ...] = ()
        capabilities = {Capability.MAINTENANCE_EXECUTE.value}
        if body.task == "cache.refresh":
            steps = [cache_invalidate_step()]
            dependencies = {"task": fingerprint({"task": body.task})}
            evidence = {"kind": "shortlist_cache", "scope": "Plex discovery reads"}
            description = "Invalidate Shortlist's bounded Plex discovery cache."
        elif body.task == "people.sync":
            dependencies = {
                "server": table_snapshot(session, Server),
                "people": people_snapshot(session),
                "rows": table_snapshot(session, Collection),
                "settings": settings_revision(session),
            }
            capabilities.update(
                {
                    Capability.PEOPLE_WRITE.value,
                    Capability.ROWS_UPDATE.value,
                    Capability.AUDIENCES_WRITE.value,
                    Capability.RUNS_EXECUTE.value,
                }
            )
            evidence = {
                "kind": "people_sync",
                "scope": "Plex roster reconciliation may update people, share filters and owned row collections.",
                "dispatch": "The registered sync.users writer holds the existing Plex writer lock.",
            }
            description = "Synchronize the Plex roster through Shortlist's durable privacy-safe people-sync job."
            return DomainPlan(
                normalized_intent=body.model_dump(mode="json"),
                dependencies=dependencies,
                requirements=AccessRequirements(
                    capabilities=tuple(sorted(capabilities)),
                    dynamic_rows=True,
                    dynamic_audience=True,
                    dynamic_libraries=True,
                    requires_approval=True,
                ),
                effects=(EffectIntent("sync.users", {}, "maintenance-people.sync"),),
                summary={
                    "description": description,
                    "ownership_evidence": evidence,
                    "protected_maintenance": True,
                    "configuration_diff": {},
                },
            )
        elif body.task == "setup.complete":
            try:
                readiness = setup_readiness_in_session(session, self.state.secrets, session.info.get(_LIBRARIES))
            except Exception as exc:
                logger.warning("assistant setup.complete readiness check failed ({})", type(exc).__name__)
                raise ChangeError("invalid_selection", "Shortlist could not validate setup readiness.") from exc
            if readiness.plex_read_failed:
                raise ChangeError("invalid_selection", PLEX_READ_FAILED)
            if not (readiness.plex_ownership and readiness.metadata and readiness.libraries and readiness.people):
                raise ChangeError("invalid_selection", "Complete Plex, metadata, library and people setup first.")
            rows = [] if readiness.wizard_completion else rows_without_a_schedule(session)
            dependencies = {
                "setup_readiness": fingerprint(readiness.fingerprint_data()),
                "row_schedules": fingerprint({"turns_on": [row.id for row in rows]}),
            }
            capabilities.add(Capability.CONFIG_WRITE.value)
            description = "Mark the validated Shortlist setup workflow complete."
            configuration_diff: dict = {"setup.completed": True}
            if rows:
                capabilities.add(Capability.SCHEDULES_WRITE.value)
                schedule = str(ROW_INPUT_DEFAULTS["schedule"])
                names = [row_display_name(session, row) for row in rows]
                description += f" These rows then update on the schedule {schedule}: {', '.join(names)}."
                configuration_diff["row_schedules"] = {"from": "off", "to": schedule, "rows": names}
            return DomainPlan(
                normalized_intent=body.model_dump(mode="json"),
                dependencies=dependencies,
                requirements=AccessRequirements(
                    capabilities=tuple(sorted(capabilities)),
                    row_ids=tuple(row.id for row in rows),
                    requires_approval=True,
                ),
                effects=(
                    convergence_effect([schedule_rebuild_step()], domain="rows", effect_key=f"maintenance-{body.task}"),
                ),
                summary={
                    "description": description,
                    "setup_readiness": readiness.fingerprint_data(),
                    "protected_maintenance": True,
                    "configuration_diff": configuration_diff,
                },
            )
        else:
            row = session.get(Collection, body.row_id)
            if row is None:
                raise ValueError("row not found")
            template = title_clashes.row_template(session, row.slug, getattr(self.state, "secrets", None))
            steps = [reconcile_step(row.slug, build=row.build, scope="collection.cleanup", template=template)]
            row_ids = (row.id,)
            people = list(session.scalars(select(User).order_by(User.id)))
            person_ids = tuple(person.id for person in people)
            capabilities.add(Capability.RUNS_EXECUTE.value)
            dependencies = {
                "row": table_snapshot(session, Collection, where=Collection.id == row.id),
                "people": snapshot([person.id, person.slug] for person in people),
                "settings": settings_revision(session),
            }
            evidence = {
                "kind": "shortlist_ownership_rules",
                "row_id": row.id,
                "row_slug": row.slug,
                "labels": [f"{LABEL_PREFIX}_shared_{row.slug}"]
                if row.build == "shared"
                else [f"{LABEL_PREFIX}_{person.slug}" for person in people],
                "build": row.build,
                "title_template": template,
                "scope": "All known people and every library, including historical deliveries for this row.",
                "limitation": "The actual remote collection set is resolved by Shortlist ownership rules at dispatch.",
            }
            description = (
                "Remove this owned row's delivered collections while keeping its configuration. "
                "Enabled automation may recreate them."
            )
        return DomainPlan(
            normalized_intent=body.model_dump(mode="json"),
            dependencies=dependencies,
            requirements=AccessRequirements(
                capabilities=tuple(sorted(capabilities)),
                row_ids=row_ids,
                person_ids=person_ids,
                dynamic_audience=body.task == "row.cleanup",
                dynamic_libraries=body.task == "row.cleanup",
                requires_approval=True,
            ),
            effects=(convergence_effect(steps, domain="rows", effect_key=f"maintenance-{body.task}"),),
            summary={
                "description": description,
                "ownership_evidence": evidence,
                "protected_maintenance": True,
                "configuration_diff": {},
            },
        )

    def apply(self, session, intent: dict) -> DomainResult:
        body = MaintenanceIntent.model_validate(intent)
        if body.task == "uninstall":
            raise ChangeError("browser_required", "Uninstall must be completed in the owner browser.")
        if body.task == "setup.complete":
            try:
                complete_setup_in_session(session, self.state.secrets, session.info.get(_LIBRARIES))
            except SetupNotReady as exc:
                raise ChangeError("invalid_selection", str(exc)) from exc
            except Exception as exc:
                logger.warning("assistant setup.complete failed ({})", type(exc).__name__)
                raise ChangeError("invalid_selection", "Shortlist could not complete setup validation.") from exc
            return DomainResult(
                result={"task": body.task, "completed": True},
                audit_diff={"maintenance": {"task": body.task, "setup_completed": True}},
            )
        return DomainResult(
            result={"task": body.task, "row_id": body.row_id, "maintenance_pending": True},
            audit_diff={"maintenance": body.model_dump(mode="json")},
        )


__all__ = ["MaintenanceAdapter", "MaintenanceIntent"]
