"""What Shortlist remembers about its clips: whether the row is on, the clips folder and the libraries it is part of."""

from __future__ import annotations

import errno
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.orm import Session

from shortlist.engine.clients.plex_clips import ClipsWaiting, folder_below
from shortlist.engine.models import MediaType
from shortlist.server.db.models import TrailerFile
from shortlist.server.services.trailers.files import plex_dir
from shortlist.server.settings_store import TRAILERS_STATE_KEY, SettingsStore
from shortlist.server.text import count_of

#: ``(media, tmdb id)``, the pair a title is stored under.
Key = tuple[str, int]

#: How far the clocks of Shortlist and Plex may be apart.
CLOCKS_APART = timedelta(hours=1)
#: Held while the clips folder is made or taken away, so turning on never meets the end of turning off.
FOLDER_LOCK = threading.Lock()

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
    #: ``(library key, folder as Plex sees it)`` where a clip changed or went since the last scan (`removal.settle`).
    unscanned: set[tuple[str, str]] = field(default_factory=set)
    #: Clips are written that Plex had not listed yet, because it is still scanning or there were many.
    waiting: int = 0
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


#: The two folders inside the clips folder.
_SUBFOLDER = {MediaType.MOVIE: "films", MediaType.SHOW: "tv"}


@dataclass(frozen=True)
class Setup:
    """How the row was turned on."""

    on: bool = False
    local: str = ""  # the clips folder, as Shortlist sees it
    plex: str = ""  # the same folder, as the Plex server sees it
    libraries: Mapping[MediaType, str] = field(default_factory=dict)

    def root(self, media: MediaType) -> str:
        return str(Path(self.local) / _SUBFOLDER[media])

    def plex_root(self, media: MediaType) -> str:
        return folder_below(self.plex, _SUBFOLDER[media])


def setup_of(session: Session) -> Setup:
    saved = read(session)
    folder = saved.get("folder") or {}
    return Setup(
        on=bool(saved.get("on")) and bool(folder),
        local=str(folder.get("local") or ""),
        plex=str(folder.get("plex") or ""),
        libraries={MediaType(kind): str(key) for kind, key in (saved.get("libraries") or {}).items() if key},
    )


def clip_keys(session: Session) -> frozenset[int]:
    """The rating keys of every item in Plex a clip of ours was matched to. It may have left one, or been joined."""
    listed = session.query(TrailerFile.rating_key).filter(TrailerFile.rating_key.is_not(None))
    return frozenset(key for (key,) in listed)


def clips_waiting(session: Session) -> tuple[ClipsWaiting, ...]:
    """The clips Plex may list without Shortlist knowing which item each one is, by library and folder."""
    unknown = session.query(TrailerFile).filter(
        TrailerFile.state.in_(("new", "leaving")), TrailerFile.rating_key.is_(None)
    )
    oldest: dict[tuple[str, str, str], datetime] = {}
    for record in unknown:
        place = record.section_key, record.media, record.plex_root
        oldest[place] = min(record.made_at, oldest.get(place, record.made_at))
    return tuple(
        ClipsWaiting(library, MediaType(media), plex_dir(folder), since - CLOCKS_APART)
        for (library, media, folder), since in oldest.items()
    )


def read(session: Session) -> dict:
    return dict(SettingsStore(session).get(TRAILERS_STATE_KEY) or {})


def update_in_transaction(session: Session, **changes) -> None:
    """Change parts of the stored state. The caller owns the transaction."""
    SettingsStore(session).set_in_transaction(TRAILERS_STATE_KEY, {**read(session), **changes})


def searched(session: Session) -> dict[str, dict[str, str]]:
    """Per row and person, when an AI last looked for titles for them."""
    return read(session).get("searched") or {}
