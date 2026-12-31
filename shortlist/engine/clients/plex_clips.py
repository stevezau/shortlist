"""What `PlexClient` does for Shortlist's stand-in clips: the folder they are in, the items Plex makes of them, and the
fields that keep those items off the shelves.

A clip shares a library with the owner's real films and shows, and Plex puts the real title into the clip's own item
when it lands (a film without Plex Pass, a show always). So the caller proves an item holds only our clip before it is
edited, and `release_item` puts every field back once the real title is in it. Measured on PMS 1.43.6.
"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

import httpx
import requests
from plexapi.server import PlexServer

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.guids import parse_tmdb_guid
from shortlist.engine.models import MediaType

#: The label Agregarr puts on every trailer it adds as a stand-in ("placeholder") for a title the server does not have
#: (issue #151), hardcoded there (bitr8/agregarr-dev, PlaceholderCreation.ts): on the film's own item, or on the show
#: of a Season 00 / S00E00 trailer. Our clips have the same shape and carry it too.
PLACEHOLDER_LABEL = "trailer-placeholder"

#: 1 January 2000 and 1900: a clip shows as neither newly added nor newly released.
_ADDED_AT = 946684800
_RELEASED = "1900-01-01"
_SORT_LAST = "zzz "
#: In the file name of a film's stand-in, ours and Agregarr's alike.
_TRAILER_EDITION = "{edition-Trailer}"
_IDS_PER_READ = 100
_PAGE = 200


class LibraryFoldersError(RuntimeError):
    """A library's folders could not be changed safely. The message is for the owner."""

    def __init__(self, message: str, *, sent: bool = False) -> None:
        super().__init__(message)
        self.sent = sent  # whether Plex was asked for a change first


@dataclass(frozen=True)
class ClipsWaiting:
    """Clips of one folder that were on their way into a library when they were last looked at, so nobody has written
    down which items they are."""

    section_key: str
    media_type: MediaType
    folder: str  # as the Plex server sees it, with forward slashes
    since: datetime


@dataclass(frozen=True)
class LibraryFile:
    """One file in a library, with the items Plex made for it: a film, or a show with its season and episode."""

    file: str  # as the Plex server sees it, with forward slashes
    tmdb_id: int | None
    rating_key: int  # the film or the show
    items: tuple[tuple[int, int], ...]  # (Plex type number, rating key): 1 film, or 2 show, 3 season, 4 episode


@dataclass(frozen=True)
class LibraryFolders:
    """One library as `GET /library/sections` has it now."""

    key: str
    agent: str
    folders: tuple[str, ...]
    scanning: bool


@dataclass(frozen=True)
class ClipItem:
    """The item a clip is in, or was, as one account sees it."""

    rating_key: int
    section_key: str
    files: tuple[str, ...]  # a film's, with forward slashes; a show's are on its episodes
    episodes: int  # 0 for a film
    plays: int
    last_played: int
    held_back: bool  # `hold_back` has edited it, and `release_item` has not undone that
    sorted_last: bool  # its sort title is still the one `hold_back` wrote


def parent_folder(path: str) -> str:
    """The folder above ``path``, which may be a Windows server's. The top one is its own parent."""
    slash = "\\" if "\\" in path and "/" not in path else "/"
    head = path.rstrip(slash).rpartition(slash)[0]
    if slash == "\\" and head.endswith(":"):
        return head + slash
    return head or slash


def folder_below(path: str, *names: str) -> str:
    """``names`` below ``path``, written the way that server writes a path."""
    slash = "\\" if "\\" in path and "/" not in path else "/"
    return slash.join([path.rstrip(slash), *names])


def _files(element: ET.Element) -> tuple[str, ...]:
    return tuple((part.get("file") or "").replace("\\", "/") for part in element.iter("Part"))


def _tmdb_id(element: ET.Element) -> int | None:
    ids = (parse_tmdb_guid(guid.get("id", "")) for guid in element.findall("Guid"))
    return next((found for found in ids if found is not None), None)


