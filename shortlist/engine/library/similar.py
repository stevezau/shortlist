"""Which titles are alike, from their vectors (`meaning.py`).

Both searches answer None when they cannot answer (no vectors yet, too few titles read, numpy unusable), and the
caller then does what it did before. numpy is imported on first use: it needs a processor newer than 2009, and a
server without one must still start.
"""

from __future__ import annotations

import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any

from loguru import logger

from shortlist.engine.library.embedder import VECTOR_BYTES, Embedder, EmbedderError
from shortlist.engine.library.meaning import text_key, title_text
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType

#: Under this share of vectors, an answer would leave out too much of the library to be worth giving.
_READY_SHARE = 0.8
_REMEMBERED_QUERIES = 64
#: A model process that hung took two minutes to give up on, and a run may need it for every person.
_REST_AFTER_FAILURE_S = 600.0
#: Ranked titles read back from the table at a time, while `keep` passes some over.
_READ_CHUNK = 200


@dataclass(frozen=True)
class _Snapshot:
    """The table's vectors as arrays, one entry per title row that has one. Never changed once built."""

    revision: int
    #: ``(section_key, media)`` -> ``(title rows, title rows with a vector)``.
    tally: dict[tuple[str, str], tuple[int, int]]
    sections: Any
    media: Any
    tmdb_ids: Any
    rating_keys: Any
    #: Unit vectors, as the model made them.
    vectors: Any
    #: media -> the mean vector of its distinct titles.
    means: dict[str, Any]
    #: Each row's length once its media type's mean is taken off.
    centred_lengths: Any


