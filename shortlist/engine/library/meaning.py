"""What a title is about, as text, and the reading of that text into vectors.

The vector is made on this server from the text alone, so the text and the model are all it depends on: a title
whose text did not change keeps its vector whatever Plex does to its ratingKey, and one film in two libraries has
one vector.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from shortlist.engine.models import MediaType

if TYPE_CHECKING:
    from shortlist.engine.library.embedder import Embedder
    from shortlist.engine.library.table import LibraryTable, TitleRow

#: Change it, and `table._SCHEMA_VERSION` with it, when the model, its dimensions or the way text is fed to it
#: change. The file is then built again with every vector new.
_MODEL_VERSION = "mdbr-leaf-ir@4262131b:256"
_MAX_GENRES = 2
_MAX_CAST = 3
#: Texts given to one worker process. Each batch is saved as it arrives.
_CHUNK = 512


@dataclass(frozen=True)
class ReadResult:
    """Vectors made by one pass, and texts still without one."""

    done: int
    left: int


def title_text(row: TitleRow) -> str:
    """The text a title's vector is made from. The measured shape: change it and `_MODEL_VERSION` together."""
    year = f" ({row.year})" if row.year else ""
    genres = ", ".join(row.genres.split("\n")[:_MAX_GENRES])
    kind = "TV series." if row.media == MediaType.SHOW else "film."
    parts = [f"{row.title}{year}.", genres, kind]
    if directors := row.directors.split("\n")[0]:
        parts.append(f"Directed by {directors}.")
    if cast := ", ".join(row.cast.split("\n")[:_MAX_CAST]):
        parts.append(f"Starring {cast}.")
    parts += [row.tagline, row.summary]
    return " ".join(part for part in parts if part)


def text_key(text: str) -> str:
    """What a vector is filed under."""
    return hashlib.sha256(f"{_MODEL_VERSION}\n{text}".encode("utf-8", "replace")).hexdigest()[:32]


def read_missing(table: LibraryTable, embedder: Embedder, *, stop_after_s: float) -> ReadResult:
    """Make the vectors the table lacks, saving each batch as it arrives, then tidy the unused ones.

    A pass that stops, on time or by a crash, loses at most one batch; the next one carries on.

    Args:
        table: The library table.
        embedder: Makes the vectors.
        stop_after_s: Start no more work after this long.

    Returns:
        How many vectors were made and how many texts are still without one.

    Raises:
        EmbedderError: The model could not run. What was saved stays.
        sqlite3.Error: The table could not be written.
    """
    deadline = time.monotonic() + stop_after_s
    done = 0
    while (remaining := deadline - time.monotonic()) > 0:
        missing = table.missing_texts(_CHUNK)
        if not missing:
            break
        keys = iter(key for key, _ in missing)

        def save(vectors: list[bytes], keys=keys) -> None:
            table.save_vectors([(next(keys), vector) for vector in vectors])

        made = len(embedder.embed([text for _, text in missing], on_batch=save, stop_after_s=remaining))
        done += made
        if made < len(missing):
            break
    table.tidy_vectors(time.time())
    return ReadResult(done=done, left=len(table.missing_texts(-1)))
