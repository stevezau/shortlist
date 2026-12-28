"""Strict, catalog-backed row plans over the shared transaction service."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Literal

from loguru import logger
from pydantic import Field, JsonValue, model_validator
from sqlalchemy import select

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.curator import provider_configured
from shortlist.engine.models import RowSpec
from shortlist.engine.rows.settings import effective_row_sources
from shortlist.server.assistant.changes import (
    AccessRequirements,
    DomainPlan,
    DomainResult,
    convergence_effect,
    fingerprint,
)
from shortlist.server.assistant.contracts import StrictModel
from shortlist.server.assistant.generation import NO_LIMIT_NOTICE, paid_generation_access
from shortlist.server.assistant.snapshots import audience_ids as saved_audience_ids
from shortlist.server.assistant.snapshots import settings_revision, snapshot, table_snapshot
from shortlist.server.assistant_auth import Capability
from shortlist.server.catalogs.templates import ROW_INPUT_DEFAULTS, get_template_definition
from shortlist.server.db.models import Collection, Theme, User
from shortlist.server.services.chatgpt.plan import makes_scheduled_lists, plan_use
from shortlist.server.services.convergence import (
    schedule_rebuild_step,
)
from shortlist.server.services.requests.actions import app_destination
from shortlist.server.services.requests.watchlists import effective_mode
from shortlist.server.services.rows import title_clashes
from shortlist.server.services.rows.editing import audience_after_set
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.services.rows.mutations import (
    create_row_in_session,
    delete_row_in_session,
    row_delete_steps,
    set_ai_paused_in_session,
    update_row_in_session,
    validate_create_row_in_session,
)
from shortlist.server.services.rows.views import row_display_name
from shortlist.server.services.themes.season_catalogue import row_language
from shortlist.server.settings_store import DEFAULTS, SettingsStore

_SECTIONS = "assistant_library_sections"
# Fields that only change how a row is named, described, drawn or ordered. Every other field is taken to change what
# gets built, or how often, so a field added later asks for approval until somebody decides it is cosmetic.
_COSMETIC_FIELDS = frozenset(
    {
        "description",
        "fallback_name",
        "hub_anchor",
        "name",
        "name_template",
        "placement",
        "placement_friends",
        "poster",
        "sort_order",
        "sort_title_prefix",
    }
)


def _affects_recurrence(changed: set[str]) -> bool:
    return bool(changed - _COSMETIC_FIELDS)


def _is_ai_row(values: dict) -> bool:
    return values.get("theme_id") is not None or values.get("theme_mode") == "agent"


def _engine_row(values: dict, own_sources: tuple[str, ...] = ()) -> RowSpec:
    """The parts of the row that decide where its titles come from, so the engine's own rules can answer."""
    return RowSpec(
        slug="",
        name_template="",
        size=0,
        shared=values.get("build") == "shared",
        candidate_sources=list(own_sources),
        seasons=list(values.get("seasons") or []),
        agent=values.get("agent_scope") if values.get("theme_mode") == "agent" else None,
        **{kind: bool(values.get(kind)) for kind in ("requests_row", "watchlist_row", "trailer_row")},
    )


def _sources_used(values: dict, own: tuple[str, ...], store: SettingsStore) -> tuple[str, ...]:
    """Where a build really looks for this row's titles: its ``own`` sources, or the server's."""
    row = _engine_row(values, own)
    return effective_row_sources(row, list(store.get("candidates.sources") or [])) if row.looks_for_titles else ()


def _generates_picks(values: dict, sources: tuple[str, ...]) -> bool:
    """Whether building this row calls AI for its titles: an unpaused theme, or AI web search."""
    themed = _is_ai_row(values) and not values.get("ai_paused", False)
    return themed or "llm_web" in sources or "ai_similar" in sources


def _lists_on_plan(values: dict, store: SettingsStore) -> bool:
    """Whether the owner's ChatGPT plan, and not the saved AI provider, makes this row's scheduled lists."""
    if values.get("theme_mode") != "agent" or values.get("ai_paused", False):
        return False
    return plan_use(str(values.get("agent_scope")), "schedule") is not None and makes_scheduled_lists(store)


def _has_ai_poster(values: dict) -> bool:
    return (values.get("poster") or {}).get("mode") == "ai"


def _row_uses_ai(values: dict, sources: tuple[str, ...]) -> bool:
    return _generates_picks(values, sources) or _has_ai_poster(values)


