"""Follow-up steps that change only this running process: the live schedule, the log level, the Plex read cache.

They write nothing to Plex, so they apply as soon as their change commits. Queued with the Plex steps they would
wait behind a run in progress, and be lost behind a Plex step that fails. Boot rebuilds all three from the
database, so none needs a durable job.
"""

from __future__ import annotations

from types import SimpleNamespace

from loguru import logger

#: The step kinds applied here. A job queued before an upgrade may still hold them (`assistant.converge`).
LOCAL_STEP_KINDS = frozenset({"schedule.rebuild", "log.configure", "cache.invalidate"})


def without_local_steps(steps: list[dict]) -> list[dict]:
    """The steps that still need a job: those that write to Plex."""
    return [step for step in steps if step["kind"] not in LOCAL_STEP_KINDS]


def apply_local_step(state, step: dict) -> dict:
    """Apply one local step and return what it did."""
    kind = step["kind"]
    if kind == "schedule.rebuild":
        from shortlist.server.scheduler import rebuild_schedule

        rebuild_schedule(SimpleNamespace(state=state))
        return {"rebuilt": True}
    if kind == "log.configure":
        from shortlist.logging_config import configure_logging

        configure_logging(step["payload"]["level"])
        return {"level": step["payload"]["level"]}
    if kind == "cache.invalidate":
        from shortlist.server.services.settings.connection_choices import invalidate_plex_reads

        invalidate_plex_reads(state)
        return {"invalidated": True}
    raise ValueError(f"{kind!r} is not a local step")


def apply_local_steps(state, steps: list[dict] | tuple[dict, ...]) -> None:
    """Apply the local ones among ``steps``, after their change has committed.

    A failure is logged and not raised: the change is saved, and a restart applies it.
    """
    for step in steps:
        if step["kind"] not in LOCAL_STEP_KINDS:
            continue
        try:
            apply_local_step(state, step)
        except Exception:
            logger.exception("could not apply {} after saving; restart Shortlist to apply it", step["kind"])
