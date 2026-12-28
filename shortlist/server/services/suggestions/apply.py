"""Saving an accepted change as an ordinary row edit: the same checks, audit and Plex work as a PATCH."""

from __future__ import annotations

import asyncio

from shortlist.server.services import jobs
from shortlist.server.services.local_effects import apply_local_steps
from shortlist.server.services.rows.mutations import save_row_edit


async def edit_row(state, collection_id: int, values: dict, *, actor: dict) -> None:
    """Change ``values`` on one row. Only fields that move no libraries belong here: none are read from Plex.

    Raises:
        HTTPException: 404 for a row that is gone, 422 when the row refuses the change.
    """

    def save() -> tuple[list[dict], bool, str]:
        with state.sessions() as session:
            row, steps, queued = save_row_edit(session, state.secrets, collection_id, values, actor=actor)
            slug = row.slug
            session.commit()
            return steps, queued, slug

    steps, queued, slug = await asyncio.to_thread(save)
    apply_local_steps(state, steps)
    if queued:
        await jobs.drain_briefly(state, f"row '{slug}' was edited")
