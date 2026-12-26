"""Closed, ordered follow-up effects shared by every settings, row, person and season change.

Mutations persist one ``assistant.converge`` job in their own transaction.  The
job owns the writer lock and runs this finite set of steps in order.  A
successful step is checkpointed on the job before the next one starts, so a
retry does not repeat already completed network work.  A step that raises stops
the job there, because later privacy steps depend on it.  A failed cosmetic step
lets the later ones run, then fails the job so that it alone is retried.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy.orm import Session

from shortlist.logging_config import LogLevel
from shortlist.server.db.models import Collection, Job
from shortlist.server.services import jobs
from shortlist.server.services.local_effects import LOCAL_STEP_KINDS, apply_local_step, without_local_steps


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class _EmptyPayload(_StrictModel):
    pass


class _ReasonPayload(_StrictModel):
    reason: str = Field(min_length=1, max_length=512)


class _PersonPayload(_StrictModel):
    slug: str = Field(min_length=1, max_length=255)
    dry_run: bool = False


class _NicknamePayload(_StrictModel):
    was_called: dict[str, str] = Field(min_length=1, max_length=500)


class _VisibilityPayload(_StrictModel):
    row: str | None = Field(default=None, min_length=1, max_length=255)
    dry_run: bool = False


class _RenamePayload(_StrictModel):
    slug: str = Field(min_length=1, max_length=255)
    # Defaulted only for a job queued by a release that did not record it.
    build: Literal["per_person", "shared"] = "per_person"
    new_template: str = Field(max_length=512)
    old_template: str = Field(max_length=512)
    scope: str = Field(min_length=1, max_length=120)


class _ScopePayload(_StrictModel):
    media: str = Field(min_length=1, max_length=20)
    library_keys: list[str] = Field(max_length=100)


class _ReconcilePayload(_StrictModel):
    slug: str = Field(min_length=1, max_length=255)
    build: Literal["per_person", "shared"] = "per_person"
    only_user_ids: list[int] | None = Field(default=None, max_length=500)
    dry_run: bool = False
    template: str | None = Field(default=None, max_length=512)
    in_sections: list[str] | None = Field(default=None, max_length=100)
    # Set instead of `in_sections` when the libraries left could not be read at the time of the edit.
    left_scope: _ScopePayload | None = Field(default=None, exclude_if=lambda value: value is None)
    scope: str = Field(min_length=1, max_length=120)


class _PosterPayload(_StrictModel):
    slug: str = Field(min_length=1, max_length=255)
    build: Literal["per_person", "shared"] = "per_person"
    scope: str = Field(min_length=1, max_length=120)


class _LogPayload(_StrictModel):
    level: LogLevel


class _PrivacySyncStep(_StrictModel):
    kind: Literal["privacy.sync"]
    payload: _ReasonPayload


class _CleanupStep(_StrictModel):
    kind: Literal["user.cleanup"]
    payload: _PersonPayload


class _HideStep(_StrictModel):
    kind: Literal["user.hide"]
    payload: _PersonPayload


class _RestoreStep(_StrictModel):
    kind: Literal["user.restore"]
    payload: _PersonPayload


class _NicknameStep(_StrictModel):
    kind: Literal["user.nickname_rename"]
    payload: _NicknamePayload


class _VisibilityStep(_StrictModel):
    kind: Literal["rows.visibility"]
    payload: _VisibilityPayload


class _RenameStep(_StrictModel):
    kind: Literal["row.rename"]
    payload: _RenamePayload


class _ReconcileStep(_StrictModel):
    kind: Literal["row.reconcile"]
    payload: _ReconcilePayload


class _PosterStep(_StrictModel):
    kind: Literal["poster.reset"]
    payload: _PosterPayload


class _ScheduleStep(_StrictModel):
    kind: Literal["schedule.rebuild"]
    payload: _EmptyPayload


class _CardTextStep(_StrictModel):
    kind: Literal["requests.card_text"]
    payload: _EmptyPayload


class _LogStep(_StrictModel):
    kind: Literal["log.configure"]
    payload: _LogPayload


class _CacheStep(_StrictModel):
    kind: Literal["cache.invalidate"]
    payload: _EmptyPayload


type ConvergenceStep = Annotated[
    _PrivacySyncStep
    | _CleanupStep
    | _HideStep
    | _RestoreStep
    | _NicknameStep
    | _VisibilityStep
    | _RenameStep
    | _ReconcileStep
    | _PosterStep
    | _ScheduleStep
    | _CardTextStep
    | _LogStep
    | _CacheStep,
    Field(discriminator="kind"),
]
_STEPS = TypeAdapter(list[ConvergenceStep])
#: The stored job kind. Jobs queued before an upgrade carry it, and `rows.editing` queries it by name.
CONVERGE_JOB = "assistant.converge"
_DOMAINS = {"settings", "people", "rows", "seasons", "themes"}


def validate_convergence_steps(steps: list[dict] | tuple[dict, ...]) -> list[dict]:
    """Return canonical JSON for the finite supported step union."""
    return [step.model_dump(mode="json") for step in _STEPS.validate_python(list(steps))]


def _step(kind: str, payload: dict) -> dict:
    return validate_convergence_steps([{"kind": kind, "payload": payload}])[0]


def privacy_sync_step(reason: str) -> dict:
    return _step("privacy.sync", {"reason": reason})


def cleanup_step(slug: str, *, dry_run: bool = False) -> dict:
    return _step("user.cleanup", {"slug": slug, "dry_run": dry_run})


def hide_step(slug: str, *, dry_run: bool = False) -> dict:
    return _step("user.hide", {"slug": slug, "dry_run": dry_run})


def restore_step(slug: str, *, dry_run: bool = False) -> dict:
    return _step("user.restore", {"slug": slug, "dry_run": dry_run})


def nickname_rename_step(was_called: dict[str, str]) -> dict:
    return _step("user.nickname_rename", {"was_called": was_called})


def visibility_step(slug: str | None = None, *, dry_run: bool = False) -> dict:
    return _step("rows.visibility", {"row": slug, "dry_run": dry_run})


def row_rename_step(
    slug: str, *, build: Literal["per_person", "shared"], new_template: str, old_template: str, scope: str
) -> dict:
    return _step(
        "row.rename",
        {"slug": slug, "build": build, "new_template": new_template, "old_template": old_template, "scope": scope},
    )


def reconcile_step(
    slug: str,
    *,
    build: Literal["per_person", "shared"] = "per_person",
    only_user_ids: list[int] | None = None,
    dry_run: bool = False,
    template: str | None = None,
    in_sections: list[str] | None = None,
    left_scope: tuple[str, tuple[str, ...]] | None = None,
    scope: str,
) -> dict:
    return _step(
        "row.reconcile",
        {
            "slug": slug,
            "build": build,
            "only_user_ids": only_user_ids,
            "dry_run": dry_run,
            "template": template,
            "in_sections": in_sections,
            "left_scope": None if left_scope is None else {"media": left_scope[0], "library_keys": list(left_scope[1])},
            "scope": scope,
        },
    )


def poster_reset_step(slug: str, *, build: Literal["per_person", "shared"], scope: str) -> dict:
    return _step("poster.reset", {"slug": slug, "build": build, "scope": scope})


def schedule_rebuild_step() -> dict:
    return _step("schedule.rebuild", {})


def card_text_step() -> dict:
    return _step("requests.card_text", {})


def log_configure_step(level: str) -> dict:
    return _step("log.configure", {"level": level})


def cache_invalidate_step() -> dict:
    return _step("cache.invalidate", {})


def convergence_payload(steps: list[dict] | tuple[dict, ...], domain: str) -> dict:
    """The payload of one ``CONVERGE_JOB``: the validated steps and the domain that asked for them.

    Raises:
        ValueError: an unknown domain, no steps, or a step outside the supported union.
    """
    if domain not in _DOMAINS:
        raise ValueError(f"unknown convergence domain {domain!r}")
    normalized = validate_convergence_steps(steps)
    if not normalized:
        raise ValueError("a convergence job requires at least one step")
    return {"domain": domain, "steps": normalized}


def queue_convergence_in_session(
    session: Session,
    steps: list[dict] | tuple[dict, ...],
    *,
    domain: str,
    operation_id: str | None = None,
    effect_key: str = "converge",
    max_attempts: int = 3,
) -> Job | None:
    """Queue one convergence job for the Plex steps without committing the caller's transaction.

    Local steps are left out: the caller applies them after its commit (`local_effects.apply_local_steps`).
    Returns None when that leaves nothing to queue.
    """
    payload = convergence_payload(steps, domain)
    payload["steps"] = without_local_steps(payload["steps"])
    if not payload["steps"]:
        return None
    correlation = {"operation_id": operation_id, "effect_key": effect_key} if operation_id else {}
    return jobs.enqueue_in_session(
        session,
        CONVERGE_JOB,
        payload,
        max_attempts=max_attempts,
        **correlation,
    )


def _checkpoint(state, job_id: int, index: int, result: dict) -> None:
    with state.sessions() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise RuntimeError(f"convergence job {job_id} disappeared")
        payload = dict(job.payload or {})
        completed = list(payload.get("completed_steps", []))
        if index not in completed:
            completed.append(index)
        results = list(payload.get("step_results", []))
        results.append({"index": index, "kind": payload["steps"][index]["kind"], "result": result})
        payload["completed_steps"] = sorted(completed)
        payload["step_results"] = results
        job.payload = payload
        session.commit()


class _RetryLater(RuntimeError):
    """A cosmetic step failed: the steps after it still run, and only it is retried."""


def _wants_default_artwork(state, slug: str) -> bool:
    """False once the row is gone or has a poster again, which makes a queued reset obsolete."""
    with state.sessions() as session:
        row = session.query(Collection).filter_by(slug=slug).one_or_none()
        return row is not None and not (row.poster or {}).get("mode")


def _current_name_template(state, slug: str) -> str:
    """The template the row is titled from now; empty once the row is gone."""
    from shortlist.server.services.rows.title_clashes import row_template

    with state.sessions() as session:
        return row_template(session, slug, state.secrets)


async def _run_step(state, step: dict) -> dict:
    kind = step["kind"]
    payload = step["payload"]
    if kind in {"privacy.sync", "user.cleanup", "user.hide", "user.restore", "row.reconcile", "rows.visibility"}:
        return await jobs.run_handler_inline(state, kind, payload)
    if kind == "user.nickname_rename":
        from shortlist.server.services.people.user_sync import rename_after_nickname

        error = await rename_after_nickname(state, payload["was_called"])
        if error:
            raise _RetryLater(error)
        return {"renamed": sorted(payload["was_called"])}
    if kind == "row.rename":
        from shortlist.server.services.rows.collection_reconcile import run_row_rename_from_plex

        current = _current_name_template(state, payload["slug"])
        if not current:
            return {"renamed": [], "error": None}
        # The row may have been renamed again since this was queued. Plex still wears this step's old name, which
        # the later step does not look for, so this one takes it straight to the current name.
        result = await run_row_rename_from_plex(state, **{**payload, "new_template": current})
        if result.passing_error:
            raise _RetryLater(result.passing_error)
        return {"renamed": result.renames, "error": result.error}
    if kind == "poster.reset":
        from shortlist.server.services.rows.collection_reconcile import run_poster_reset

        if not _wants_default_artwork(state, payload["slug"]):
            return {"reset": [], "error": None}
        reset, error = await run_poster_reset(state, **payload)
        if error:
            # No run puts Plex's own artwork back, so only a retry of this step can.
            raise _RetryLater(error)
        return {"reset": reset, "error": None}
    if kind == "requests.card_text":
        from shortlist.server.services.requests.card_text import rewrite_card_text

        # It blocks on TMDB and the database.
        rewritten, error = await asyncio.to_thread(rewrite_card_text, state)
        if error:
            # Nothing else rewrites a card already listed, so only a retry of this step can.
            raise _RetryLater(error)
        return {"rewritten": rewritten}
    if kind in LOCAL_STEP_KINDS:
        return apply_local_step(state, step)
    raise AssertionError(f"validated unsupported convergence step {kind!r}")


@jobs.handler(CONVERGE_JOB)
async def _converge(state, payload: dict, *, job_id: int) -> dict:
    steps = validate_convergence_steps(payload.get("steps", []))
    domain = payload.get("domain")
    if domain not in _DOMAINS:
        raise ValueError(f"unknown convergence domain {domain!r}")
    completed = set(payload.get("completed_steps", []))
    failed: list[str] = []
    for index, step in enumerate(steps):
        if index in completed:
            continue
        try:
            result = await _run_step(state, step)
        except _RetryLater as error:
            failed.append(f"{step['kind']}: {error}")
            continue
        _checkpoint(state, job_id, index, result or {})
    if failed:
        raise RuntimeError(f"{len(failed)} step(s) failed and will be retried. {'; '.join(failed)}")
    return {"domain": domain, "completed_steps": len(steps), "detail": f"Applied {len(steps)} ordered step(s)"}


__all__ = [
    "CONVERGE_JOB",
    "ConvergenceStep",
    "cache_invalidate_step",
    "card_text_step",
    "cleanup_step",
    "convergence_payload",
    "hide_step",
    "log_configure_step",
    "nickname_rename_step",
    "poster_reset_step",
    "privacy_sync_step",
    "queue_convergence_in_session",
    "reconcile_step",
    "restore_step",
    "row_rename_step",
    "schedule_rebuild_step",
    "validate_convergence_steps",
    "visibility_step",
]
