"""A stand-in for the model: 256 numbers from the words, so texts that share words come out alike."""

from __future__ import annotations

import hashlib
import struct
from pathlib import Path

from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MediaType


def vector(*numbers: float) -> bytes:
    """A stored vector with these leading numbers, scaled to length 1."""
    padded = [*numbers, *[0.0] * (256 - len(numbers))]
    length = sum(n * n for n in padded) ** 0.5 or 1.0
    return struct.pack("<256e", *(n / length for n in padded))


def words_vector(text: str) -> bytes:
    numbers = [0.0] * 256
    for word in text.lower().split():
        numbers[hashlib.sha256(word.strip(".,").encode()).digest()[0]] += 1.0
    return vector(*numbers)


class FakeEmbedder:
    model_dir = Path("no-model")

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.queries: list[str] = []

    def why_not(self) -> str | None:
        return None

    def embed(self, texts, *, query=False, on_batch=None, stop_after_s=None) -> list[bytes]:
        if query:
            self.queries.extend(texts)
        else:
            self.calls.append(list(texts))
        made: list[bytes] = []
        for start in range(0, len(texts), 16):
            batch = [words_vector(text) for text in texts[start : start + 16]]
            made += batch
            if on_batch:
                on_batch(batch)
        return made


def title(rating_key: int, name: str, **kwargs) -> TitleRow:
    defaults = {"section_key": "1", "tmdb_id": rating_key + 1000, "media": MediaType.MOVIE}
    return TitleRow(rating_key=rating_key, title=name, **{**defaults, **kwargs})