@dataclass(frozen=True)
class _Spend:
    """What an active row goes on using every time it builds."""

    capabilities: frozenset[str] = frozenset()
    destinations: tuple[str, ...] = ()
    #: Which AI does the paid work: the saved provider, the owner's ChatGPT plan, or both.
    provider: bool = True
    plan: bool = False


@dataclass(frozen=True)
class _RowDraft:
    """What one action would leave behind: the input to the access and spend footprint."""

    row_id: int
    build: str
    audience_kind: str
    audience_ids: tuple[int, ...]
    library_keys: tuple[str, ...]
    #: The libraries an update takes the row out of, when it moves it. None when the scope is unchanged.
    previous_library_keys: tuple[str, ...] | None
    #: The row as it would be saved. Empty for a delete, which builds nothing afterwards.
    final_values: dict
    active: bool
    candidate_sources: tuple[str, ...]
    steps: list[dict]
    capabilities: set[str]
    normalized: dict
    description: str
    diff: dict


#: The row fields people ask to change, told to the assistant beside `values`. get_row shows the rest.
_DESCRIBED_FIELDS = (
    "name",
    "enabled",
    "schedule",
    "size",
    "media",
    "min_year",
    "max_year",
    "min_rating",
    "max_runtime",
    "recency",
    "watched_pct",
    "unstarted_only",
    "refresh_days",
    "audience",
    "audience_user_ids",
    "library_keys",
    "show_days",
    "candidate_sources",
    "agent_prompt",
)


def _values_description() -> str:
    fields = "\n".join(f"{name}: {CollectionIn.model_fields[name].description}" for name in _DESCRIBED_FIELDS)
    return (
        "The row's fields to set; the ones left out keep their value. get_row shows every field a row has. "
        "No field picks a genre, a mood or a subject: for one, such as comedies, create the row from the template "
        "ai-agent and say it in agent_prompt, beside limits such as max_runtime. "
        'media is "movie", "show" or "both". '
        "For titles from 2000 on, and nothing older, set min_year to 2000. The ones asked for most:\n" + fields
    )


class RowIntent(StrictModel):
    """One explicit row creation, patch, or deletion."""

    action: Literal["create", "update", "delete"]
    row_id: int | None = Field(default=None, ge=1)
    template_id: str | None = Field(default=None, min_length=1, max_length=80)
    values: dict[str, JsonValue] = Field(default_factory=dict, max_length=100, description=_values_description())

    @model_validator(mode="after")
    def validate_shape(self) -> RowIntent:
        if self.action == "create":
            if self.row_id is not None or self.template_id is None:
                raise ValueError("create requires template_id and does not accept row_id")
            try:
                get_template_definition(self.template_id)
            except KeyError:
                raise ValueError(f"unknown row template {self.template_id!r}") from None
            unknown = set(self.values) - (set(ROW_INPUT_DEFAULTS) | {"ai_paused"})
        elif self.action == "update":
            if self.row_id is None or self.template_id is not None or not self.values:
                raise ValueError("update requires row_id and at least one value")
            unknown = set(self.values) - (
                (set(CollectionIn.model_fields) | {"ai_paused"}) - {"dry_run", "defer_rename"}
            )
        else:
            if self.row_id is None or self.template_id is not None or self.values:
                raise ValueError("delete accepts only row_id")
            unknown = set()
        if "ai_paused" in self.values and type(self.values["ai_paused"]) is not bool:
            raise ValueError("ai_paused must be a boolean")
        if unknown:
            raise ValueError(f"unknown row fields: {sorted(unknown)}")
        return self


def _row_dependencies(session) -> dict[str, str]:
    """Hash all local facts that row validation and scope resolution read."""
    people = (
        [user.id, user.slug, user.display_name, user.removed_at.isoformat() if user.removed_at else None]
        for user in session.scalars(select(User).order_by(User.id))
    )
    return {
        "rows": table_snapshot(session, Collection),
        "people": snapshot(people),
        "themes": table_snapshot(session, Theme),
        "row_settings": settings_revision(session),
    }


