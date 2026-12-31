"""The two emails about a title someone added to their Watchlist: their request came in, and it is ready to watch.

They answer something the person did, so they do not wait for the picks email to be on or due. They go to everyone
whose own email switch is not off, or only to the people chosen for email when the owner chose them. As in `sender`,
nobody with an age limit gets one, addresses are read when a message is about to go, and what a person was told is
recorded before the message is handed over.

They have the owner's colours, image and buttons, and never the owner's own template, which is written for picks.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage

from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.models import MediaType
from shortlist.server.db.models import RequestCandidate, User, WatchlistTitle
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.email import transport
from shortlist.server.services.email.message import MailTitle, Words, arrived_words, asked_words, build_message
from shortlist.server.services.email.ready import ReadyTitle
from shortlist.server.services.email.recipients import Person, addresses, people, wants_email
from shortlist.server.services.email.sender import (
    EmailConfig,
    TmdbFacts,
    design_of,
    linked_machine_id,
    listed_scores,
    ready_mail_title,
    saved_config,
    sender_name,
    server_name,
)
from shortlist.server.services.email.stop import stop_url
from shortlist.server.services.people.library_access import library_keys, visible_items
from shortlist.server.services.requests import arrivals
from shortlist.server.services.requests.title_state import Key, handled_titles
from shortlist.server.services.requests.watchlists import titles_apps_have
from shortlist.server.settings_store import SettingsStore
from shortlist.server.text import count_of

#: Titles added one after another share an email: a person's waits until they added none for this long.
_QUIET = timedelta(seconds=30)
#: Titles that arrive within this long of the last email about one wait for it to pass, and share the next.
_ARRIVED_GAP = timedelta(minutes=30)
#: Word that a title arrived is stale after this long, such as after a pause.
_ARRIVED_WITHIN = timedelta(days=1)
#: The most titles one email shows.
_SHOWN = 8
_SENT, _WAITING = "We're looking for it now.", "It may need approval first."


@dataclass(frozen=True)
class _Title:
    """One title one person is still to be told about."""

    row_id: int
    kind: str  # "asked" | "arrived"
    key: Key
    title: str
    year: int | None


@dataclass
class _Counts:
    asked: int = 0
    arrived: int = 0
    refused: int = 0


def gets_news(cfg: EmailConfig, person: Person) -> bool:
    """Whether this person is told about their own requests."""
    # "Nobody yet" is about the picks email, so it holds nobody back here.
    audience = "everyone" if cfg.audience == "nobody" else cfg.audience
    return not person.restricted and wants_email(audience, person.chosen)


def run_news(state: State) -> dict:
    """One pass of the ``email.requests`` job. The queue never runs two at once (`jobs._ONE_AT_A_TIME`).

    Raises:
        JobPostponed: Somebody is still adding titles, or was emailed about another arrival moments ago. Everyone
            else has been told by then.
        RuntimeError: plex.tv or the mail server could not be used. The message is safe to show.
    """
    with state.sessions() as session:
        # `_owed` writes to rows other jobs write too, and a deferred transaction that has read cannot wait for them.
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        store = SettingsStore(session, state.secrets)
        cfg = saved_config(store)
        token = store.get("plex.token")
        paused = bool(store.get("paused_all"))
        roster = {person.id: person for person in people(session) if gets_news(cfg, person)}
        owed, later = _owed(session, cfg, roster)
        # Who added a title moments ago, without the titles `_owed` just settled.
        quiet_since = datetime.now(UTC) - _QUIET
        adding = {row.user_id for row in arrivals.newly_asked(session) if row.first_seen_at > quiet_since}
        session.commit()
    if force_dry_run():
        return {"detail": "Safe mode is on, so nothing was sent", "quiet": True}
    if paused or not token:
        return {"detail": "Shortlist is paused or not connected to Plex, so nothing was sent", "quiet": True}
    owed = {user_id: titles for user_id, titles in owed.items() if user_id not in adding}
    result = _tell(state, cfg, token, roster, owed) if owed else {"detail": "Nobody to tell", "quiet": True}
    if adding:
        raise jobs.JobPostponed("someone is still adding titles")
    if later:
        raise jobs.JobPostponed("someone was emailed about another arrival moments ago")
    return result


def _tell(state: State, cfg: EmailConfig, token: str, roster: dict[int, Person], owed: dict[int, list[_Title]]) -> dict:
    contacts = addresses(state, token, [roster[user_id] for user_id in owed])
    reachable: list[tuple[Person, list[_Title], str]] = []
    for user_id, titles in owed.items():
        contact = contacts.get(roster[user_id].account_id)
        if contact is None or contact.rated or not contact.address:
            _record(state, titles, sent=False)
        else:
            reachable.append((roster[user_id], titles, contact.address))
    counts = _Counts()
    stopped = _send_to(state, cfg, reachable, counts) if reachable else ""
    return _finish(state, counts, stopped)


def _owed(session: Session, cfg: EmailConfig, roster: dict[int, Person]) -> tuple[dict[int, list[_Title]], bool]:
    """What each person is to be told now, and whether some of it waits because they were told of an arrival moments
    ago. What nobody is to be told is settled here, so that switching an email on later does not send what came
    before. The caller commits."""
    connected = cfg.connected_as is not None
    owed: dict[int, list[_Title]] = {}
    for row in arrivals.newly_asked(session):
        wanted = connected and cfg.on_request and cfg.mode != "off" and row.user_id in roster
        if not wanted or row.arrival in (arrivals.ARRIVED, arrivals.DONE):  # the last two: it is there already
            row.asked_told_at = datetime.now(UTC)
        elif row.arrival == arrivals.AWAITED:
            owed.setdefault(row.user_id, []).append(_title(row, "asked"))
    now, later = datetime.now(UTC), False
    lately = session.query(WatchlistTitle.user_id).filter(WatchlistTitle.arrived_told_at > now - _ARRIVED_GAP)
    just_told = {user_id for (user_id,) in lately}
    for row in arrivals.newly_arrived(session):
        fresh = row.arrived_at is not None and now - row.arrived_at < _ARRIVED_WITHIN
        if not (fresh and connected and cfg.on_ready and row.user_id in roster):
            row.arrival = arrivals.DONE
        elif row.user_id in just_told:
            later = True
        else:
            owed.setdefault(row.user_id, []).append(_title(row, "arrived"))
    return owed, later


def _title(row: WatchlistTitle, kind: str) -> _Title:
    return _Title(row.id, kind, (row.media, row.tmdb_id), row.title, row.year)


def _record(state: State, titles: list[_Title], *, sent: bool = True, undo: bool = False) -> None:
    """Record that these were dealt with, ``sent`` or not. ``undo``: the message certainly never left."""
    if not titles:
        return  # without waiting for the database
    now = None if undo else datetime.now(UTC)
    with state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        for title in titles:
            row = session.get(WatchlistTitle, title.row_id)
            if row is None:
                continue
            if title.kind == "asked":
                row.asked_told_at = now
            else:
                row.arrival = arrivals.ARRIVED if undo else arrivals.DONE
                row.arrived_told_at = now if sent else None
        session.commit()


def _still_wanted(state: State, person: Person, kind: str) -> bool:
    """Whether they would be told this now. A pass takes a while, and any switch can move meanwhile."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        cfg = saved_config(store)
        now = next((p for p in people(session) if p.id == person.id), None)
        return (
            (cfg.on_request if kind == "asked" else cfg.on_ready)
            and not store.get("paused_all")
            and now is not None
            and gets_news(cfg, now)
            and now.typed_address == person.typed_address
        )


