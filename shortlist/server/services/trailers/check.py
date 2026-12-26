"""The Check button, and the same proof before every prepare: may Shortlist put clips in this folder and library?

Read only, but for the marker file a first Check writes into an empty folder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import PlexClient, section_kind
from shortlist.engine.clients.seerr import SeerrClient
from shortlist.engine.models import MediaType
from shortlist.server.services.trailers import files
from shortlist.server.settings_store import SettingsStore

SCANNED = (
    "Overseerr scans this library, so it would treat every trailer as a title you already have. "
    "Use a library it doesn't scan."
)


@dataclass(frozen=True)
class Folders:
    """One kind's two settings: the folder as Shortlist sees it, and as the Plex server sees it."""

    local: str
    plex: str

    @property
    def set(self) -> bool:
        return bool(self.local and self.plex)


def folders_of(store: SettingsStore) -> dict[MediaType, Folders]:
    return {
        media: Folders(
            str(store.get(f"trailers.{kind}_path") or "").strip(),
            str(store.get(f"trailers.{kind}_plex_path") or "").strip(),
        )
        for media, kind in ((MediaType.MOVIE, "movie"), (MediaType.SHOW, "show"))
    }


@dataclass
class Result:
    ok: bool = False
    section_key: str = ""
    #: The library was read and holds files that are not ours, so it is no trailer library.
    holds_others: bool = False
    steps: list[dict] = field(default_factory=list)  # {label, ok, message}
    notes: list[str] = field(default_factory=list)

    @property
    def problem(self) -> str:
        return next((step["message"] for step in self.steps if not step["ok"]), "")

    def step(self, label: str, problem: str = "") -> bool:
        self.steps.append({"label": label, "ok": not problem, "message": problem})
        return not problem


def _within(path: str, base: str) -> bool:
    base, path = files.plex_dir(base), files.plex_dir(path)
    return path == base or path.startswith(base + "/")


def check_media(
    plex: PlexClient,
    media: MediaType,
    folders: Folders,
    *,
    seerr: SeerrClient | None,
    set_up: bool,
) -> Result:
    """Prove one kind's folder and library, stopping at the first thing that is wrong.

    Args:
        plex: The owner's server.
        media: Films or shows.
        folders: The two folder settings.
        seerr: The connected Overseerr or Seerr, or None when none is connected.
        set_up: Write the marker into an empty folder first. Only the owner's Check does, and only while no
            clip is recorded: otherwise an unmounted share would be set up as a new folder.
    """
    result = Result()
    if not folders.set:
        result.step("Folders", "Give the folder as Shortlist sees it and as Plex sees it.")
        return result
    if not result.step("Folder exists", "" if Path(folders.local).is_dir() else files.folder_problem(folders.local)):
        return result
    refused = files.set_up(folders.local) if set_up else ""
    if not result.step("Folder is set up", refused or _marker_problem(folders.local)):
        return result
    writable = "" if files.can_write(folders.local) else "Shortlist can't write to this folder."
    if not result.step("Folder is writable", writable):
        return result

    kind = "films" if media is MediaType.MOVIE else "TV shows"
    try:
        found = [
            section
            for section in plex.sections()
            if section_kind(section) is media and any(_within(folders.plex, path) for path in section.locations)
        ]
    except Exception as e:
        logger.warning("trailers: Plex's libraries could not be read ({})", describe_error(e))
        result.step("Plex library", "Plex's libraries could not be read. Check the Plex connection, then try again.")
        return result
    if len(found) != 1:
        none = f"No Plex library of {kind} has a folder that holds {folders.plex}."
        many = f"More than one Plex library of {kind} holds {folders.plex}."
        result.step("Plex library", many if found else none)
        return result
    section = found[0]
    result.step("Plex library")
    result.section_key = str(section.key)

    try:
        listed = plex.library_files(section.key, media)
    except Exception as e:
        logger.warning("trailers: library {} could not be read ({})", section.key, describe_error(e))
        result.step("Library holds only trailers", f"'{section.title}' could not be read. Try again.")
        return result
    foreign = [item for item in listed if not files.is_ours(media, item.file, folders.plex)]
    result.holds_others = bool(foreign)
    message = f"'{section.title}' holds other files. Use a library that holds only Shortlist's trailers."
    if not result.step("Library holds only trailers", message if foreign else ""):
        return result

    if seerr is not None and not result.step("Overseerr does not scan it", _scan_problem(seerr, result.section_key)):
        return result
    result.ok = True
    if not plex.has_plex_pass():
        result.notes.append("This server has no Plex Pass, so there may be no trailer to play on a title's page.")
    try:
        shown = plex.recently_added_shown(section.key)
    except Exception as e:
        logger.warning("trailers: library {}'s shelves could not be read ({})", section.key, describe_error(e))
        shown = True
    if shown:
        result.notes.append(
            f"Switch off \"Recently Added\" for '{section.title}' in Plex "
            "(Settings, Manage, Libraries, Manage recommendations)."
        )
    return result


def _marker_problem(local: str) -> str:
    return "" if (Path(local) / files.MARKER).is_file() else files.folder_problem(local)


def _scan_problem(seerr: SeerrClient, section_key: str) -> str:
    try:
        libraries = seerr.scanned_libraries()
        scanned = any(str(entry.get("id")) == section_key and entry.get("enabled") for entry in libraries)
    except Exception as e:
        logger.warning("trailers: Overseerr's libraries could not be read ({})", describe_error(e))
        return "Shortlist couldn't ask Overseerr which libraries it scans. Check its connection, then try again."
    return SCANNED if scanned else ""
