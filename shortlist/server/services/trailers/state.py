"""What Shortlist remembers about the trailer libraries."""

from __future__ import annotations

import errno
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.server.db.models import TRAILER_ON_DISK, TrailerFile
from shortlist.server.settings_store import TRAILERS_STATE_KEY, SettingsStore
from shortlist.server.text import count_of

#: ``(media, tmdb id)``, the pair a title is stored under.
Key = tuple[str, int]

#: What the disk said, in the owner's words.
_DISK_REASONS = {
    errno.ENOSPC: "The clips folder's disk is full",
    errno.EROFS: "The clips folder is read-only",
    errno.EACCES: "Shortlist doesn't have permission to change the clips folder",
}


@dataclass
class Outcome:
    """What one pass did, or in safe mode would do."""

    dry_run: bool
    added: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    #: Clips in place that were given new wording.
    reworded: list[str] = field(default_factory=list)
    #: Records a dry run would remove the clip of.
    removing: set[int] = field(default_factory=set)
    no_access: int = 0
    #: Libraries that lost a clip and have not been scanned since (`removal.rescan`).
    unscanned: set[str] = field(default_factory=set)
    #: Where in ``problems`` each reason is told, the first title it stopped, and every clip it has stopped.
    _told: dict[str, tuple[int, str, set[object]]] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return bool(self.added or self.removed or self.reworded or self.problems)

    def could_not(self, title: str, why: object, *, clip: int | None = None) -> None:
        """Note what stopped a title's clip. One reason is told once, and counts each clip once."""
        disk = _DISK_REASONS.get(why.errno) if isinstance(why, OSError) else None
        reason = disk or str(why).rstrip(".")
        at, first, stopped = self._told.get(reason, (len(self.problems), title, set()))
        if not stopped:
            self.problems.append("")
        stopped.add(object() if clip is None else clip)
        self._told[reason] = at, first, stopped
        more = len(stopped) - 1
        self.problems[at] = f"{first}{f' and {more} more' if more else ''}: {reason}"

    def detail(self) -> str:
        if not self.dry_run:
            parts = [f"Added {len(self.added)} and removed {count_of(len(self.removed), 'clip')}"]
            parts += [f"Changed the words on {len(self.reworded)}"] if self.reworded else []
        else:
            parts = [f"Would add {len(self.added)} and remove {count_of(len(self.removed), 'clip')}"]
            parts += [f"Add: {', '.join(self.added)}"] if self.added else []
            parts += [f"Remove: {', '.join(self.removed)}"] if self.removed else []
            parts += [f"Would change the words on {len(self.reworded)}"] if self.reworded else []
        *before, last = [*parts, *self.problems]
        return ". ".join([*(part.rstrip(".") for part in before), last])


def read(session: Session) -> dict:
    return dict(SettingsStore(session).get(TRAILERS_STATE_KEY) or {})


def update_in_transaction(session: Session, **changes) -> None:
    """Change parts of the stored state. The caller owns the transaction."""
    SettingsStore(session).set_in_transaction(TRAILERS_STATE_KEY, {**read(session), **changes})


def library_keys(session: Session) -> frozenset[str]:
    """Every library that holds, or was accepted to hold, trailer stand-ins.

    A library stays one while any clip of ours is recorded in it, and then until `removal.let_go` has seen it
    empty, so changing the settings never turns stand-ins back into titles the server holds.
    """
    store = SettingsStore(session)
    saved = read(session)
    accepted = {
        kind: key for kind, key in (saved.get("libraries") or {}).items() if store.get(f"trailers.{kind}_plex_path")
    }
    holding = session.execute(
        select(TrailerFile.section_key).where(TrailerFile.state.in_(TRAILER_ON_DISK)).distinct()
    ).scalars()
    return frozenset(map(str, [*accepted.values(), *(saved.get("leaving") or []), *holding])) - {""}


def clip_folders(session: Session, passed: dict[str, str] | None = None) -> dict[str, list[str]]:
    """Every trailer library not yet handed back, each with every Plex folder our clips were ever in there.

    Folders are only added, so a clip left in one the settings no longer name still keeps its library back.

    Args:
        session: The database session.
        passed: The folder each library just passed its check with.
    """
    saved = read(session)
    known = library_keys(session) | {str(key) for key in (saved.get("libraries") or {}).values()} | set(passed or {})
    folders = {key: set((saved.get("folders") or {}).get(key, [])) for key in known}
    used = [*session.query(TrailerFile.section_key, TrailerFile.plex_root).distinct(), *(passed or {}).items()]
    for key, folder in used:
        if key in folders and folder:
            folders[key].add(folder)
    return {key: sorted(paths) for key, paths in folders.items()}