def _send_to(state: State, cfg: EmailConfig, reachable: list[tuple[Person, list[_Title], str]], counts: _Counts) -> str:
    """Send to each person in turn. Returns why the pass stopped early, or ""."""
    post = _Post(state, cfg)
    try:
        for person, titles, address in reachable:
            try:
                letters = [(letter, post.write(person, letter, address)) for letter in post.letters(person, titles)]
            except Exception as e:
                logger.warning("email: person {}'s news could not be prepared ({})", person.id, describe_error(e))
                continue
            for letter, message in letters:
                if not _still_wanted(state, person, letter.kind):
                    continue
                mail = post.connected()
                _record(state, letter.titles)
                try:
                    mail.send(message)
                except transport.NotSent:
                    counts.refused += 1
                except transport.ServerUnreachable:
                    _record(state, letter.titles, undo=True)
                    raise
                else:
                    setattr(counts, letter.kind, getattr(counts, letter.kind) + 1)
    except transport.MailError as e:
        # One that may have arrived stays recorded: better missed than sent twice.
        return str(e)
    finally:
        post.close()
    return ""


@dataclass(frozen=True)
class _Letter:
    kind: str
    titles: list[_Title]
    words: Words
    shown: list[MailTitle]


class _Post:
    """Writes and sends the messages of one pass."""

    def __init__(self, state: State, cfg: EmailConfig) -> None:
        self._state = state
        self._cfg = cfg
        self._ctx = state.run_service.build_context(dry_run=True, plex_only=True)
        self._server = server_name(state)
        self._design = design_of(state, cfg)
        self._facts = TmdbFacts(state.run_service.build_tmdb_only())
        self._scores = listed_scores(state, cfg)
        self._mail: transport.Connection | None = None
        with state.sessions() as session:
            self._machine_id = linked_machine_id(session)
            status: dict[str, set[Key]] = {}
            for row in session.query(RequestCandidate).filter_by(excluded=False):
                status.setdefault(row.status, set()).add((row.media_type, row.tmdb_id))
            self._waiting = status.get("pending", set())
            taken = handled_titles(session) | titles_apps_have(session)
            self._sent = taken - self._waiting - status.get("rejected", set())

    def letters(self, person: Person, titles: list[_Title]) -> list[_Letter]:
        """What to send this person. A title nothing is known about yet is left for the next pass."""
        out, stop = [], bool(self._cfg.public_url)
        asked = [t for t in titles if t.kind == "asked" and t.key in self._sent | self._waiting]
        if asked:
            shown = [self._asked(title) for title in asked[:_SHOWN]]
            words = asked_words(
                person.name, self._server, shown, total=len(asked), again=self._cfg.on_ready, stop_link=stop
            )
            out.append(_Letter("asked", asked, self._as_set(words), shown))
        arrived = [title for title in titles if title.kind == "arrived"]
        if arrived and (found := self._in_their_libraries(person, arrived)):
            shown = [ready_mail_title(ready, self._machine_id, self._facts) for _, ready in found[:_SHOWN]]
            words = arrived_words(person.name, self._server, shown, total=len(found), stop_link=stop)
            out.append(_Letter("arrived", [title for title, _ in found], self._as_set(words), shown))
        return out

    def _as_set(self, words: Words) -> Words:
        """``words`` with what the owner chose for every title in an email."""
        return replace(
            words,
            scores=self._cfg.imdb_links,
            genres=self._cfg.genres,
            watch_button=self._cfg.ready_button or words.watch_button,
        )

    def _asked(self, title: _Title) -> MailTitle:
        media, tmdb_id = title.key
        return MailTitle(
            title.title,
            title.year,
            media,
            _SENT if title.key in self._sent else _WAITING,
            self._facts.poster_path(tmdb_id, MediaType(media)),
            imdb_id=self._facts.imdb_id(tmdb_id, MediaType(media)),
            scores=self._scores.of(tmdb_id, MediaType(media)),
        )

    def _in_their_libraries(self, person: Person, titles: list[_Title]) -> list[tuple[_Title, ReadyTitle]]:
        """Those of ``titles`` this person can open, as their library has them. They are never told of the others."""
        with self._state.sessions() as session:
            user = session.get(User, person.id)
        keys = library_keys(self._ctx, user) if user is not None else set()
        if keys is None:
            return []  # Plex could not say: the next pass asks again
        listed = arrivals.copies(self._state.run_service.library_table, [title.key for title in titles], keys)
        rows = arrivals.really_there(self._ctx.plex, listed)
        seen = visible_items(self._ctx, user, [row.rating_key for row in rows]) if user is not None else set()
        if seen is None:
            return []
        held = {(row.media.value, row.tmdb_id): row for row in rows if row.rating_key in seen}
        # One whose item is not there now was just swapped or deleted. It waits: `_owed` drops it after a day.
        unsure = {(row.media.value, row.tmdb_id) for row in listed} - {(row.media.value, row.tmdb_id) for row in rows}
        _record(self._state, [title for title in titles if title.key not in held.keys() | unsure], sent=False)
        return [(title, ReadyTitle(held[title.key], "")) for title in titles if title.key in held]

    def connected(self) -> transport.Connection:
        """A signed-in session that still answers.

        Raises:
            MailError: The mail server could not be used.
        """
        if self._mail is not None and not self._mail.is_alive():
            self._mail.close()
            self._mail = None
        if self._mail is None:
            self._mail = self._cfg.connect(self._state)
        return self._mail

    def write(self, person: Person, letter: _Letter, address: str) -> EmailMessage:
        ready = letter.kind == "arrived"
        link = stop_url(self._state, self._cfg.public_url, person.account_id) if self._cfg.public_url else ""
        return build_message(
            letter.words,
            [] if ready else letter.shown,
            ready=letter.shown if ready else (),
            to=", ".join(transport.split_addresses(address)),
            from_name=sender_name(self._cfg.from_name, self._server),
            from_address=self._cfg.from_address,
            stop_url=link,
            design=self._design,
        )

    def close(self) -> None:
        self._facts.warn_failures()
        if self._mail is not None:
            self._mail.close()


def _finish(state: State, counts: _Counts, stopped: str) -> dict:
    parts = []
    if counts.asked:
        parts.append(f"Told {count_of(counts.asked, 'person', 'people')} their request came in")
    if counts.arrived:
        parts.append(f"Told {count_of(counts.arrived, 'person', 'people')} a title is ready to watch")
    if counts.refused:
        parts.append(f"{count_of(counts.refused, 'email')} refused by the mail server")
    detail = ". ".join(parts) or "Nobody to tell"
    if parts or stopped:
        with state.sessions() as session:
            level = "warning" if stopped or counts.refused else "info"
            add_audit(session, "email.requests", level, **vars(counts), stopped=stopped)
            session.commit()
    if stopped:
        raise RuntimeError(stopped)
    return {"detail": detail, "quiet": not parts}
