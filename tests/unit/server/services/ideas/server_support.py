"""A made-up server, for counting facts about it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MediaType
from shortlist.server.services.ideas.server_facts import Key, Server, Sitting, Watch, count_facts

NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
MOVIE, SHOW = MediaType.MOVIE, MediaType.SHOW


def title(tmdb_id: int, media: MediaType = MOVIE, **values) -> TitleRow:
    word = "Film" if media is MOVIE else "Show"
    return TitleRow("1", 1000 + tmdb_id, tmdb_id, media, values.pop("title", f"{word} {tmdb_id}"), **values)


def server(
    titles: list[TitleRow],
    watched: dict[int, dict[Key, Watch]] | None = None,
    *,
    people: int | None = None,
    sittings: tuple[Sitting, ...] = (),
    saved: dict[int, set[Key]] | None = None,
    opened: set[Key] = frozenset(),
) -> Server:
    watched = watched or {}
    seen = {key for theirs in watched.values() for key in theirs}
    everyone = range(1, (people or len(watched)) + 1)
    held = {(row.media, row.tmdb_id): row for row in titles}
    return Server(NOW, held, frozenset(everyone), watched, frozenset(seen | opened), sittings, saved or {})


def days_ago(days: float, **values) -> Watch:
    return Watch(NOW - timedelta(days=days), values.pop("plays", 1), **values)


def said(about: Server) -> str:
    return "\n".join(fact.text for fact in count_facts(about))
