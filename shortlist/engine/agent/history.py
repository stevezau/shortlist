"""What an agent row's model is told about one person, and what it may not offer them.

Titles, years, dates, amounts, genres and ratings only: nothing that names the person or their account.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from types import SimpleNamespace
from typing import cast

from loguru import logger

from shortlist.engine.context import EngineContext, UserRunReport
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import (
    BlockedSeed,
    EngineConfig,
    MediaType,
    RowSpec,
    UserProfile,
    WatchedItem,
    is_blocked,
    title_with_year,
)
from shortlist.engine.picking.taste import dropped_show
from shortlist.engine.rows.pools import RowPolicy, rating_key_resolver
from shortlist.engine.watching.history import disliked_seed_keys, distinct_recent

#: Room for the most titles a row can ask for (200), which the other tools' limit would cut.
HISTORY_TEXT_MAX = 32_000
_GENRES_NAMED = 5
NOTHING_WATCHED = "Nothing watched yet."


@dataclass(frozen=True)
class Viewer:
    """One person as the tools see them. ``count`` is how many watched titles ``taste`` lists.

    ``hidden`` gets no ID; ``watched`` is offered marked "watched" when it is not also hidden.
    """

    taste: str = NOTHING_WATCHED
    count: int = 0
    #: Those titles with their years, newest first.
    names: tuple[str, ...] = ()
    #: Those they neither dropped nor rated low, as (tmdb_id, media), newest first: what a search is matched to.
    liked: tuple[tuple[int, MediaType], ...] = ()
    hidden: frozenset[tuple[int, MediaType]] = frozenset()
    watched: frozenset[tuple[int, MediaType]] = frozenset()
    blocked: frozenset[BlockedSeed] = frozenset()
    excluded_genres: frozenset[str] = frozenset()


def viewer_of(
    profile: UserProfile,
    table: LibraryTable,
    *,
    share: float,
    media: str,
    unstarted_only: bool,
    titles: int,
    today: date,
    dislike_threshold: float | None = None,
) -> Viewer:
    """``profile`` as the tools see it, judged by the rules delivery applies to the row.

    Args:
        profile: The person, with their watch history read.
        table: The library table, for genres and for a watch with no TMDB id.
        share: The row's share of watched titles; 0 hides everything they have touched.
        media: The row's kind: movie, show or both.
        unstarted_only: Whether the row leaves out shows they have started.
        titles: How many of their newest watched titles to list.
        today: The day dates are counted from.
        dislike_threshold: Their rating, 0 to 10, at or below which a title says nothing about what they like;
            None ignores ratings.
    """
    keys = [item.rating_key for item in profile.rated_history if item.tmdb_id is None and item.rating_key]
    by_rating_key = {row.rating_key: row.tmdb_id for row in table.get(keys)}

    resolve = rating_key_resolver(by_rating_key)

    # RowPolicy is delivery's own reading of a watch record. The share is on the spec, so no config is asked for.
    # Discover is read only during a run: a title the owner watched only there is dropped at delivery instead.
    policy = RowPolicy(
        ctx=cast(EngineContext, SimpleNamespace(discover_watched=None)),
        user=profile,
        cfg=cast(EngineConfig, None),
        specs=[],
        library_index={},
        report=UserRunReport(username="", slug=""),
        resolve=resolve,
    )
    policy.load_watched_breakdown()
    policy.mark_finished_titles()
    spec = RowSpec(
        slug="agent", name_template="", size=0, media=media, watched_pct=share, unstarted_only=unstarted_only
    )

    offered: list[WatchedItem] = []
    for item in profile.history:
        tmdb_id = item.tmdb_id if item.tmdb_id is not None else resolve(item)
        if tmdb_id is None or not is_blocked(profile.blocked_seeds, tmdb_id, item.media_type):
            offered.append(replace(item, tmdb_id=tmdb_id))
    newest = distinct_recent(offered, titles)
    rated = [replace(i, tmdb_id=resolve(i)) if i.tmdb_id is None else i for i in profile.rated_history]
    disliked = disliked_seed_keys(rated, dislike_threshold)
    liked = [(i.tmdb_id, i.media_type) for i in newest if i.tmdb_id is not None and not dropped_show(i)]
    taste, count = _taste(newest, _top_genres(offered, table), today)
    return Viewer(
        taste=taste,
        count=count,
        names=tuple(title_with_year(item.title, item.year) for item in newest[:count]),
        liked=tuple(key for key in liked if key not in disliked),
        hidden=frozenset(policy.pool_exclusions(spec) or ()),
        watched=frozenset(policy.watched_titles),
        blocked=frozenset(profile.blocked_seeds),
        excluded_genres=frozenset(genre.casefold() for genre in profile.excluded_genres),
    )


def _top_genres(history: Sequence[WatchedItem], table: LibraryTable) -> str:
    counts: Counter[str] = Counter()
    for media in MediaType:
        ids = list({item.tmdb_id for item in history if item.media_type is media and item.tmdb_id is not None})
        for row in table.by_tmdb(media, ids):
            counts.update(genre for genre in row.genres.split("\n") if genre)
    return ", ".join(f"{genre} ({n})" for genre, n in counts.most_common(_GENRES_NAMED))


def _when(watched: date, today: date) -> str:
    if watched.year <= 1970:  # Plex gave no date
        return ""
    days = (today - watched).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days <= 30:
        return f"{days} days ago"
    return f"in {watched:%B}" if days < 335 else f"in {watched:%B %Y}"


def _amount(item: WatchedItem) -> str:
    if item.is_finished:
        return "finished"
    if not item.leaf_count:
        return "started"
    return f"{item.viewed_leaf_count or item.watch_count} of {item.leaf_count} episodes"


def _line(item: WatchedItem, today: date) -> str:
    title = " ".join(item.title.split()).replace("|", "/")[:100]
    fields = [
        f"{title} ({item.year})" if item.year else title,
        "film" if item.media_type is MediaType.MOVIE else "show",
        _when(item.watched_at.astimezone().date(), today),
        _amount(item),
        # A show's count is its episodes, which `_amount` already says.
        f"watched {item.watch_count} times" if item.media_type is MediaType.MOVIE and item.watch_count > 1 else "",
        f"rated {item.user_rating:g}/10" if item.is_human_rating else "",
    ]
    return "- " + " | ".join(field for field in fields if field)


def _taste(newest: Sequence[WatchedItem], genres: str, today: date) -> tuple[str, int]:
    if not newest:
        return NOTHING_WATCHED, 0
    head = [f"Most watched genres: {genres}"] if genres else []
    head.append("Watched, newest first (title (year) | kind | when | how much | times | their rating):")
    lines: list[str] = []
    length = sum(len(line) + 1 for line in head)
    for item in newest:
        line = _line(item, today)
        length += len(line) + 1
        if length > HISTORY_TEXT_MAX:
            logger.info("agent: left {} older watched title(s) out of person_taste", len(newest) - len(lines))
            break
        lines.append(line)
    return "\n".join([*head, *lines]), len(lines)
