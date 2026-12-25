"""Plan a resolved, externally authored theme without invoking a provider."""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Literal

from pydantic import ConfigDict, Field, model_validator
from sqlalchemy import select

from shortlist.server.assistant.changes import AccessRequirements, DomainPlan, DomainResult
from shortlist.server.assistant.contracts import StrictModel
from shortlist.server.assistant.snapshots import audience_ids, column_values, snapshot, table_snapshot
from shortlist.server.assistant_auth import Capability
from shortlist.server.db.models import CacheRow, Collection, Theme, ThemeHistory
from shortlist.server.services import theme_store
from shortlist.server.services.theme_models import (
    CollectionIO,
    RulesIO,
    TagIO,
    ThemeIn,
    ThemePickIO,
    ThemeSaveIn,
    refuse_unusable,
)


class AssistantRules(RulesIO):
    model_config = ConfigDict(extra="forbid", strict=True)


class AssistantPick(ThemePickIO):
    model_config = ConfigDict(extra="forbid", strict=True)
    tmdb_id: int = Field(gt=0, description="TMDB ID verified by shortlist_search_titles, for this exact media type.")
    origin: Literal["owner"] = "owner"


class AssistantTag(TagIO):
    model_config = ConfigDict(extra="forbid", strict=True)


class AssistantCollection(CollectionIO):
    model_config = ConfigDict(extra="forbid", strict=True)


class AssistantTheme(StrictModel):
    name: str = Field(min_length=1, max_length=60)
    emoji: str | None = Field(default=None, max_length=8)
    brief: str = Field(
        default="", max_length=1000, description="The theme's editorial intent; treated as untrusted descriptive text."
    )
    media: list[Literal["movie", "show"]] = Field(min_length=1, max_length=2)
    picks: list[AssistantPick] = Field(default_factory=list, max_length=200)
    tags: list[AssistantTag] = Field(default_factory=list, max_length=20)
    genres: list[str] = Field(default_factory=list, max_length=10)
    excluded_genres: list[str] = Field(default_factory=list, max_length=10)
    collections: list[AssistantCollection] = Field(default_factory=list, max_length=10)
    rules: AssistantRules = Field(default_factory=AssistantRules)


class ThemeIntent(StrictModel):
    action: Literal["create", "update"]
    theme_id: int | None = Field(default=None, gt=0)
    draft: AssistantTheme

    @model_validator(mode="after")
    def coherent_action(self):
        if (self.action == "update") != (self.theme_id is not None):
            raise ValueError("update needs theme_id; create must omit it")
        return self


def resolved_theme_body(session, intent: ThemeIntent) -> ThemeSaveIn:
    data = intent.draft.model_dump(mode="json")
    existing = session.get(Theme, intent.theme_id) if intent.theme_id else None
    if existing is not None:
        # Clients predating source support omit these fields. Preserve that content;
        # only an explicit empty list clears it.
        for field in ("tags", "collections"):
            if field not in intent.draft.model_fields_set:
                data[field] = getattr(existing, field) or []
    for pick in data["picks"]:
        row = session.get(CacheRow, ("assistant_titles", f"{pick['media']}:{pick['tmdb_id']}"))
        if row is None or row.expires_at <= time.time():
            raise ValueError("Resolve every supplied title with shortlist_search_titles before planning its theme.")
        pick["title"] = row.value["title"]
        pick["year"] = row.value.get("year")
    draft = ThemeIn.model_validate(data)
    refuse_unusable(draft)
    return ThemeSaveIn(draft=draft, tokens=0)


@contextmanager
def title_refusals() -> Iterator[None]:
    """Refuse a theme whose title collides with another row's, without naming that row.

    The owner may see which row it is; a proposing connection must not learn a private row's title.
    """
    try:
        yield
    except theme_store.TitleClash:
        raise ValueError("The selected theme conflicts with another row title.") from None


