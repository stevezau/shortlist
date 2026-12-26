"""The refusal that stands behind a contents-only refresh (`engine.refresh`).

Such a run may change the members, the item order and the name of a collection that already exists. Every write
plexapi makes goes through one ``requests`` session, so the refusal sits there: whatever code reaches it later,
a create, delete, label, hub, poster or watch-state call raises before it is sent.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlsplit

import requests
from loguru import logger

_READS = frozenset({"GET", "HEAD", "OPTIONS"})
_COLLECTION = r"/library/(?:collections|metadata)/(?P<key>\d+)"
_ITEMS = re.compile(_COLLECTION + r"/items$")
_ITEM = re.compile(_COLLECTION + r"/items/\d+$")
_MOVE = re.compile(_COLLECTION + r"/items/\d+/move$")
_PREFS = re.compile(_COLLECTION + r"/prefs$")
_SECTION = re.compile(r"/library/sections/\d+/all$")
_RENAME_PARAMS = frozenset({"type", "id", "title.value", "title.locked"})


class ContentsOnlyRefused(RuntimeError):
    """A contents-only run tried to write something other than a row's members, order or name."""


class ContentsGuard:
    """Refuses every PMS write except those three, on collections named with `allow`."""

    def __init__(self) -> None:
        self._allowed: set[int] = set()

    def allow(self, rating_key: int) -> None:
        """Let this collection be written. Call only once its labels have been read and are all there."""
        self._allowed.add(int(rating_key))

    def install(self, session: requests.Session) -> None:
        send = session.request

        def guarded(method, url, *args, **kwargs):
            self.check(str(method), str(url), kwargs.get("params"))
            return send(method, url, *args, **kwargs)

        session.request = guarded  # type: ignore[method-assign]

    def check(self, method: str, url: str, params: object = None) -> None:
        """Raise `ContentsOnlyRefused` unless this request is a read or one of the three allowed writes."""
        parts = urlsplit(url)
        path = parts.path
        pairs = [*parse_qsl(parts.query, keep_blank_values=True)]
        pairs += params.items() if isinstance(params, dict) else [("params", params)] if params else []
        query = dict(pairs)
        method = method.upper()
        # `/:/scrobble` and its kind change watch state with a GET.
        if method in _READS and "/:/" not in path:
            return
        # A name given twice could be read one way here and another by Plex.
        if len(query) == len(pairs) and self._permitted(method, path, query):
            return
        # The path only: a query can carry a token.
        logger.error("contents-only refresh: refused {} {}", method, path)
        raise ContentsOnlyRefused(f"a contents-only refresh may not {method} {path}")

    def _permitted(self, method: str, path: str, query: dict) -> bool:
        if method == "PUT" and _SECTION.search(path):
            key = str(query.get("id", ""))
            return set(query) <= _RENAME_PARAMS and "title.value" in query and key.isdigit() and self._ours(key)
        shapes = {
            "PUT": ((_ITEMS, {"uri"}), (_MOVE, {"after"}), (_PREFS, {"collectionSort"})),
            "DELETE": ((_ITEM, set()),),
        }
        for pattern, params in shapes.get(method, ()):
            found = pattern.search(path)
            if found and set(query) <= params:
                return self._ours(found["key"])
        return False

    def _ours(self, key: str) -> bool:
        return int(key) in self._allowed
