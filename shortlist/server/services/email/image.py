"""The email's own image, a banner or a logo, kept in the config folder.

It is one file, written whole, so a send never reads half an image. A message carries it inside itself, so this
server needs no address the people emailed can reach.
"""

from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path

from loguru import logger

from shortlist.server.services.email.message import MailImage
from shortlist.server.services.rows.poster_service import MAX_UPLOAD_BYTES, open_upload

#: Twice the card's width, so a banner stays sharp on a phone.
_MAX_WIDTH = 1120
_SUBTYPES = {"PNG": "png", "JPEG": "jpeg"}


def _path(config_dir: Path) -> Path:
    return config_dir / "email" / "image"


def normalize(raw: bytes) -> bytes:
    """An uploaded image as the email carries it: at most 1120 pixels wide, a PNG if any of it is see-through,
    else a JPEG.

    Raises:
        ValueError: The bytes are not an image that can be read, with words for the owner.
    """
    image = open_upload(raw)
    if image.mode in ("1", "P"):
        # Pillow resizes these by dropping pixels, which leaves a banner's lettering ragged.
        image = image.convert("RGBA")
    if image.width > _MAX_WIDTH:
        image = image.resize((_MAX_WIDTH, max(1, round(image.height * _MAX_WIDTH / image.width))))
    out = io.BytesIO()
    if "A" in image.getbands() or "transparency" in image.info:
        image = image.convert("RGBA")
        if image.getextrema()[3][0] < 255:
            image.save(out, format="PNG", optimize=True)
            return out.getvalue()
    image.convert("RGB").save(out, format="JPEG", quality=88)
    return out.getvalue()


def save(config_dir: Path, image: bytes) -> None:
    """Keep ``image``, which `normalize` made, in place of any there was."""
    path = _path(config_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written beside it and moved into place, so a send that reads now gets the old image or the new one.
    handle, partial = tempfile.mkstemp(dir=path.parent, prefix=f"{path.name}.", suffix=".partial")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(image)
        os.replace(partial, path)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise


def remove(config_dir: Path) -> bool:
    """Returns whether there was one."""
    path = _path(config_dir)
    found = path.is_file()
    path.unlink(missing_ok=True)
    return found


def load(config_dir: Path) -> MailImage | None:
    """The saved image, or None. A file that cannot be used is logged and left out: it never stops an email."""
    path = _path(config_dir)
    try:
        if not path.is_file():
            return None
        # Before the read: a new image saved in between is then read again, under its own version.
        held = path.stat()
        if held.st_size > MAX_UPLOAD_BYTES:
            logger.warning("email: the image is over {} bytes, so it was left out", MAX_UPLOAD_BYTES)
            return None
        data = path.read_bytes()
        version = str(held.st_mtime_ns)
        # Only the header is read: `normalize` checked the rest when it was saved.
        from PIL import Image

        with Image.open(io.BytesIO(data)) as header:
            subtype = _SUBTYPES[header.format or ""]
            return MailImage(data, subtype, header.width, header.height, version)
    except (OSError, ImportError, KeyError) as e:
        logger.warning("email: the image could not be read, so it was left out ({})", type(e).__name__)
        return None
