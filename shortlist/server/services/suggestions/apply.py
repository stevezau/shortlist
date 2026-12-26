"""Saving an accepted change as an ordinary row edit: the same checks, audit and Plex work as a PATCH."""

from __future__ import annotations

import asyncio

from shortlist.server.services import jobs
from shortlist.server.services.convergence import queue_convergence_in_session
from shortlist.server.services.local_effects import apply_local_steps
from shortlist.server.services.rows.mutations import apply_row_edit, prepare_row_edit


async def edit_row(state, collection_id: int, values: dict, *, actor: dict) -> None:
    """Change ``values`` on one row. Only fields that move no libraries belong here: none are read from Plex.

    Raises:
        HTTPException: 404 for a row that is gone, 422 when the row refuses the change.
    """

    def save() -> tuple[list[dict], bool, str]:
        with state.sessions() as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # checked against the rows, then written
            edit = prepare_row_edit(session, state.secrets, collection_id, values)
            steps = apply_row_edit(session, state.secrets, edit, actor=actor).steps
            queued = bool(steps) and (
                queue_convergence_in_session(session, steps, domain="rows", effect_key=f"row-{collection_id}")
                is not None
            )
            slug = edit.collection.slug
            session.commit()
            return steps, queued, slug

    steps, queued, slug = await asyncio.to_thread(save)
    apply_local_steps(state, steps)
    if queued:
        await jobs.drain_now(state, f"row '{slug}' was edited")
