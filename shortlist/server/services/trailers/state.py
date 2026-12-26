"""What Shortlist remembers about the trailer libraries."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.server.db.models import TRAILER_ON_DISK, TrailerFile
from shortlist.server.settings_store import TRAILERS_STATE_KEY, SettingsStore

#: ``(media, tmdb id)``, the pair a title is stored under.
Key = tuple[str, int]


@dataclass
class Outcome:
    """What one pass did, or in safe mode would do."""

    dry_run: bool
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    no_access: int = 0

    def detail(self) -> str:
        if not self.dry_run:
            parts = [f"Added {len(self.added)} trailer(s), removed {len(self.removed)}"]
        else:
            parts = [f"Would add {len(self.added)} trailer(s) and remove {len(self.removed)}"]
            parts += [f"Add: {', '.join(self.added)}"] if self.added else []
            parts += [f"Remove: {', '.join(self.removed)}"] if self.removed else []
        return ". ".join([*parts, *self.problems])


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
        select(TrailerFile.section_key).where(TrailerFile.state.in_(TRAILER_ON_DISK)).distinct()
    ).scalars()
    return frozenset(map(str, [*accepted.values(), *holding])) - {""}