class SimilarTitles:
    """Search the library table by meaning. Safe to use from several threads."""

    def __init__(self, table: LibraryTable, embedder: Embedder | None):
        self.table = table
        self.embedder = embedder
        self._lock = threading.Lock()
        #: Searches from several threads take turns: each model process peaks near 280 MB.
        self._one_process = threading.Lock()
        self._resting_until = 0.0
        self._snapshot: _Snapshot | None = None
        self._queries: OrderedDict[str, bytes] = OrderedDict()
        self._numpy: Any = None

    def nearest(
        self,
        to: TitleRow | Sequence[TitleRow],
        *,
        media: MediaType | None = None,
        section_keys: Collection[str] = (),
        limit: int = 20,
        among: Collection[int] | None = None,
        keep: Callable[[TitleRow], bool] | None = None,
    ) -> list[TitleRow] | None:
        """The titles most like ``to``, most alike first, never ``to`` itself, one per TMDB title.

        Args:
            to: A title of the library, or one `prepare` was given. With several, each title is judged by the one
                it is most like, these too by the others, and those with no vector yet are passed over.
            media: Only films or only shows.
            section_keys: Only these libraries; empty is every library.
            limit: Most titles returned.
            among: Only these ratingKeys. Quicker than ``keep`` when few titles pass.
            keep: Titles it answers False for are passed over and do not count towards ``limit``.

        Returns:
            The titles, or None when this cannot be answered. Never raises.
        """
        try:
            np = self._import_numpy()
            if np is None:
                return None
            given = [to] if isinstance(to, TitleRow) else list(to)
            keys = [text_key(title_text(row)) for row in given]
            held = self.table.vectors_for(keys)
            read = [
                (row, held[key])
                for row, key in zip(given, keys, strict=True)
                if len(held.get(key, b"")) == VECTOR_BYTES
            ]
            if len(read) < len(given):
                logger.debug("similar titles: {} of {} title(s) have no vector yet", len(given) - len(read), len(given))
            if not read:
                return None
            snapshot = self._current(np)
            chosen = self._chosen(np, snapshot, media, section_keys)
            if chosen is None:
                return None
            if among is not None:
                chosen = chosen[np.isin(snapshot.rating_keys[chosen], list(among))]
            anchors = np.empty((VECTOR_BYTES // 2, len(read)), dtype=np.float32)
            for n, (row, vector) in enumerate(read):
                anchor = np.frombuffer(vector, "<f2").astype(np.float32) - snapshot.means.get(str(row.media), 0)
                anchors[:, n] = anchor / (np.linalg.norm(anchor) or 1.0)
            # The cosine of each row and each anchor, both less their mean, without holding a centred copy.
            scores = snapshot.vectors[chosen] @ anchors
            for name, mean in snapshot.means.items():
                scores[snapshot.media[chosen] == name] -= mean @ anchors
            for n, (row, _vector) in enumerate(read):
                same = (snapshot.tmdb_ids[chosen] == row.tmdb_id) & (snapshot.media[chosen] == str(row.media))
                scores[same, n] = -np.inf
            scores = scores.max(axis=1) / snapshot.centred_lengths[chosen]
            other = np.isfinite(scores)
            return self._rows(np, snapshot, chosen[other], scores[other], limit, keep)
        except Exception as e:
            logger.warning("similar titles: could not search ({}: {})", type(e).__name__, e)
            return None

    def matching(
        self,
        words: str,
        *,
        media: MediaType | None = None,
        section_keys: Collection[str] = (),
        limit: int = 20,
        keep: Callable[[TitleRow], bool] | None = None,
    ) -> list[TitleRow] | None:
        """Titles whose story fits a plain description, best first, one per TMDB title.

        Args:
            words: The description.
            media: Only films or only shows.
            section_keys: Only these libraries; empty is every library.
            limit: Most titles returned.
            keep: Titles it answers False for are passed over and do not count towards ``limit``.

        Returns:
            The titles, or None when this cannot be answered. Never raises.
        """
        try:
            np = self._import_numpy()
            if np is None or self.embedder is None:
                return None
            words = " ".join(words.split())
            if not words:
                return []
            snapshot = self._current(np)
            chosen = self._chosen(np, snapshot, media, section_keys)
            if chosen is None:
                return None
            query = np.frombuffer(self._query_vector(self.embedder, words), "<f2").astype(np.float32)
            return self._rows(np, snapshot, chosen, snapshot.vectors[chosen] @ query, limit, keep)
        except Exception as e:
            logger.warning("similar titles: could not search by description ({}: {})", type(e).__name__, e)
            return None

    def prepare(self, rows: Sequence[TitleRow]) -> None:
        """Make the vectors `nearest` will need for titles the library does not hold, in one go. Never raises."""
        try:
            if self.embedder is None or not rows or self._import_numpy() is None:
                return
            texts = {text_key(text): text for text in map(title_text, rows)}
            held = self.table.vectors_for(list(texts))
            missing = [key for key in texts if key not in held]
            if missing:
                vectors = self._embed(self.embedder, [texts[key] for key in missing])
                self.table.save_vectors(list(zip(missing, vectors, strict=True)))
        except Exception as e:
            logger.warning("similar titles: could not read {} title(s) ({}: {})", len(rows), type(e).__name__, e)

    def _import_numpy(self):
        with self._lock:
            if self._numpy is None:
                try:
                    import numpy

                    self._numpy = numpy
                except Exception as e:
                    logger.warning("similar titles: off, numpy cannot run here ({}: {})", type(e).__name__, e)
                    self._numpy = False
            return self._numpy or None

    def _embed(self, embedder: Embedder, texts: list[str], *, query: bool = False) -> list[bytes]:
        with self._one_process:
            if time.monotonic() < self._resting_until:
                raise EmbedderError("the model failed a few minutes ago")
            try:
                return embedder.embed(texts, query=query)
            except EmbedderError:
                self._resting_until = time.monotonic() + _REST_AFTER_FAILURE_S
                raise

    def _query_vector(self, embedder: Embedder, words: str) -> bytes:
        with self._lock:
            if words in self._queries:
                self._queries.move_to_end(words)
                return self._queries[words]
        vector = self._embed(embedder, [words], query=True)[0]
        with self._lock:
            self._queries[words] = vector
            while len(self._queries) > _REMEMBERED_QUERIES:
                self._queries.popitem(last=False)
        return vector

    def _current(self, np) -> _Snapshot:
        with self._lock:
            # Read before the rows: a write in between is then picked up by the next search.
            revision = self.table.revision()
            if self._snapshot is None or self._snapshot.revision != revision:
                self._snapshot = self._build(np, revision)
            return self._snapshot

    def _build(self, np, revision: int) -> _Snapshot:
        total: Counter = Counter()
        ready = []
        for row in self.table.vector_rows():
            total[row[0], row[1]] += 1
            if row[4] is not None and len(row[4]) == VECTOR_BYTES:
                ready.append(row)
        read = Counter((row[0], row[1]) for row in ready)
        media = np.array([row[1] for row in ready], dtype=str)
        tmdb_ids = np.array([row[2] for row in ready], dtype=np.int64)
        vectors = np.frombuffer(b"".join(row[4] for row in ready), "<f2").astype(np.float32)
        vectors = vectors.reshape(len(ready), VECTOR_BYTES // 2)

        means: dict[str, Any] = {}
        lengths = np.ones(len(ready), dtype=np.float32)
        for name in set(media.tolist()):
            rows = np.flatnonzero(media == name)
            # One per title, so a film held in two libraries counts once.
            distinct = rows[np.unique(tmdb_ids[rows], return_index=True)[1]]
            means[name] = vectors[distinct].mean(axis=0)
            lengths[rows] = np.linalg.norm(vectors[rows] - means[name], axis=1)
        lengths[lengths == 0] = 1.0

        return _Snapshot(
            revision=revision,
            tally={key: (count, read[key]) for key, count in total.items()},
            sections=np.array([row[0] for row in ready], dtype=str),
            media=media,
            tmdb_ids=tmdb_ids,
            rating_keys=np.array([row[3] for row in ready], dtype=np.int64),
            vectors=vectors,
            means=means,
            centred_lengths=lengths,
        )

    @staticmethod
    def _chosen(np, snapshot: _Snapshot, media: MediaType | None, section_keys: Collection[str]):
        """The snapshot rows in the asked media type and libraries, or None when too few of them are read."""
        wanted = {str(key) for key in section_keys}
        counts = [
            count
            for (section, name), count in snapshot.tally.items()
            if (not wanted or section in wanted) and (media is None or name == str(media))
        ]
        total, ready = sum(c[0] for c in counts), sum(c[1] for c in counts)
        if not ready or ready < _READY_SHARE * total:
            return None
        mask = np.ones(len(snapshot.media), dtype=bool)
        if media is not None:
            mask &= snapshot.media == str(media)
        if wanted:
            mask &= np.isin(snapshot.sections, list(wanted))
        return np.flatnonzero(mask)

    def _rows(self, np, snapshot: _Snapshot, chosen, scores, limit: int, keep) -> list[TitleRow]:
        ranked = snapshot.rating_keys[chosen[np.argsort(-scores, kind="stable")]].tolist()
        found: dict[tuple[MediaType, int], TitleRow] = {}
        for start in range(0, len(ranked), _READ_CHUNK):
            if len(found) >= limit:
                break
            for row in self.table.get(ranked[start : start + _READ_CHUNK]):
                if len(found) >= limit:
                    break
                if keep is None or keep(row):
                    found.setdefault((row.media, row.tmdb_id), row)
        return list(found.values())
