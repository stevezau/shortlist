"""The two emails about a title someone added to their Watchlist: what they say and look like.

"asked" says their request came in, and "arrived" that it is ready to watch. Each has the owner's words and template
of its own (`sender.RequestEmail`), and the picks email's colours, image and scores. `news` sends them. Here they are
written, shown on the settings page and sent to the owner as a test.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from loguru import logger
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.models import MediaType
from shortlist.server.db.models import RequestCandidate, User, WatchlistTitle
from shortlist.server.services.email.message import (
    MailTitle,
    Scores,
    Words,
    arrived_words,
    asked_words,
    in_their_words,
)
from shortlist.server.services.email.ready import ReadyTitle
from shortlist.server.services.email.recipients import Person, person_of
from shortlist.server.services.email.scores import ListedScores
from shortlist.server.services.email.sender import (
    EmailConfig,
    Letter,
    Page,
    RequestEmail,
    TmdbFacts,
    linked_machine_id,
    listed_scores,
    page_for,
    ready_mail_title,
    saved_config,
    send_to_owner,
    server_name,
)
from shortlist.server.services.requests import arrivals
from shortlist.server.services.requests.title_state import Key, handled_titles
from shortlist.server.services.requests.watchlists import titles_apps_have
from shortlist.server.services.runs.context_builder import local_now
from shortlist.server.settings_store import SettingsStore

ASKED, ARRIVED = "asked", "arrived"
#: What each title of the "asked" email says: its request went to the apps, or waits for the owner.
_SENT, _WAITING = "We're looking for it now.", "It may need approval first."

#: Shown while there is no title of the person's own to show.
_SAMPLES = {
    ASKED: MailTitle("A sample film", 2024, "movie", _SENT, scores=Scores(7.4, 8.4)),
    ARRIVED: MailTitle(
        "A sample film",
        2024,
        "movie",
        "",
        url="https://watch.plex.tv",
        genres=("Adventure", "Comedy"),
        scores=Scores(7.4, 8.4),
    ),
}


@dataclass(frozen=True)
class RequestsTold:
    """The titles an "asked" email can be about: those sent to the apps, and those waiting for the owner."""

    sent: set[Key]
    waiting: set[Key]
    #: The poster path and IMDb id the Requests page holds, for a title TMDB gives none for.
    found: dict[Key, tuple[str, str]]

    def __contains__(self, key: object) -> bool:
        return key in self.sent or key in self.waiting

    def mail_title(self, key: Key, title: str, year: int | None, facts: TmdbFacts, scores: ListedScores) -> MailTitle:
        media, tmdb_id = MediaType(key[0]), key[1]
        poster_path, imdb_id = self.found.get(key, ("", ""))
        return MailTitle(
            title,
            year,
            key[0],
            _WAITING if key in self.waiting else _SENT,
            facts.poster_path(tmdb_id, media) or poster_path,
            imdb_id=facts.imdb_id(tmdb_id, media) or imdb_id,
            scores=scores.of(tmdb_id, media),
        )


def requests_told(session: Session) -> RequestsTold:
    status: dict[str, set[Key]] = {}
    found: dict[Key, tuple[str, str]] = {}
    for row in session.query(RequestCandidate).filter_by(excluded=False):
        key = (row.media_type, row.tmdb_id)
        status.setdefault(row.status, set()).add(key)
        found[key] = (row.poster_path, row.imdb_id)
    waiting = status.get("pending", set())
    taken = handled_titles(session) | titles_apps_have(session)
    return RequestsTold(taken - waiting - status.get("rejected", set()), waiting, found)


def _own(cfg: EmailConfig, kind: str) -> RequestEmail:
    return cfg.asked if kind == ASKED else cfg.arrived


def _standard_words(
    cfg: EmailConfig, kind: str, name: str, server: str, shown: list[MailTitle], *, total: int
) -> Words:
    stop_link = bool(cfg.public_url)
    if kind == ASKED:
        words = asked_words(name, server, shown, total=total, again=cfg.on_ready, stop_link=stop_link)
    else:
        words = arrived_words(name, server, shown, total=total, stop_link=stop_link)
    return replace(words, scores=cfg.imdb_links, genres=cfg.genres, watch_button=cfg.ready_button or words.watch_button)


def letter_for(cfg: EmailConfig, kind: str, name: str, server: str, shown: list[MailTitle], *, total: int) -> Letter:
    """One person's email.

    Args:
        cfg: The email settings.
        kind: `ASKED` or `ARRIVED`.
        name: The person.
        server: The Plex server's name.
        shown: The titles it shows.
        total: How many it is about.
    """
    own = _own(cfg, kind)
    words = _standard_words(cfg, kind, name, server, shown, total=total)
    words = in_their_words(words, own, name, shown, total=total, today=local_now().date())
    asked, ready = (shown, []) if kind == ASKED else ([], shown)
    return Letter(kind, name, words, asked, ready, own.own_template)


def _their_title(state: State, user_id: int, kind: str, facts: TmdbFacts, scores: ListedScores) -> MailTitle | None:
    """The newest title of this person's that such an email is about, or None."""
    with state.sessions() as session:
        listed = session.query(WatchlistTitle).filter(WatchlistTitle.user_id == user_id, WatchlistTitle.title != "")
        if kind == ARRIVED:
            came = listed.filter(WatchlistTitle.arrived_at.is_not(None))
            rows = came.order_by(WatchlistTitle.arrived_at.desc()).limit(5).all()
            machine_id = linked_machine_id(session)
        else:
            awaited = listed.filter(WatchlistTitle.gone_at.is_(None), WatchlistTitle.arrival == arrivals.AWAITED)
            told = requests_told(session)
            newest_first = awaited.order_by(WatchlistTitle.first_seen_at.desc())
            rows = [row for row in newest_first if (row.media, row.tmdb_id) in told][:1]
    if kind == ARRIVED:
        table = state.run_service.library_table
        held = (copy for row in rows for copy in table.by_tmdb(MediaType(row.media), [row.tmdb_id]))
        copy = next(held, None)
        return ready_mail_title(ReadyTitle(copy, ""), machine_id, facts) if copy else None
    if not rows:
        return None
    row = rows[0]
    return told.mail_title((row.media, row.tmdb_id), row.title, row.year, facts, scores)


