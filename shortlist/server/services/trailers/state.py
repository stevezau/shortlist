"""What Shortlist remembers about the trailer libraries."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.server.db.models import TrailerFile
from shortlist.server.settings_store import TRAILERS_STATE_KEY, SettingsStore


def read(session: Session) -> dict:
    return dict(SettingsStore(session).get(TRAILERS_STATE_KEY) or {})


def update_in_transaction(session: Session, **changes) -> None:
    """Change parts of the stored state. The caller owns the transaction."""
    SettingsStore(session).set_in_transaction(TRAILERS_STATE_KEY, {**read(session), **changes})


def library_keys(session: Session) -> frozenset[str]:
    """Every library that holds, or was accepted to hold, trailer stand-ins.

    A library stays one while any clip of ours is recorded in it, so changing the settings never turns
    stand-ins back into titles the server holds. One whose folder setting was cleared is an ordinary library again.
    """
    store = SettingsStore(session)
    saved = read(session).get("libraries") or {}
    accepted = {kind: key for kind, key in saved.items() if store.get(f"trailers.{kind}_plex_path")}
    holding = session.execute(
        select(TrailerFile.section_key).where(TrailerFile.state.in_(("new", "ready"))).distinct()
    ).scalars()
    return frozenset(map(str, [*accepted.values(), *holding])) - {""}
