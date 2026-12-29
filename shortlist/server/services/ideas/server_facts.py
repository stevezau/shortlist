"""What this server's owner might not know about it, counted and said in plain sentences.

An AI reads these sentences and the owner is shown the ones an idea rests on, so each must be true as it stands. No
sentence holds anybody's name, and none is about fewer than two people unless rows are built for one person only.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import cached_property

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from shortlist.engine.agent.ideas import Fact
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType, title_with_year
from shortlist.server.db.models import WatchedTitle, WatchlistTitle, WatchSession
from shortlist.server.db.scopes import people_with_rows
from shortlist.server.text import count_of

Key = tuple[MediaType, int]

#: What counts as lately, for shares and for the titles watched most.
LATELY = 120
_NEW = 60
_YEAR = 365
#: Fewer watches than this say nothing about what people here lean towards.
_WATCHES_MIN = 20
_NAMED = 8
#: Shortlist reads nobody else's history, so it can't say "by anyone".
_NEVER = "never been watched by anyone who gets rows"
_WORDS = {MediaType.MOVIE: ("film", "films"), MediaType.SHOW: ("show", "shows")}
#: Age ratings of titles made for children or for the whole family.
_FAMILY_RATINGS = {"G", "PG", "TV-Y", "TV-Y7", "TV-G", "TV-PG", "au/G", "au/PG", "ca/G", "ca/PG", "gb/U", "gb/PG"}


@dataclass(frozen=True)
class Watch:
    at: datetime
    plays: int
    #: A show's episodes watched and held; None for a film.
    watched: int | None = None
    episodes: int | None = None


@dataclass(frozen=True)
class Sitting:
    """One time somebody sat down to a film."""

    person: int
    #: In the server's own time.
    at: datetime
    minutes: float
    share: float


@dataclass(frozen=True)
class Server:
    """What is known about the libraries and the people rows are built for."""

    now: datetime
    titles: dict[Key, TitleRow]
    people: frozenset[int]
    #: Person -> what they have watched that the libraries hold.
    watched: dict[int, dict[Key, Watch]]
    sittings: tuple[Sitting, ...] = ()
    #: Person -> titles on their Watchlist that are here and that they have not watched.
    saved: dict[int, set[Key]] = field(default_factory=dict)

    @property
    def fewest(self) -> int:
        """The fewest people a sentence may be about."""
        return 2 if len(self.people) > 1 else 1

    @cached_property
    def by_media(self) -> dict[MediaType, list[Key]]:
        return {media: [key for key in self.titles if key[0] is media] for media in _WORDS}

    def since(self, days: int) -> datetime:
        return self.now - timedelta(days=days)

    def lately(self, media: MediaType) -> list[tuple[int, Key]]:
        """(person, title) for each title of one kind each person watched lately."""
        since = self.since(LATELY)
        return [
            (p, key) for p, seen in self.watched.items() for key, w in seen.items() if key[0] is media and w.at >= since
        ]

    @cached_property
    def opened(self) -> frozenset[Key]:
        """What anybody who gets rows has watched. Empty means nothing is known yet, not that nobody watched."""
        return frozenset(key for seen in self.watched.values() for key in seen)


def read_server(session: Session, table: LibraryTable, now: datetime | None = None) -> Server:
    """Read what the facts are counted from. Touches no network."""
    now = now or datetime.now(UTC)
    titles = {(row.media, row.tmdb_id): row for row in table.titles()}
    accounts = {user.plex_account_id: user.id for user in people_with_rows(session)}
    people = frozenset(accounts.values())
    watched: dict[int, dict[Key, Watch]] = defaultdict(dict)
    seen = select(
        WatchedTitle.user_id,
        WatchedTitle.media_type,
        WatchedTitle.tmdb_id,
        func.coalesce(WatchedTitle.source_viewed_at, WatchedTitle.viewed_at, type_=WatchedTitle.viewed_at.type),
        WatchedTitle.watch_count,
        WatchedTitle.viewed_leaf_count,
        WatchedTitle.leaf_count,
    ).where(WatchedTitle.user_id.in_(people), WatchedTitle.tmdb_id.is_not(None))
    for person, media, tmdb_id, at, plays, done, episodes in session.execute(seen):
        key = (MediaType(media), tmdb_id)
        if key not in titles:
            continue
        before = watched[person].get(key)
        # A title in two libraries has a row for each.
        if before is None or at > before.at:
            watched[person][key] = Watch(at, plays or 1, done, episodes)
    saved: dict[int, set[Key]] = defaultdict(set)
    listed = select(WatchlistTitle.user_id, WatchlistTitle.media, WatchlistTitle.tmdb_id).where(
        WatchlistTitle.gone_at.is_(None)
    )
    for person, media, tmdb_id in session.execute(listed):
        key = (MediaType(media), tmdb_id)
        if person in people and key in titles and key not in watched.get(person, {}):
            saved[person].add(key)
    return Server(now, titles, people, dict(watched), _sittings(session, accounts, now), dict(saved))


def _sittings(session: Session, accounts: dict[int, int], now: datetime) -> tuple[Sitting, ...]:
    films = select(
        WatchSession.plex_account_id, WatchSession.started_at, WatchSession.max_offset_ms, WatchSession.duration_ms
    ).where(
        WatchSession.media_type == "movie",
        WatchSession.started_at >= now - timedelta(days=_YEAR // 2),
        # Under five minutes is a look, not a sitting.
        WatchSession.max_offset_ms > 5 * 60_000,
        WatchSession.duration_ms > 0,
    )
    return tuple(
        Sitting(accounts[account], at.astimezone(), length / 60_000, reached / length)
        for account, at, reached, length in session.execute(films)
        if account in accounts
    )


def count_facts(server: Server) -> list[Fact]:
    """Everything worth saying about ``server``, each with the id an AI names it by."""
    told = [sentence for part in _PARTS for sentence in part(server)]
    if not any(server.watched.values()):
        told += _library_makeup(server)
    return [Fact(f"f{n}", sentence) for n, sentence in enumerate(told, 1)]


def _titles(keys: Iterable[Key], server: Server) -> str:
    return ", ".join(title_with_year(server.titles[key].title, server.titles[key].year) for key in keys)


def _split(text: str) -> list[str]:
    return [part for part in text.split("\n") if part]


def _share(part: float) -> str:
    return f"{part:.0%}" if part >= 0.01 else "less than 1%"


def _people(number: int) -> str:
    return count_of(number, "person", "people")


def _size(server: Server) -> Iterator[str]:
    films, shows = (count_of(len(server.by_media[media]), *_WORDS[media]) for media in _WORDS)
    yield f"The libraries hold {films} and {shows}."
    everyone = _people(len(server.people))
    if not any(server.watched.values()):
        yield f"Rows are built for {everyone}. Shortlist does not know yet what they watch."
        return
    active = sum(any(w.at >= server.since(30) for w in seen.values()) for seen in server.watched.values())
    lately = f"{_people(active)} watched something" if active >= server.fewest else "Few or none watched anything"
    yield f"Rows are built for {everyone}. {lately} in the last 30 days."


def _leanings(
    server: Server, values: Callable[[TitleRow], list[str]], words: Callable[[str, str], str]
) -> Iterator[str]:
    """What is watched far more, or far less, than its share of the libraries."""
    for media, (_one, plural) in _WORDS.items():
        held, watched = server.by_media[media], server.lately(media)
        if len(watched) < _WATCHES_MIN or len({person for person, _key in watched}) < server.fewest:
            continue
        have: Counter[str] = Counter(value for key in held for value in set(values(server.titles[key])))
        got: Counter[str] = Counter()
        who: defaultdict[str, set[int]] = defaultdict(set)
        for person, key in watched:
            for value in set(values(server.titles[key])):
                got[value] += 1
                who[value].add(person)
        shares = {value: (n / len(held), got[value] / len(watched)) for value, n in have.items()}
        more = [
            value
            for value, (here, seen) in shares.items()
            if have[value] >= 15
            and got[value] >= 6
            and seen >= 0.05
            and seen >= 1.5 * here
            and len(who[value]) >= server.fewest
        ]
        for value in sorted(more, key=lambda v: shares[v][0] / shares[v][1])[:4]:
            here, seen = shares[value]
            yield (
                f"{words(value, plural)} are {_share(here)} of the {plural} here but {_share(seen)} of the {plural} "
                f"watched in the last {LATELY} days, by {_people(len(who[value]))}."
            )
        less = [value for value, (here, seen) in shares.items() if here >= 0.08 and seen < 0.6 * here]
        for value in sorted(less, key=lambda v: shares[v][1] / shares[v][0])[:2]:
            here, seen = shares[value]
            yield (
                f"{words(value, plural)} are {_share(here)} of the {plural} here but only {_share(seen)} of the "
                f"{plural} watched in the last {LATELY} days."
            )


def _genre_leanings(server: Server) -> Iterator[str]:
    yield from _leanings(server, lambda row: _split(row.genres), lambda genre, plural: f"{genre} {plural}")


def _country_leanings(server: Server) -> Iterator[str]:
    yield from _leanings(
        server, lambda row: _split(row.countries)[:1], lambda country, plural: f"{plural.capitalize()} from {country}"
    )


def _decade_leanings(server: Server) -> Iterator[str]:
    yield from _leanings(
        server,
        lambda row: [f"{row.year // 10 * 10}s"] if row.year else [],
        lambda decade, plural: f"{plural.capitalize()} from the {decade}",
    )


def _taste_groups(server: Server) -> Iterator[str]:
    """How many people one genre is a big part of."""
    if len(server.people) < 2:
        return
    since = server.since(_YEAR)
    for media, (_one, plural) in _WORDS.items():
        held = server.by_media[media]
        have = Counter(genre for key in held for genre in set(_split(server.titles[key].genres)))
        fans: Counter[str] = Counter()
        for seen in server.watched.values():
            mine = [key for key, w in seen.items() if key[0] is media and w.at >= since]
            if len(mine) < 8:
                continue
            for genre, n in Counter(g for key in mine for g in set(_split(server.titles[key].genres))).items():
                fans[genre] += n / len(mine) >= max(1 / 3, 2 * have[genre] / len(held))
        for genre, n in fans.most_common(3):
            if n >= server.fewest:
                yield (
                    f"For {_people(n)}, {genre} is a third or more of the {plural} they watched in the last year, "
                    "and over twice its share of the library."
                )


def _most_watched(server: Server) -> Iterator[str]:
    for media, (_one, plural) in _WORDS.items():
        watched = server.lately(media)
        if len(server.people) == 1:
            last = sorted(watched, key=lambda pair: server.watched[pair[0]][pair[1]].at, reverse=True)
            if last:
                yield f"The last {plural} watched: {_titles([key for _person, key in last[:_NAMED]], server)}."
            continue
        top = [(key, n) for key, n in Counter(key for _person, key in watched).most_common(_NAMED) if n >= 2]
        if top:
            named = ", ".join(f"{_titles([key], server)} by {_people(n)}" for key, n in top)
            yield f"Most watched {plural} in the last {LATELY} days: {named}."


def _makers(server: Server) -> Iterator[str]:
    """Directors and actors people here keep coming back to."""
    parts: tuple[tuple[Callable[[TitleRow], str], str], ...] = (
        (lambda row: row.directors, "directed by"),
        (lambda row: row.cast, "with"),
    )
    for names, words in parts:
        held: defaultdict[tuple[MediaType, str], set[Key]] = defaultdict(set)
        for key, row in server.titles.items():
            for name in _split(names(row)):
                held[(key[0], name)].add(key)
        fans: Counter[tuple[MediaType, str]] = Counter()
        for seen in server.watched.values():
            theirs = Counter((key[0], name) for key in seen for name in _split(names(server.titles[key])))
            fans.update(maker for maker, n in theirs.items() if n >= 3)
        found = [
            (n, len(held[maker] - server.opened), maker)
            for maker, n in fans.items()
            if n >= server.fewest and len(held[maker]) >= 6
        ]
        for n, unseen, (media, name) in sorted(found, key=lambda f: (-f[0], -f[1], f[2][1]))[:5]:
            each = "1 person has" if n == 1 else f"{n} people have each"
            left = f", and {_unseen(unseen)}" if unseen else ""
            yield (
                f"{each} watched 3 or more {_WORDS[media][1]} {words} {name}. "
                f"{len(held[(media, name)])} are here{left}."
            )


def _unseen(number: int) -> str:
    return f"{number:,} of them {'has' if number == 1 else 'have'} {_NEVER}"


def _praise(row: TitleRow) -> float:
    """How well a title is liked. A score nobody else backs up counts for less: few people voted on it."""
    scores = [score for score in (row.imdb, row.tmdb_rating, row.rt_audience) if score]
    return (sum(scores) + 6 * (3 - len(scores))) / 3


def _unwatched(server: Server) -> Iterator[str]:
    for media, (one, plural) in _WORDS.items():
        held = server.by_media[media]
        good = [key for key in held if key not in server.opened and (server.titles[key].imdb or 0) >= 8]
        if len(good) >= 6:
            best = sorted(good, key=lambda key: -_praise(server.titles[key]))[:_NAMED]
            what = f"{count_of(len(good), one, plural)} rated 8 or more on IMDb"
            said = f"{what} have {_NEVER}" if server.opened else f"The libraries hold {what}"
            yield f"{said}, such as {_titles(best, server)}."
        since = server.since(_NEW).timestamp()
        new = [key for key in held if (server.titles[key].added_at or 0) >= since]
        # On a new server everything was added lately, which says nothing.
        if 10 <= len(new) <= len(held) / 2:
            left = [key for key in new if key not in server.opened]
            best = sorted(left, key=lambda key: -_praise(server.titles[key]))[:_NAMED]
            said = f"{count_of(len(new), one, plural)} were added in the last {_NEW} days"
            seen_by = {person for person, seen in server.watched.items() if not seen.keys().isdisjoint(new)}
            # What one person among several has got through is not told, not even as what is left.
            if server.opened and (not seen_by or len(seen_by) >= server.fewest):
                said += f", and {_unseen(len(left)) if left else 'all of them have been watched'}"
            yield f"{said}{f', such as {_titles(best, server)}' if best else ''}."


def _finished_and_left(server: Server) -> Iterator[str]:
    """Shows seen to the end, and shows started and left."""
    done: Counter[Key] = Counter()
    left: Counter[Key] = Counter()
    leavers = 0
    for seen in server.watched.values():
        gone = [
            key
            for key, w in seen.items()
            if w.episodes
            and w.watched
            and 2 <= w.watched < 0.8 * w.episodes
            and server.since(_YEAR) <= w.at < server.since(60)
        ]
        left.update(gone)
        leavers += bool(gone)
        done.update(key for key, w in seen.items() if w.episodes and w.watched and w.watched >= w.episodes)

    def named(counts: Counter[Key]) -> str:
        return ", ".join(
            f"{_titles([key], server)} by {_people(n)}" for key, n in counts.most_common(_NAMED) if n >= server.fewest
        )

    if len(server.people) > 1 and (most := named(done)):
        yield f"The shows finished by the most people: {most}."
    if leavers >= server.fewest:
        most = f" Most often {named(left)}." if named(left) else ""
        yield (
            f"In the last year {_people(leavers)} watched two or more episodes of a show and stopped, with no return "
            f"for 60 days.{most}"
        )


def _again(server: Server) -> Iterator[str]:
    repeats = [
        [key for key, w in seen.items() if key[0] is MediaType.MOVIE and w.plays >= 2]
        for seen in server.watched.values()
    ]
    people = sum(bool(films) for films in repeats)
    if people < server.fewest:
        return
    films = Counter(key for each in repeats for key in each).most_common(_NAMED)
    named = ", ".join(f"{_titles([key], server)} by {_people(n)}" for key, n in films if n >= server.fewest)
    has = "has" if people == 1 else "have"
    yield f"{_people(people)} {has} watched a film more than once.{f' Most often {named}.' if named else ''}"


def _when(server: Server) -> Iterator[str]:
    """Which days films are watched, and whether long ones are finished."""
    sittings = server.sittings

    def too_few(some: Sequence[Sitting], least: int) -> bool:
        return len(some) < least or len({s.person for s in some}) < server.fewest

    if too_few(sittings, 50):
        return
    weekend = sum(s.at.weekday() >= 4 for s in sittings) / len(sittings)
    late = sum(s.at.hour >= 21 or s.at.hour < 4 for s in sittings) / len(sittings)
    yield f"{_share(weekend)} of films are started from Friday to Sunday, and {_share(late)} after 9 pm."
    long, short = ([s for s in sittings if low <= s.minutes <= high] for low, high in ((130, 1000), (40, 100)))
    if too_few(long, 20) or too_few(short, 20):
        return
    stopped_long, stopped_short = (sum(s.share < 0.85 for s in each) / len(each) for each in (long, short))
    if stopped_long >= stopped_short + 0.08:
        yield (
            f"{_share(stopped_long)} of sittings with a film of 130 minutes or more end before the film does, against "
            f"{_share(stopped_short)} for films of 100 minutes or less."
        )


def _children(server: Server) -> Iterator[str]:
    since = server.since(_YEAR)
    number = 0
    for seen in server.watched.values():
        ratings = [server.titles[key].content_rating for key, w in seen.items() if w.at >= since]
        number += len(ratings) >= 8 and sum(rating in _FAMILY_RATINGS for rating in ratings) >= 0.6 * len(ratings)
    if number >= server.fewest:
        mostly = "watches" if number == 1 else "watch"
        yield f"{_people(number)} mostly {mostly} titles rated for children or families."


def _saved(server: Server) -> Iterator[str]:
    number = sum(len(keys) >= 5 for keys in server.saved.values())
    if number >= server.fewest:
        have = "has" if number == 1 else "have"
        yield (
            f"{_people(number)} {have} 5 or more titles on their Plex Watchlist that are already here and that they "
            "have not watched."
        )


def _library_makeup(server: Server) -> Iterator[str]:
    """What the libraries are rich in, for a server nobody has watched anything on yet."""
    for media, (_one, plural) in _WORDS.items():
        held = server.by_media[media]
        if len(held) < _WATCHES_MIN:
            continue
        rows = [server.titles[key] for key in held]
        genres = Counter(genre for row in rows for genre in set(_split(row.genres)))
        named = ", ".join(f"{genre} {_share(n / len(held))}" for genre, n in genres.most_common(6))
        if named:
            yield f"What the {plural} are: {named}."
        makers = Counter(name for row in rows for name in {*_split(row.directors), *_split(row.cast)})
        many = ", ".join(f"{name} ({n})" for name, n in makers.most_common(_NAMED) if n >= 6)
        if many:
            yield f"The people with the most {plural} here: {many}."


_PARTS: Sequence[Callable[[Server], Iterator[str]]] = (
    _size,
    _genre_leanings,
    _country_leanings,
    _decade_leanings,
    _taste_groups,
    _most_watched,
    _makers,
    _unwatched,
    _finished_and_left,
    _again,
    _when,
    _children,
    _saved,
)