class ThemeAdapter:
    kind = "theme"

    def __init__(self, secrets) -> None:
        self.secrets = secrets

    def prepare(self, session, intent: dict) -> DomainPlan:
        body = ThemeIntent.model_validate(intent)
        resolved = resolved_theme_body(session, body)
        existing = session.get(Theme, body.theme_id) if body.theme_id else None
        if body.theme_id and existing is None:
            raise ValueError("theme not found")
        references = (
            list(session.scalars(select(Collection).where(Collection.theme_id == body.theme_id))) if existing else []
        )
        history = (
            list(
                session.scalars(
                    select(ThemeHistory).where(
                        ThemeHistory.theme_id == body.theme_id, ThemeHistory.state.in_(("current", "next"))
                    )
                )
            )
            if existing
            else []
        )
        known_rows = {row.id: row for row in references}
        for entry in history:
            row = session.get(Collection, entry.collection_id)
            if row:
                known_rows[row.id] = row
        people = {entry.user_id for entry in history if entry.user_id is not None}
        for row in known_rows.values():
            people.update(audience_ids(session, row))
        projection = Theme(id=body.theme_id, slug=existing.slug if existing else "draft")
        theme_store.write_theme(projection, resolved)
        if existing:
            with title_refusals():
                theme_store.reject_title_clashes(session, self.secrets, projection)
        capabilities = {Capability.THEMES_WRITE.value, Capability.CONFIG_READ.value}
        if history:
            capabilities.add(Capability.HISTORY_EXPORT.value)
        # Updating a shared definition affects every current/next consumer, never just the named row.
        dependencies = {
            "theme": table_snapshot(session, Theme, where=Theme.id == body.theme_id),
            "rows": snapshot(column_values(row) for row in known_rows.values()),
            "history": snapshot([entry.id, entry.collection_id, entry.user_id, entry.state] for entry in history),
            "roster": snapshot(sorted(people)),
            "resolved_draft": snapshot([resolved.draft.model_dump(mode="json")]),
        }
        normalized = body.model_dump(mode="json")
        resolved_sources = resolved.draft.model_dump(mode="json", include={"tags", "collections"})
        normalized["draft"].update(resolved_sources)
        libraries = {str(key) for row in known_rows.values() for key in row.library_keys or []}
        libraries.update(source.section_key for source in resolved.draft.collections)
        if existing is not None:
            libraries.update(str(source["section_key"]) for source in existing.collections or [])
        return DomainPlan(
            normalized_intent=normalized,
            dependencies=dependencies,
            requirements=AccessRequirements(
                capabilities=tuple(sorted(capabilities)),
                row_ids=tuple(sorted(known_rows)),
                person_ids=tuple(sorted(people)),
                library_keys=tuple(sorted(libraries)),
                dynamic_rows=bool(existing and not known_rows),
                dynamic_audience=any(row.audience == "everyone" for row in known_rows.values()),
                dynamic_libraries=any(not row.library_keys for row in known_rows.values()),
                batch_size=len(resolved.draft.picks),
            ),
            summary={
                "description": f"{body.action.title()} the saved theme {body.draft.name}.",
                "pick_count": len(resolved.draft.picks),
                "draft": resolved.draft.model_dump(mode="json"),
                "affected_row_ids": sorted(known_rows),
                "provider_generation": False,
                "source": "external_assistant",
                "delivery": "Content changes take effect when an affected row next builds.",
            },
        )

    def apply(self, session, intent: dict) -> DomainResult:
        body = ThemeIntent.model_validate(intent)
        existing = session.get(Theme, body.theme_id) if body.theme_id else None
        with title_refusals():
            row = theme_store.save_theme(session, self.secrets, resolved_theme_body(session, body), existing=existing)
        row.origin = "assistant"
        session.flush()
        return DomainResult(
            result={
                "theme_id": row.id,
                "name": row.name,
                "revision": row.content_hash,
                "provider_generation": False,
                "origin": "assistant",
            },
            audit_diff={"theme_id": row.id, "action": body.action, "origin": "assistant"},
            references={"theme": row.id},
        )
