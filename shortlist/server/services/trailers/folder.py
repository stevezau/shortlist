"""Finding a folder that both Shortlist and the Plex server can open, for the clips.

The clips folder's name starts with a dot, so Plex skips it when it scans the folder around it (PMS 1.43.6). That lets
it sit next to the owner's libraries, or inside one, and still be a folder of its own in both.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_clips import folder_below, parent_folder
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.server.services.trailers import files

NAME = ".shortlist-clips"
#: File systems a container has of its own, which no media folder is on.
_OWN_FILE_SYSTEMS = frozenset(
    ("autofs", "cgroup", "cgroup2", "devpts", "devtmpfs", "mqueue", "nsfs", "overlay", "proc", "sysfs", "tmpfs")
)


@dataclass(frozen=True)
class SharedFolder:
    """One folder, as Shortlist sees it and as the Plex server sees it."""

    local: str
    plex: str


def places(libraries: Iterable[str], chosen: Sequence[str]) -> list[str]:
    """Where the clips could go, as Plex sees it, best first: the folders around the chosen libraries, nearest first,
    then the chosen libraries' own folders.

    Args:
        libraries: Every folder of every library on the server.
        chosen: The folders of the libraries the row will be in.
    """
    every = {files.plex_dir(folder) for folder in libraries}

    def in_a_library(folder: str) -> bool:
        path = files.plex_dir(folder)
        return any(path == other or path.startswith(other + "/") for other in every)

    around: list[str] = []
    for folder in chosen:
        while (above := parent_folder(folder)) not in ("/", folder) and not above.endswith(":\\"):
            around.append(above)
            folder = above
    return list(dict.fromkeys([*(folder for folder in around if not in_a_library(folder)), *chosen]))


def mounted(mounts: str = "/proc/self/mountinfo") -> list[str]:
    """The folders added to this container, or mounted on this computer."""
    try:
        lines = Path(mounts).read_text().splitlines()
    except OSError:
        return []
    found = []
    for line in lines:
        fields, _, source = line.partition(" - ")
        path = fields.split()[4].replace("\\040", " ")
        if source.split()[0] not in _OWN_FILE_SYSTEMS and path not in ("/", "/config") and _writable(path):
            found.append(path)
    return found


def _writable(path: str) -> bool:
    return os.path.isdir(path) and os.access(path, os.W_OK | os.X_OK)


def _folders_in(path: str) -> set[str]:
    try:
        with os.scandir(path) as entries:
            return {entry.name for entry in entries if entry.is_dir() and not entry.name.startswith(".")}
    except OSError:
        return set()


def find(plex: PlexClient, candidates: Sequence[str], *, given: str = "") -> list[SharedFolder]:
    """Which of ``candidates`` Shortlist can write to, best first, then the folders away from the libraries that both
    have at the same path. Writes nothing.

    A container may have a folder under another name, and a folder of the same name may be another one, so they are
    compared by what they hold. `prove` settles whether one really is the same.

    Args:
        plex: The owner's server.
        candidates: Folders as Plex sees them, from `places`.
        given: The folder as Shortlist sees it, when the owner typed one.
    """
    here = [str(Path(given))] if given else mounted()
    found = []
    for candidate in candidates:
        theirs = {_name(path) for path in plex.subfolders(candidate)}
        for local in here if given else [candidate, *here]:
            # One Plex sees nothing in can't be compared, so only its own name speaks for it.
            alike = theirs <= _folders_in(local) if theirs else local == candidate
            if alike and _writable(local):
                found.append(SharedFolder(local, candidate))
    for local in here:
        theirs = {_name(path) for path in plex.subfolders(local)}
        if _writable(local) and theirs <= _folders_in(local) and local in plex.subfolders(parent_folder(local)):
            found.append(SharedFolder(local, local))
    return list(dict.fromkeys(found))


def _name(path: str) -> str:
    return files.plex_dir(path).rsplit("/", 1)[-1]


def prove(plex: PlexClient, shared: SharedFolder) -> str:
    """Have Plex list something Shortlist just put in the clips folder. Returns why it can't, or "". Leaves nothing."""
    clips = Path(shared.local) / NAME
    probe, new = clips / f"check-{uuid.uuid4().hex}", not clips.exists()
    try:
        probe.mkdir(parents=True)
    except OSError as e:
        logger.warning("trailers: the clips folder could not be made ({})", describe_error(e))
        return f"Shortlist can't write to {shared.local}. Give it write access to that folder."
    try:
        listed = plex.subfolders(folder_below(shared.plex, NAME))
    finally:
        probe.rmdir()
        if new:
            clips.rmdir()
    if probe.name in {_name(path) for path in listed}:
        return ""
    return (
        f"{shared.plex} in Plex and {shared.local} in Shortlist are not the same folder. "
        "Check the folders in both Docker setups."
    )