class ClipReads:
    """The part of `PlexClient` that `server.services.trailers` uses."""

    _server: PlexServer
    _http: requests.Session
    _token: str
    _timeout: int

    #: The items Shortlist's own stand-in clips were matched to, and the clips it has yet to find the items of
    #: (`server.services.trailers`). Set by whoever builds the client, before its first read. The real title can since
    #: have joined one of the items, so ask `own_clips` whether it still is a clip.
    clip_keys: frozenset[int] = frozenset()
    clips_waiting: tuple[ClipsWaiting, ...] = ()
    _seasons_seen: dict[int, set[str]]

    def _read_clips(self, path: str, params: dict | None = None, *, page: tuple[int, int] | None = None) -> ET.Element:
        headers = {"X-Plex-Token": self._token}
        if page:
            headers |= {"X-Plex-Container-Start": str(page[0]), "X-Plex-Container-Size": str(page[1])}
        url = self._server.url(path, includeToken=False)
        r = http_retry.get(url, params=params, headers=headers, timeout=self._timeout)
        r.raise_for_status()
        return ET.fromstring(r.text)

    def _write_clips(self, path: str, params: dict | list) -> None:
        url = self._server.url(path, includeToken=False)
        r = self._http.put(url, params=params, headers={"X-Plex-Token": self._token}, timeout=self._timeout)
        r.raise_for_status()

    # The folder

    def subfolders(self, path: str) -> list[str]:
        """The folders Plex sees directly inside ``path``. Plex leaves hidden ones out, and answers a folder it can't
        open with none."""
        return [str(found.path) for found in self._server.browse(path, includeFiles=False) if found]

    def library_folders(self, section_key: str | int) -> LibraryFolders | None:
        """A library's folders and whether Plex is scanning it, read now. None when it is gone."""
        for section in self._read_clips("/library/sections"):
            if section.get("key") == str(section_key):
                return LibraryFolders(
                    key=str(section_key),
                    agent=section.get("agent", ""),
                    folders=tuple(found.get("path", "") for found in section.findall("Location")),
                    scanning=section.get("refreshing") == "1",
                )
        return None

    def add_library_folder(self, section_key: str | int, folder: str) -> bool:
        """Add a folder to a library, keeping every one it has. Plex then scans the library by itself, unless
        the owner has switched "Scan my library automatically" off.

        Returns:
            Whether it had to be added.

        Raises:
            LibraryFoldersError: The library is gone, or Plex can't open one of its folders now.
        """
        before = self._library_to_edit(section_key)
        if folder in before.folders:
            return False
        self._set_folders(before, before.folders, [folder])
        return True

    def remove_library_folder(self, section_key: str | int, folder: str) -> bool:
        """Take a folder out of a library, keeping every other one.

        Returns:
            Whether it was there.

        Raises:
            LibraryFoldersError: It is the only one, or Plex can't open one of the others now.
        """
        if (found := self.library_folders(section_key)) is None or folder not in found.folders:
            return False
        before = self._library_to_edit(section_key, leaving=folder)
        rest = [kept for kept in before.folders if kept != folder]
        if not rest:
            raise LibraryFoldersError("The clips folder is this library's only folder, so it was left there.")
        self._set_folders(before, rest, [])
        return True

    def _library_to_edit(self, section_key: str | int, *, leaving: str = "") -> LibraryFolders:
        """Plex takes the whole list of folders on every edit, and empties what it is not given. So the list is only
        written back while Plex can open each folder that stays in it."""
        library = self.library_folders(section_key)
        if library is None or not library.folders or not library.agent:
            raise LibraryFoldersError("Plex no longer has that library.")
        for folder in library.folders:
            if folder != leaving and not self._sees(folder):
                raise LibraryFoldersError(f"Plex can't open {folder} right now, so the library was left as it is.")
        return library

    def _sees(self, folder: str) -> bool:
        if folder in self.subfolders(parent_folder(folder)):
            return True
        # A hidden folder, a share or the top of a drive is never listed, but what is in it is.
        return bool(self.subfolders(folder))

    def _set_folders(self, before: LibraryFolders, kept: Sequence[str], new: Sequence[str]) -> None:
        """Give a library the folders ``kept`` and ``new``. One the owner adds meanwhile stays, unless it lands in the
        moment between the read here and the edit: Plex has no way to add or remove just one."""

        def put(folders: Iterable[str]) -> None:
            fields = [("agent", before.agent), *(("location", folder) for folder in folders)]
            self._write_clips(f"/library/sections/{before.key}", fields)

        # Looking into each folder takes a while on a sleeping disk, and Plex would lose one added in that time.
        now = self.library_folders(before.key)
        if now is None or now.folders != before.folders:
            raise LibraryFoldersError("The library's folders were being changed in Plex, so it was left as it is.")
        put([*kept, *new])
        after = self.library_folders(before.key)
        found = after.folders if after is not None else ()
        lost = [folder for folder in kept if folder not in found]
        if lost:
            put([*found, *lost])
            raise LibraryFoldersError("Plex dropped a folder of the library, so it was put back.", sent=True)
        if set(found) & (set(before.folders) - set(kept)) or not set(new) <= set(found):
            raise LibraryFoldersError("Plex didn't take the change to the library's folders.", sent=True)

    def empties_trash(self) -> bool:
        """Whether Plex takes a deleted file's title out of the library after a scan. Without it the title stays."""
        for setting in self._read_clips("/:/prefs"):
            if setting.get("id") == "autoEmptyTrash":
                return setting.get("value") in ("1", "true")
        return True

    def scan_folder(self, section_key: str | int, folder: str) -> None:
        """Ask Plex to look at one folder of a library again. Plex answers 200 and does nothing when the library has
        never held anything, and removes nothing when the folder is empty."""
        self._read_scan(section_key, {"path": folder})

    def scan_library(self, section_key: str | int) -> None:
        """Ask Plex to look at a whole library again."""
        self._read_scan(section_key, None)

    def _read_scan(self, section_key: str | int, params: dict | None) -> None:
        url = self._server.url(f"/library/sections/{section_key}/refresh", includeToken=False)
        r = http_retry.get(url, params=params, headers={"X-Plex-Token": self._token}, timeout=self._timeout)
        r.raise_for_status()

    # The items

    def files_added_since(self, section_key: str | int, media_type: MediaType, since: datetime) -> list[LibraryFile]:
        """Every file whose film or episode was added to a library at or after ``since``, with its TMDB id."""
        plex_type, oldest = (1 if media_type is MediaType.MOVIE else 4), since.timestamp()
        found: list[ET.Element] = []
        while True:
            page = list(
                self._read_clips(
                    f"/library/sections/{section_key}/all",
                    {"type": plex_type, "sort": "addedAt:desc", "includeGuids": 1},
                    page=(len(found), _PAGE),
                )
            )
            fresh = [element for element in page if int(element.get("addedAt") or 0) >= oldest]
            found += fresh
            if len(fresh) < _PAGE:
                break
        return self._library_files(media_type, found)

    def files_of(self, media_type: MediaType, rating_keys: Sequence[int]) -> list[LibraryFile]:
        """Every file of these films or shows, whenever it was added, with its TMDB id."""
        if media_type is MediaType.MOVIE:
            return self._library_files(media_type, list(self._items(rating_keys, guids=True)))
        leaves: list[ET.Element] = []
        for key in rating_keys:
            try:
                leaves += self._read_clips(f"/library/metadata/{key}/allLeaves")
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 404:  # Plex has just dropped the show
                    raise
        return self._library_files(media_type, leaves)

    def _library_files(self, media_type: MediaType, found: list[ET.Element]) -> list[LibraryFile]:
        if media_type is MediaType.MOVIE:
            keys = [int(element.get("ratingKey", 0)) for element in found]
            owners = {key: (_tmdb_id(element), ((1, key),)) for key, element in zip(keys, found, strict=True)}
            rows = list(zip(keys, keys, found, strict=True))
        else:
            shows = {int(element.get("grandparentRatingKey", 0)) for element in found}
            ids = {int(show.get("ratingKey", 0)): _tmdb_id(show) for show in self._items(sorted(shows), guids=True)}
            owners, rows = {}, []
            for element in found:
                key, show = int(element.get("ratingKey", 0)), int(element.get("grandparentRatingKey", 0))
                season = int(element.get("parentRatingKey", 0))
                owners[key] = (ids.get(show), ((2, show), (3, season), (4, key)))
                rows.append((key, show, element))
        return [
            LibraryFile(file, owners[key][0], owner, owners[key][1])
            for key, owner, element in rows
            for file in _files(element)
        ]

    def _items(self, rating_keys: Sequence[int], *, guids: bool = False) -> Iterable[ET.Element]:
        """These items as this client's account sees them. One that is gone, or hidden from it, is left out."""
        for start in range(0, len(rating_keys), _IDS_PER_READ):
            batch = ",".join(map(str, rating_keys[start : start + _IDS_PER_READ]))
            url = self._server.url(f"/library/metadata/{batch}", includeToken=False)
            params = {"includeGuids": 1} if guids else None
            r = http_retry.get(url, params=params, headers={"X-Plex-Token": self._token}, timeout=self._timeout)
            if r.status_code == 404:  # none of them is there
                continue
            r.raise_for_status()
            yield from ET.fromstring(r.text)

    def clip_items(self, rating_keys: Sequence[int]) -> dict[int, ClipItem]:
        """What is in each of these films and shows now, and what this client's account has played of them."""
        found = {}
        for element in self._items(rating_keys):
            key = int(element.get("ratingKey", 0))
            sorted_last = element.get("titleSort", "").startswith(_SORT_LAST)
            found[key] = ClipItem(
                rating_key=key,
                section_key=element.get("librarySectionID", ""),
                files=_files(element),
                episodes=int(element.get("leafCount") or 0),
                plays=int(element.get("viewCount") or 0),
                last_played=int(element.get("lastViewedAt") or 0),
                # Any will do: the owner or Kometa may have changed some, and the release date is the last thing Plex
                # puts back.
                held_back=sorted_last
                or element.get("originallyAvailableAt") == _RELEASED
                or element.get("addedAt") == str(_ADDED_AT),
                sorted_last=sorted_last,
            )
        return found

    def holds_real_title(self, item: ClipItem) -> bool:
        """Whether the real film, or an episode of the real show, is in this item, beside our clip or without it."""
        if item.files:
            return any(_TRAILER_EDITION not in file for file in item.files)
        return item.episodes > 1 or bool(self._season_numbers(item.rating_key) - {"0"})

    def _season_numbers(self, show_key: int) -> set[str]:
        # The "All episodes" entry a real PMS lists beside the seasons has no index.
        seasons = self._read_clips(f"/library/metadata/{show_key}/children")
        return {index for season in seasons if (index := season.get("index")) is not None}

    def _seasons_once(self, show_key: int) -> set[str]:
        """`_season_numbers`, read once per client: each library read and every clip asks for the same shows."""
        if show_key not in self._seasons_seen:
            self._seasons_seen[show_key] = self._season_numbers(show_key)
        return self._seasons_seen[show_key]

    def clip_files(self, item: ClipItem) -> tuple[str, ...]:
        """Every file of a film, or of a show's episodes, with forward slashes. Agregarr's trailer of the same title
        shares an item with our clip."""
        return item.files or _files(self._read_clips(f"/library/metadata/{item.rating_key}/allLeaves"))

    def _find_own_clips(self) -> dict[int, str]:
        """The items that hold a clip of ours and nothing real, each with its library's key.

        Plex says, not the label: a clip has none until it has been held back.
        """
        keys = set(self.clip_keys)
        for waiting in self.clips_waiting:
            for found in self.files_added_since(waiting.section_key, waiting.media_type, waiting.since):
                if found.file.startswith(f"{waiting.folder}/"):
                    keys.add(found.rating_key)

        def is_a_clip(item: ClipItem) -> bool:
            if item.files:
                return not self.holds_real_title(item)
            return item.episodes <= 1 and not self._seasons_once(item.rating_key) - {"0"}

        return {key: item.section_key for key, item in self.clip_items(sorted(keys)).items() if is_a_clip(item)}

    def hold_back(self, section_key: str | int, item: LibraryFile, title: str, year: int | None) -> None:
        """Label a clip's item and keep it off the shelves: old dates, no ratings, and last in the alphabet.

        Writing the release date moves the year with it, so the year is written too. The caller proves the item is ours.
        """
        dates = {
            "addedAt.value": _ADDED_AT,
            "addedAt.locked": 1,
            "originallyAvailableAt.value": _RELEASED,
            "originallyAvailableAt.locked": 1,
        }
        owner_only = {
            "rating.value": "",
            "rating.locked": 1,
            "audienceRating.value": "",
            "audienceRating.locked": 1,
            "titleSort.value": f"{_SORT_LAST}{title}",
            "titleSort.locked": 1,
            "label[0].tag.tag": PLACEHOLDER_LABEL,
            "label.locked": 1,
        }
        if year:
            owner_only |= {"year.value": year, "year.locked": 1}
        for plex_type, rating_key in reversed(item.items):  # the show last, so `ClipItem.held_back` means all of it
            fields = dates | owner_only if rating_key == item.rating_key else dates
            self._edit_clip(section_key, plex_type, rating_key, fields)

    def release_item(
        self,
        section_key: str | int,
        media_type: MediaType,
        rating_key: int,
        *,
        still_a_trailer: bool = False,
        own_sort_title: bool = False,
    ) -> None:
        """Undo `hold_back` on an item our clip has left, and have Plex fill the fields in again. It is then new.

        The caller proves the item was held back (`ClipItem.held_back`), since this takes the owner's own locks off.

        ``still_a_trailer`` keeps the label, for an item that holds another tool's trailer and not the real title.
        ``own_sort_title`` keeps the sort title, which somebody has changed since.
        """
        locks = ("originallyAvailableAt", "year", "rating", "audienceRating", "addedAt")
        fields = {f"{name}.locked": 0 for name in locks} | {"addedAt.value": int(time.time())}
        if not own_sort_title:
            fields["titleSort.locked"] = 0
        if not still_a_trailer:
            fields |= {"label.locked": 0, "label[].tag.tag-": PLACEHOLDER_LABEL}
        self._edit_clip(section_key, 1 if media_type is MediaType.MOVIE else 2, rating_key, fields)
        self._write_clips(f"/library/metadata/{rating_key}/refresh", {})

    def _edit_clip(self, section_key: str | int, plex_type: int, rating_key: int, fields: dict) -> None:
        self._write_clips(f"/library/sections/{section_key}/all", {"type": plex_type, "id": rating_key, **fields})