@dataclass(frozen=True, kw_only=True)
class RequestPreview(Page):
    words: Words
    #: What the boxes the owner leaves empty say.
    standard: Words


def preview(
    state: State, user_id: int, kind: str, own: Mapping[str, str], draft: Mapping[str, object]
) -> RequestPreview | None:
    """What one person would be sent, without links.

    Args:
        state: The app's state.
        user_id: The person.
        kind: `ASKED` or `ARRIVED`.
        own: That email's words and template as the page holds them, under `RequestEmail`'s field names.
        draft: The other settings the page holds, under `EmailConfig`'s.

    Returns:
        None when the person is unknown.
    """
    with state.sessions() as session:
        cfg = _with_draft(saved_config(SettingsStore(session, state.secrets)), kind, own, draft)
        user = session.get(User, user_id)
        if user is None:
            return None
        name = person_of(user).called(cfg.user_name)
    # As the picks email's: a page looks nothing up.
    scores = listed_scores(state, cfg, cached_only=True)
    title = _their_title(state, user_id, kind, TmdbFacts(None), scores) or _SAMPLES[kind]
    server = server_name(state, for_page=True)
    letter = letter_for(cfg, kind, name, server, [title], total=1)
    return RequestPreview(
        words=letter.words,
        standard=_standard_words(cfg, kind, name, server, [title], total=1),
        **vars(page_for(state, cfg, server, letter)),
    )


def _with_draft(cfg: EmailConfig, kind: str, own: Mapping[str, str], draft: Mapping[str, object]) -> EmailConfig:
    return replace(cfg, **{**draft, kind: replace(_own(cfg, kind), **own)})


def send_test(
    state: State, user_id: int, kind: str, own: Mapping[str, str], draft: Mapping[str, object]
) -> tuple[bool, str] | None:
    """Send the owner one of these emails, as this person would get it (`sender.send_to_owner`). The arguments are
    those of `preview`."""

    def letter(cfg: EmailConfig, token: str, server: str, person: Person, whose_own: bool) -> tuple[Letter, str]:
        title, note = None, ""
        try:
            facts = TmdbFacts(state.run_service.build_tmdb_only())
            title = _their_title(state, person.id, kind, facts, listed_scores(state, cfg))
            facts.warn_failures()
        except Exception as e:
            logger.warning("email: the test used a sample title ({})", describe_error(e))
            note = " It shows a sample title, because the real one couldn't be read. Try again."
        if title is None and not note:
            who, has = ("you", "have") if whose_own else (person.name, "has")
            why = f"{who} {has} no request waiting" if kind == ASKED else f"nothing {who} asked for has arrived yet"
            note = f" It shows a sample title, because {why}."
        return letter_for(cfg, kind, person.called(cfg.user_name), server, [title or _SAMPLES[kind]], total=1), note

    return send_to_owner(state, user_id, lambda saved: _with_draft(saved, kind, own, draft), letter)
