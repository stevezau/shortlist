"""Downloading a company's program, checking it and keeping it up to date.

Nothing is in the image: a program is fetched from its company when the owner first signs in, and checked against what
the company says it adds up to.
"""

from __future__ import annotations

import base64
import hashlib
import platform
import re
import shutil
import tarfile
import time
from collections.abc import Callable
from pathlib import Path

import httpx
from loguru import logger

from shortlist.server.services.plans.programs.base import Place, Program, Release

#: A program that stops working is replaced by a newer one only when it is older than this.
FRESH_FOR_S = 7 * 24 * 3600
_MOST_BYTES = 800_000_000
#: Where a download is put until it is whole. One cut short by a restart is not a program.
_COMING = "coming"
#: A version names a folder here, and the company's server says what it is.
_VERSION = re.compile(r"\d[\w.+-]{0,99}", re.ASCII)
_ARCHES = {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}


class InstallError(RuntimeError):
    """The program could not be fetched. Its message is ours, so a page can show it."""


def arch() -> str | None:
    """This machine as the companies name it, or None when none of them has a program for it."""
    if platform.system() != "Linux" or platform.libc_ver()[0] != "glibc":
        return None
    return _ARCHES.get(platform.machine().lower())


def installed(place: Place) -> Path | None:
    """The program as it was last fetched, or None."""
    found = [path for path in (place.root / "program").glob("*/run") if path.parent.name != _COMING]
    return max(found, key=lambda path: path.stat().st_mtime, default=None)


def is_fresh(program: Path) -> bool:
    return time.time() - program.stat().st_mtime < FRESH_FOR_S


def install(program: Program, place: Place, on_percent: Callable[[int], None] = lambda _percent: None) -> Path:
    """Fetch the newest version, unless it is the one already here, and return the program's path.

    Raises:
        InstallError: with the reason, in words for the owner.
    """
    machine = arch()
    if machine is None:
        raise InstallError(f"{program.title} has no program for this kind of server.")
    here = installed(place)
    try:
        with httpx.Client(timeout=60, follow_redirects=True) as http:
            release = program.release(http, machine)
            if not _VERSION.fullmatch(release.version):
                raise ValueError("that is not a version")
            if here is not None and here.parent.name == release.version:
                here.touch()
                return here
            return _fetch(http, program, place, release, on_percent)
    except (httpx.HTTPError, ValueError, KeyError, StopIteration, tarfile.TarError) as error:
        logger.warning("plans: could not fetch the {} program ({})", program.id, type(error).__name__)
        raise InstallError(f"Shortlist couldn't download {program.title}'s program. Try again in a moment.") from None
    except OSError as error:
        logger.warning("plans: could not save the {} program ({})", program.id, error.strerror or type(error).__name__)
        raise InstallError(
            f"Shortlist couldn't save {program.title}'s program. Check that the config folder has 1 GB free."
        ) from None


def _fetch(
    http: httpx.Client, program: Program, place: Place, release: Release, on_percent: Callable[[int], None]
) -> Path:
    shelf = place.root / "program"
    coming = shelf / _COMING
    shutil.rmtree(coming, ignore_errors=True)
    coming.mkdir(parents=True)
    download = coming / "download"
    try:
        _download(http, release, download, on_percent)
        ready = coming / "run"
        if program.packed_as:
            with tarfile.open(download) as packed:
                inside = packed.extractfile(program.packed_as)
                if inside is None:
                    raise ValueError("the download does not hold the program")
                with ready.open("wb") as file:
                    shutil.copyfileobj(inside, file, 1024 * 1024)
            download.unlink()
        else:
            download.rename(ready)
        ready.chmod(0o755)
        kept = shelf / release.version
        shutil.rmtree(kept, ignore_errors=True)
        coming.rename(kept)
    finally:
        shutil.rmtree(coming, ignore_errors=True)
    for older in shelf.iterdir():
        if older != kept:
            shutil.rmtree(older, ignore_errors=True)
    logger.info("plans: fetched {} {}", program.id, release.version)
    return kept / "run"


def _download(http: httpx.Client, release: Release, into: Path, on_percent: Callable[[int], None]) -> None:
    adds_up_to = hashlib.new(release.algorithm)
    fetched, shown = 0, -1
    with http.stream("GET", release.url) as response, into.open("wb") as file:
        response.raise_for_status()
        whole = int(response.headers.get("content-length") or 0)
        for chunk in response.iter_bytes(1024 * 1024):
            fetched += len(chunk)
            if fetched > _MOST_BYTES:
                raise ValueError("the download is far too large")
            file.write(chunk)
            adds_up_to.update(chunk)
            percent = min(99, fetched * 100 // whole) if whole else 0
            if percent != shown:
                shown = percent
                on_percent(percent)
    if release.digest not in (adds_up_to.hexdigest(), base64.b64encode(adds_up_to.digest()).decode()):
        raise ValueError("the download does not add up")
