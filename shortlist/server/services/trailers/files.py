"""The stand-in files on disk. Every write and delete stays inside a folder the owner named for trailers.

A film is ``<name> {tmdb-N} {edition-Trailer}/<the same>.mp4``. A show is
``<name> {tmdb-N}/Season 00/<name> - S00E00.Trailer.mp4``. Only the first folder's name is stored; the file is
derived from it, so a stored value can never name anything else.
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path

from shortlist.engine.models import MediaType
from shortlist.server.services.trailers import card

CLIP = card.STANDARD_CLIP
#: Written into each folder when it is set up. An unmounted share is an empty folder without it, so it is never
#: read as "no clips".
MARKER = ".shortlist-trailers"
#: Clips written before each one carried its own mark (`card.signed`). They stay listed, or the ones already on
#: people's disks could never be cleaned up.
OUR_CLIPS = frozenset({"e414e177ce218f926aaafff28666a3c2ef3e2844cbc8aadcffe0617a23e90aef"})
#: No clip of ours is larger, so nothing larger is read to find out.
_CLIP_CEILING_BYTES = 5 * 1024 * 1024
_TITLE_BYTES = 120

#: A half-written clip, left when Shortlist was stopped mid-write.
_PARTIAL = re.compile(r"\.[0-9a-f]{32}\.part")
_UNSAFE = re.compile(r'[/\\:*?"<>|{}\x00-\x1f\x7f]')
_MOVIE_FILE = re.compile(r"/(?P<n>[^/]+ \{tmdb-\d+\} \{edition-Trailer\})/(?P=n)\.mp4$")
_SHOW_FILE = re.compile(r"/[^/]+ \{tmdb-\d+\}/Season 00/[^/]+ - S00E00\.Trailer\.mp4$")


class TrailerFileError(RuntimeError):
    """A file or folder that may not be written or deleted. The message is for the owner."""


def clean_title(title: str) -> str:
    """``title`` without path characters or leading dots, short enough for a file name."""
    text = " ".join(_UNSAFE.sub(" ", title).split()).lstrip(". ")
    text = text.encode()[:_TITLE_BYTES].decode(errors="ignore").strip()
    return text or "Untitled"


def folder_name(media: MediaType, title: str, year: int | None, tmdb_id: int) -> str:
    name = f"{clean_title(title)} ({year})" if year else clean_title(title)
    edition = " {edition-Trailer}" if media is MediaType.MOVIE else ""
    return f"{name} {{tmdb-{tmdb_id}}}{edition}"


def file_in(media: MediaType, folder: str) -> str:
    """The clip's path below the trailer folder, for a stored folder name."""
    if media is MediaType.MOVIE:
        return f"{folder}/{folder}.mp4"
    name = re.sub(r" \{tmdb-\d+\}$", "", folder)
    return f"{folder}/Season 00/{name} - S00E00.Trailer.mp4"


def plex_dir(path: str) -> str:
    """A folder as Plex names it, with forward slashes and none at the end, as `library_files` gives its paths."""
    return path.replace("\\", "/").rstrip("/")


def is_ours(media: MediaType, file: str) -> bool:
    """Whether a file Plex lists has the shape of a stand-in, in whichever folder of the library it is.

    Another tool's trailers can have it too, so this never decides what may be deleted.
    """
    return bool((_MOVIE_FILE if media is MediaType.MOVIE else _SHOW_FILE).search(file))


def folder_of(media: MediaType, file: str) -> str:
    """The title folder of a stand-in Plex lists, as `folder_name` made it."""
    return file.split("/")[-2 if media is MediaType.MOVIE else -3]


def is_below(path: str, folder: str) -> bool:
    """Whether Plex's ``path`` is ``folder`` or inside it."""
    base, path = plex_dir(folder), plex_dir(path)
    return path == base or path.startswith(base + "/")


def folder_problem(root: str) -> str:
    """Why nothing may be written to or read from ``root``, or "" when it is a set-up trailer folder."""
    path = Path(root)
    if not root or not path.is_absolute():
        return "Give the folder's full path."
    if not path.is_dir():
        return "Shortlist can't find this folder. Check that it is mounted into the container."
    if not (path / MARKER).is_file():
        return (
            f"The {MARKER} file is missing, so this folder may not be mounted. "
            "For a new folder, press Check. In safe mode, first remove SHORTLIST_DRY_RUN and restart Shortlist."
        )
    if not os.access(path, os.W_OK | os.X_OK):
        return "Shortlist can't write to this folder."
    return ""


def set_up(root: str) -> str:
    """Write the marker into an empty folder. Returns why it could not, or ""."""
    path = Path(root)
    if not root or not path.is_absolute() or not path.is_dir() or (path / MARKER).exists():
        return ""
    if any(path.iterdir()):
        return "This folder has other files in it. Use a new, empty folder."
    try:
        (path / MARKER).write_text("Shortlist keeps its clips here.\n")
    except OSError:
        return "Shortlist can't write to this folder."
    return ""