class RowAdapter:
    kind = "row"

    def __init__(self, state) -> None:
        self.state = state

    @property
    def secrets(self):
        return getattr(self.state, "secrets", None)

    def gather(self, session, intent: dict) -> dict:
        """Read the server's current libraries for an update that may move a row between them."""
        body = RowIntent.model_validate(intent)
        if body.action != "update" or not {"media", "library_keys"} & set(body.values):
            return {}
        store = SettingsStore(session, self.secrets)
        url, token = store.get("plex.url"), store.get("plex.token")
        if not url or not token:
            raise ValueError("Connect Plex in the owner browser before changing this row's libraries.")
        try:
            client = PlexClient(url, token, timeout=8, follow_redirects=False)
            try:
                sections = [
                    SimpleNamespace(key=str(section.key), type=str(section.type)) for section in client.sections()
                ]
            finally:
                client.close()
        except Exception as error:
            logger.warning("assistant row library verification failed ({})", type(error).__name__)
            raise ValueError(
                "Could not verify current Plex libraries. Check the owner's Plex connection and prepare a new change."
            ) from None
        return {_SECTIONS: sections}

    @staticmethod
    def _library_sections(session, row_id: int, values: dict) -> list | None:
        """The gathered libraries when this update changes the row's scope, so apply uses the planned ones."""
        row = session.get(Collection, row_id)
        if row is None:
            return None
        try:
            requested_keys = tuple(str(key) for key in values.get("library_keys", row.library_keys or []))
        except TypeError:
            # The shared mutation service supplies the normal field validation error.
            return None
        current_scope = (row.media, tuple(str(key) for key in (row.library_keys or [])))
        if current_scope == (values.get("media", row.media), requested_keys):
            return None
        return session.info[_SECTIONS]

    @staticmethod
    def _capabilities(action: str, values: dict, *, build: str, steps: list[dict]) -> set[str]:
        capabilities = {
            {
                "create": Capability.ROWS_CREATE,
                "update": Capability.ROWS_UPDATE,
                "delete": Capability.ROWS_DELETE,
            }[action].value
        }
        kinds = {step["kind"] for step in steps}
        if kinds & {"row.reconcile", "row.rename", "poster.reset", "rows.visibility"}:
            capabilities.add(Capability.RUNS_EXECUTE.value)
        if build == "shared" or "privacy.sync" in kinds or set(values) & {"audience", "audience_user_ids", "build"}:
            capabilities.add(Capability.AUDIENCES_WRITE.value)
        if set(values) & {"schedule", "enabled", "show_days", "seasons", "season_lead_days", "season_after_days"}:
            capabilities.add(Capability.SCHEDULES_WRITE.value)
        if values.get("enabled") is True:
            capabilities.update({Capability.ROWS_ACTIVATE.value, Capability.RUNS_EXECUTE.value})
        if values.get("theme_id") is not None:
            capabilities.add(Capability.THEMES_WRITE.value)
        request_configuration = bool(values.get("requests_row") or values.get("request_tag")) or any(
            value is not None for key, value in values.items() if key.startswith("req_")
        )
        if request_configuration:
            capabilities.add(Capability.REQUESTS_MANAGE.value)
        if values.get("req_auto_send") is True:
            capabilities.add(Capability.REQUESTS_SEND.value)
        return capabilities

    def prepare(self, session, intent: dict, *, trusted_theme: Theme | None = None) -> DomainPlan:
        body = RowIntent.model_validate(intent)
        if trusted_theme is not None and body.action != "create":
            raise ValueError("A transient theme can be projected only for a new row.")
        dependencies = _row_dependencies(session)
        if body.action == "create":
            draft = self._draft_create(session, body, trusted_theme)
        elif body.action == "update":
            draft = self._draft_update(session, body, dependencies)
        else:
            draft = self._draft_delete(session, body)
        return self._plan(session, body, draft, dependencies)

    def _everyone(self, session) -> tuple[int, ...]:
        return tuple(session.scalars(select(User.id).where(User.removed_at.is_(None)).order_by(User.id)))

    def _draft_create(self, session, body: RowIntent, trusted_theme: Theme | None) -> _RowDraft:
        from shortlist.server.services.rows.models import CollectionIn

        template = get_template_definition(body.template_id or "", row_language(session))
        values = dict(template.effective_values)
        values["enabled"] = body.values.get("enabled", False)
        values.update(body.values)
        create_body = CollectionIn.model_validate({key: value for key, value in values.items() if key != "ai_paused"})
        if "ai_paused" in values and not _is_ai_row(create_body.model_dump()) and trusted_theme is None:
            raise ValueError("Only an AI row has AI to pause.")
        final_values = {**create_body.model_dump(mode="json"), "ai_paused": values.get("ai_paused", False)}
        if trusted_theme is not None:
            final_values["theme_id"] = "new-theme"
        validate_create_row_in_session(session, self.secrets, create_body, trusted_theme=trusted_theme)
        candidate_sources = tuple(create_body.candidate_sources or ())
        steps = [schedule_rebuild_step()]
        # Judged as it will be saved: the model accepts "true" and 1 for a switch.
        accepted = create_body.model_dump(mode="json", include=set(values))
        capabilities = self._capabilities("create", accepted, build=create_body.build, steps=steps)
        sources = _sources_used(final_values, candidate_sources, SettingsStore(session, self.secrets))
        uses_ai = _row_uses_ai(final_values, sources)
        capabilities.update(
            capability.value
            for capability in template.required_capabilities
            if uses_ai or capability is not Capability.AI_GENERATE
        )
        return _RowDraft(
            row_id=0,
            build=create_body.build,
            audience_kind=create_body.audience,
            audience_ids=(
                self._everyone(session)
                if create_body.audience == "everyone"
                else tuple(sorted(set(create_body.audience_user_ids)))
            ),
            library_keys=tuple(str(key) for key in create_body.library_keys),
            previous_library_keys=None,
            final_values=final_values,
            active=bool(create_body.enabled),
            candidate_sources=candidate_sources,
            steps=steps,
            capabilities=capabilities,
            normalized=RowIntent(action="create", template_id=template.id, values=values).model_dump(mode="json"),
            description=(
                f"Create the row “{create_body.name}” and switch it on."
                if create_body.enabled
                else f"Create the row “{create_body.name}”, switched off."
            ),
            diff={key: {"before": None, "after": value} for key, value in values.items()},
        )

    def _draft_update(self, session, body: RowIntent, dependencies: dict) -> _RowDraft:
        library_sections = None
        mutation_values = {key: value for key, value in body.values.items() if key != "ai_paused"}
        if mutation_values:
            library_sections = self._library_sections(session, body.row_id or 0, mutation_values)
            if library_sections is not None:
                dependencies["library_sections"] = fingerprint(
                    sorted((str(section.key), str(section.type)) for section in library_sections)
                )
            edit = update_row_in_session(
                session,
                self.secrets,
                body.row_id or 0,
                mutation_values,
                library_sections=library_sections,
                apply=False,
            )
            row, steps, diff = edit.collection, edit.steps, edit.diff
            # Judged as it will be saved: the model accepts "true" and 1 for a switch, and an old poster mode name.
            accepted = edit.body.model_dump(mode="json", include=set(mutation_values))
        else:
            row = session.get(Collection, body.row_id)
            if row is None:
                raise ValueError("row not found")
            edit, steps, diff, accepted = None, [], {}, {}
        final_values = {column.name: getattr(row, column.name) for column in Collection.__table__.columns}
        final_values.update(accepted)
        if "ai_paused" in body.values:
            final_values["ai_paused"] = body.values["ai_paused"]
            if not _is_ai_row(final_values):
                raise ValueError("Only an AI row has AI to pause.")
            diff["ai_paused"] = {"before": bool(row.ai_paused), "after": body.values["ai_paused"]}
        build = accepted.get("build", row.build)
        audience_kind = accepted.get("audience", row.audience)
        if audience_kind == "everyone":
            audience_ids = self._everyone(session)
        elif edit is not None:
            audience_ids = tuple(sorted(audience_after_set(session, row, edit.body)))
        else:
            audience_ids = saved_audience_ids(session, row)
        return _RowDraft(
            row_id=row.id,
            build=build,
            audience_kind=audience_kind,
            audience_ids=audience_ids,
            library_keys=tuple(str(key) for key in accepted.get("library_keys", row.library_keys or ())),
            previous_library_keys=(
                tuple(str(key) for key in (row.library_keys or [])) if library_sections is not None else None
            ),
            final_values=final_values,
            active=bool(accepted.get("enabled", row.enabled)),
            candidate_sources=tuple(accepted.get("candidate_sources", row.candidate_sources) or ()),
            steps=steps,
            capabilities=self._capabilities("update", accepted, build=build, steps=steps),
            normalized=body.model_dump(mode="json"),
            description=f"Change the row “{row_display_name(session, row)}”.",
            diff=diff,
        )

    def _draft_delete(self, session, body: RowIntent) -> _RowDraft:
        row = session.get(Collection, body.row_id)
        if row is None:
            raise ValueError("row not found")
        template = title_clashes.row_template(session, row.slug, self.secrets)
        steps = row_delete_steps(row.slug, build=row.build, template=template)
        return _RowDraft(
            row_id=row.id,
            build=row.build,
            audience_kind=row.audience,
            audience_ids=saved_audience_ids(session, row),
            library_keys=tuple(str(key) for key in (row.library_keys or [])),
            previous_library_keys=None,
            final_values={},
            active=False,
            candidate_sources=(),
            steps=steps,
            capabilities=self._capabilities("delete", {}, build=row.build, steps=steps),
            normalized=body.model_dump(mode="json"),
            description=f"Delete the row “{row_display_name(session, row)}” and take it off Plex.",
            diff={"deleted": {"id": row.id, "slug": row.slug, "name": row.name}},
        )

    def _recurring_spend(self, session, body: RowIntent, draft: _RowDraft) -> _Spend:
        if not draft.active:
            return _Spend()
        capabilities: set[str] = set()
        destinations: set[str] = set()
        provider, plan = True, False
        store = SettingsStore(session, self.secrets)
        sources = _sources_used(draft.final_values, draft.candidate_sources, store)
        agent_web = draft.final_values.get("theme_mode") == "agent" and "web" in (
            draft.final_values.get("agent_tools") or ()
        )
        changed = set(body.values)
        affects_recurrence = body.action == "create" or _affects_recurrence(changed)
        affects_poster = affects_recurrence or bool(changed & {"poster", "name", "name_template", "fallback_name"})
        ai_poster = _has_ai_poster(draft.final_values)
        # A "Titles to ask for" row never looks for titles itself: a nightly job has the AI choose them, from what
        # each person watched lately, and in score order without a provider.
        asks_for_titles = bool(draft.final_values.get("trailer_row"))
        chosen_by_ai = asks_for_titles and provider_configured(store.get("curator.provider"))
        generates = chosen_by_ai or _generates_picks(draft.final_values, sources)
        if (affects_recurrence and generates) or (ai_poster and affects_poster):
            plan = _lists_on_plan(draft.final_values, store)
            # A list made because someone watched something never uses the plan (`plan_use`).
            watched = bool(draft.final_values.get("triggers")) and provider_configured(store.get("curator.provider"))
            provider = ai_poster or watched or not plan
            paid_capabilities, destinations = paid_generation_access(
                store,
                web_search="llm_web" in sources or agent_web,
                reads_history=draft.final_values.get("theme_mode") == "explore"
                or (
                    draft.final_values.get("theme_mode") == "agent"
                    and draft.final_values.get("agent_scope") == "person"
                )
                or ai_poster
                or chosen_by_ai,
                provider=provider,
                plan=plan,
            )
            capabilities.update(paid_capabilities)
        request_auto_send = draft.final_values.get("req_auto_send")
        auto_send = bool(store.get("requests.auto_send")) if request_auto_send is None else request_auto_send
        if asks_for_titles:
            # Sent once someone adds one to their Watchlist, where the owner allows that.
            sends = effective_mode(store.get) in ("send_suggested", "send_all")
        else:
            # An AI row picks from the libraries. What it would ask for waits on the Requests page for the owner.
            looks = _engine_row(draft.final_values).looks_for_titles and not _is_ai_row(draft.final_values)
            sends = looks and bool(store.get("requests.enabled")) and auto_send
        if affects_recurrence and sends:
            capabilities.add(Capability.REQUESTS_SEND.value)
            media = draft.final_values.get("media", "both")
            services = (
                ("overseerr",)
                if (store.get("requests.target") or DEFAULTS["requests.target"]) == "overseerr"
                else tuple(
                    service for service, kind in (("radarr", "movie"), ("sonarr", "show")) if media in (kind, "both")
                )
            )
            for service in services:
                # A send skips an address it can't use, so the plan names none for it.
                with suppress(ValueError):
                    destinations.add(app_destination(str(store.get(f"requests.{service}.url") or "")))
        return _Spend(frozenset(capabilities), tuple(sorted(destinations)), provider, plan)

    def _plan(self, session, body: RowIntent, draft: _RowDraft, dependencies: dict) -> DomainPlan:
        library_keys = draft.library_keys
        future_libraries = not library_keys
        dynamic_libraries = future_libraries
        if draft.previous_library_keys is not None:
            # Narrowing can remove delivered collections in the old scope. The
            # authority footprint covers both sides, including an old all-library scope.
            library_keys = tuple(sorted(set(draft.previous_library_keys) | set(library_keys)))
            dynamic_libraries = dynamic_libraries or not draft.previous_library_keys

        spend = self._recurring_spend(session, body, draft)
        capabilities = draft.capabilities | spend.capabilities
        paid = {Capability.AI_GENERATE.value, Capability.REQUESTS_SEND.value} & capabilities
        effects = (
            (convergence_effect(draft.steps, domain="rows", effect_key=f"row-{body.action}-{draft.row_id}"),)
            if draft.steps
            else ()
        )
        return DomainPlan(
            normalized_intent=draft.normalized,
            dependencies=dependencies,
            requirements=AccessRequirements(
                capabilities=tuple(sorted(capabilities)),
                row_ids=(draft.row_id,) if draft.row_id else (),
                person_ids=draft.audience_ids,
                library_keys=library_keys,
                destination_ids=spend.destinations,
                dynamic_audience=draft.audience_kind == "everyone",
                dynamic_libraries=dynamic_libraries,
                requires_approval=bool(paid),
            ),
            effects=effects,
            summary={
                "description": draft.description,
                "configuration_diff": draft.diff,
                "future_scope": {
                    "includes_future_people": draft.audience_kind == "everyone",
                    "includes_future_libraries": future_libraries,
                    "recurring_schedule": draft.normalized.get("values", {}).get("schedule"),
                },
                "future_effects": {
                    "plex_delivery": draft.active,
                    # Not on Plex yet, and its own schedule will put it there.
                    "first_delivery": (
                        body.action == "create" and draft.active and bool(draft.final_values.get("schedule"))
                    ),
                    "provider_generation": Capability.AI_GENERATE.value in capabilities and spend.provider,
                    "chatgpt_plan": spend.plan,
                    "request_sends": Capability.REQUESTS_SEND.value in capabilities,
                    "destinations": list(spend.destinations),
                    "budget_notice": NO_LIMIT_NOTICE if paid else None,
                },
            },
        )

    def apply(self, session, intent: dict) -> DomainResult:
        body = RowIntent.model_validate(intent)
        if body.action == "create":
            row = create_row_in_session(
                session,
                self.secrets,
                CollectionIn.model_validate({key: value for key, value in body.values.items() if key != "ai_paused"}),
            )
            if "ai_paused" in body.values:
                set_ai_paused_in_session(session, row, body.values["ai_paused"])
            return DomainResult(
                result={"row_id": row.id, "slug": row.slug, "enabled": bool(row.enabled)},
                audit_diff={"created": {"id": row.id, "slug": row.slug, "values": body.values}},
            )
        if body.action == "update":
            mutation_values = {key: value for key, value in body.values.items() if key != "ai_paused"}
            if mutation_values:
                edit = update_row_in_session(
                    session,
                    self.secrets,
                    body.row_id or 0,
                    mutation_values,
                    library_sections=self._library_sections(session, body.row_id or 0, mutation_values),
                )
                row, diff = edit.collection, edit.diff
            else:
                row = session.get(Collection, body.row_id)
                if row is None:
                    raise ValueError("row not found")
                diff = {}
            if "ai_paused" in body.values:
                diff["ai_paused"] = {"before": bool(row.ai_paused), "after": body.values["ai_paused"]}
                set_ai_paused_in_session(session, row, body.values["ai_paused"])
            return DomainResult(
                result={"row_id": row.id, "slug": row.slug, "enabled": bool(row.enabled)},
                audit_diff=diff,
            )
        row = session.get(Collection, body.row_id)
        if row is None:
            raise ValueError("row not found")
        template = title_clashes.row_template(session, row.slug, self.secrets)
        deleted = delete_row_in_session(session, row.id, template=template)
        return DomainResult(
            result={"row_id": deleted.id, "slug": deleted.slug, "deleted": True},
            audit_diff={"deleted": {"id": deleted.id, "slug": deleted.slug}},
        )


__all__ = ["RowAdapter", "RowIntent"]