def can_write(root: str) -> bool:
    probe = Path(root) / f".write-test-{uuid.uuid4().hex}"
    try:
        probe.write_bytes(b"")
        probe.unlink()
    except OSError:
        return False
    return True


def _inside(root: str, relative: str) -> Path:
    """``root / relative``, refused when any part is a symlink or it resolves outside ``root``."""
    base = Path(root).resolve(strict=True)
    path = base
    for part in Path(relative).parts:
        if part in ("..", ".") or Path(part).is_absolute():
            raise TrailerFileError("That path leaves the clip folder.")
        path = path / part
        if path.is_symlink():
            raise TrailerFileError(f"'{part}' is a link, so Shortlist leaves it alone.")
    if not path.resolve().is_relative_to(base):
        raise TrailerFileError("That path leaves the clip folder.")
    return path


def write(root: str, media: MediaType, folder: str, video: bytes | None = None) -> None:
    """Put ``video``, or the standard clip, at its place under ``root``. A clip already there is left as it is.

    Raises:
        TrailerFileError: The folder is not set up, or something other than our clip is in the way.
    """
    if problem := folder_problem(root):
        raise TrailerFileError(problem)
    target = _inside(root, file_in(media, folder))
    title_folder = _inside(root, folder)
    _clear_partials(target.parent)
    others = [p for p in title_folder.rglob("*") if not p.is_dir() and p != target] if title_folder.exists() else []
    if others or (target.exists() and not _is_our_clip(target)):
        raise TrailerFileError("A file of this title is already in the folder.")
    if target.exists():
        return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _put(target, video or CLIP.read_bytes(), over_ours=False)
    except (OSError, TrailerFileError):
        _drop_empty(target.parent, title_folder)
        raise


def differs(root: str, media: MediaType, folder: str, video: bytes) -> bool:
    """Whether this title's clip is ours and is not ``video``."""
    if problem := folder_problem(root):
        raise TrailerFileError(problem)
    target = _inside(root, file_in(media, folder))
    return _is_our_clip(target) and target.read_bytes() != video


def renew(root: str, media: MediaType, folder: str, video: bytes) -> bool:
    """Replace a clip of ours that differs from ``video``. Returns whether it did.

    Raises:
        TrailerFileError: The folder is not set up, the path leads outside it, or the clip was just replaced.
    """
    if not differs(root, media, folder, video):
        return False
    _put(_inside(root, file_in(media, folder)), video, over_ours=True)
    return True


def _put(target: Path, video: bytes, *, over_ours: bool) -> None:
    """Write beside ``target`` and rename, so Plex never scans half a clip.

    The place is looked at again just before the rename: writing to a slow share takes long enough for somebody
    to put a file of their own there.
    """
    partial = target.with_name(f".{uuid.uuid4().hex}.part")
    try:
        partial.write_bytes(video)
        if target.is_symlink() or (target.exists() and not (over_ours and _is_our_clip(target))):
            raise TrailerFileError("A file of this title is already in the folder.")
        partial.replace(target)
    except (OSError, TrailerFileError):
        partial.unlink(missing_ok=True)
        raise


def _clear_partials(folder: Path) -> None:
    if folder.is_dir():
        for path in folder.iterdir():
            if _PARTIAL.fullmatch(path.name) and path.is_file() and not path.is_symlink():
                path.unlink()


def _is_our_clip(path: Path) -> bool:
    if not path.is_file() or path.stat().st_size > _CLIP_CEILING_BYTES:
        return False
    data = path.read_bytes()
    return card.is_signed(data) or hashlib.sha256(data).hexdigest() in OUR_CLIPS


def _drop_empty(folder: Path, title_folder: Path) -> None:
    """Remove a clip's own folders, innermost first, where nothing is left in them."""
    for directory in dict.fromkeys((folder, title_folder)):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()


def holds_clip(root: str, media: MediaType, folder: str) -> bool:
    """Whether ``root`` is a set-up trailer folder with this title's clip in it."""
    if folder_problem(root):
        return False
    try:
        return _is_our_clip(_inside(root, file_in(media, folder)))
    except (TrailerFileError, OSError):
        return False


def delete(root: str, media: MediaType, folder: str) -> None:
    """Delete one recorded clip, then its own folders if that left them empty. Never recursive.

    Raises:
        TrailerFileError: The folder is not set up, or the file is not one Shortlist may delete.
    """
    if problem := folder_problem(root):
        raise TrailerFileError(problem)
    target = _inside(root, file_in(media, folder))
    if target.exists():
        if not _is_our_clip(target):
            raise TrailerFileError("The file there is not a Shortlist clip, so it was left alone.")
        target.unlink()
    _clear_partials(target.parent)
    _drop_empty(target.parent, _inside(root, folder))
