"""Who gets the picks email, when, and the record that stops it going twice.

An address is read from plex.tv when a message is about to go and is never stored, logged, audited or
returned in full. The one the owner typed for a person (`users.email_address`) replaces it, and is never logged
or audited either. A person's offers and the send are recorded before the message is handed over, so a crash
never mails anyone twice. Nothing here writes to Plex or plex.tv.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from email.message import EmailMessage
from typing import Any

from loguru import logger
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plextv import MailContact, PlexTvClient
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.models import MediaType, UserType
from shortlist.engine.picking.limits import LookupGuard
from shortlist.engine.requests.offers import Offer
from shortlist.server.db.models import MissingPick, PickOffer, User
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services.audit import add_audit
from shortlist.server.services.email import account, microsoft, providers, transport
from shortlist.server.services.email.message import (
    MailTitle,
    Words,
    build_message,
    play_url,
    request_url,
    standard_intro,
    watch_url,
    words_for,
)
from shortlist.server.services.email.ready import ReadyTitle, ready_for, still_recent
from shortlist.server.services.email.stop import stop_url
from shortlist.server.services.requests.offering import offers_for
from shortlist.server.services.requests.title_state import owned_titles
from shortlist.server.services.requests.watchlists import effective_mode
from shortlist.server.services.runs.context_builder import local_now, saved_curator
from shortlist.server.services.setup.linked_server import linked_server
from shortlist.server.services.setup.probe import plextv_account
from shortlist.server.settings_store import EMAIL_STATE_KEY, SettingsStore

CHANNEL = "email"
#: ``email.request_in``: where the button of a title the server lacks goes.
IN_PLEX, IN_OVERSEERR = "plex", "overseerr"
#: Extra titles asked for, so one with no watch.plex.tv page still leaves a full email.
_SPARE = 3
#: The shortest time between two emails to one person, so moving the day cannot send twice in a week.
_MIN_GAP_DAYS = 6
#: Every two weeks is every second chosen day: longer than one week, shorter than two.
_FORTNIGHT_GAP_DAYS = 13
#: How long a page waits for plex.tv, with one try.
_PAGE_TIMEOUT_S = 8.0
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_SAMPLES = (
    MailTitle(
        "A sample film",
        2024,
        "movie",
        "In a real email, this line says why they might like it.",
        url="https://watch.plex.tv",
        genres=("Adventure", "Comedy"),
    ),
    MailTitle(
        "A sample show",
        2023,
        "show",
        "In a real email, this button opens the show's own page.",
        url="https://watch.plex.tv",
        genres=("Drama", "Mystery"),
    ),
)


@dataclass(frozen=True)
class EmailConfig:
    enabled: bool
    server: transport.MailServer
    from_name: str
    from_address: str
    when: str
    day: int
    audience: str
    #: The most titles the server lacks in one email, and the most that are ready to watch. 0 leaves that part out.
    count: int
    #: ``requests.watchlist_mode``, or "off" while requests themselves are off.
    mode: str
    #: `providers.read_provider`; "" is nothing set up.
    provider: str = ""
    #: A Microsoft sign-in is saved.
    signed_in: bool = False
    #: The owner's own subject, message and way to ask; "" is none.
    subject: str = ""
    note: str = ""
    intro: str = ""
    #: Where people can open this Shortlist; "" leaves the stop link out.
    public_url: str = ""
    ready_count: int = 0
    request_in: str = IN_PLEX
    #: Where people can open Overseerr, for `IN_OVERSEERR`.
    overseerr_url: str = ""
    #: ``requests.enabled``: rows look for titles the server lacks.
    finds_missing: bool = False

    @property
    def overseerr(self) -> bool:
        return self.request_in == IN_OVERSEERR

    @property
    def ask_problem(self) -> str:
        """What stops somebody asking for a title from the email, as the owner should fix it, or ""."""
        if not self.finds_missing:
            return "Turn on Find missing titles first, under Settings, Requests."
        if self.overseerr:
            where = "Enter the web address of Overseerr first, under Settings, Requests from people."
            return "" if self.overseerr_url else where
        if self.mode == "off":
            return "First choose what happens under Watchlist requests, in Settings, Requests from people."
        return ""

    @property
    def ask_count(self) -> int:
        """The most titles to request that an email may hold now."""
        return 0 if self.ask_problem else self.count

    @property
    def min_gap_days(self) -> int:
        return _FORTNIGHT_GAP_DAYS if self.when == "fortnightly" else _MIN_GAP_DAYS

    @property
    def can_send(self) -> bool:
        """Enough is saved to try."""
        if not self.from_address:
            return False
        return self.signed_in if self.provider == providers.OUTLOOK else bool(self.server.host)

    @property
    def connected_as(self) -> str | None:
        """The sending address, once an account is set up."""
        missing_password = not self.server.password and (self.provider in providers.PRESETS or self.server.username)
        if not self.can_send or (self.provider != providers.OUTLOOK and missing_password):
            return None
        return self.from_address

    def connect(self, state: State) -> transport.Connection:
        """Raises:
        ServerUnreachable: with a sentence the owner can act on.
        """
        if self.provider == providers.OUTLOOK:
            return microsoft.connect(state)
        return transport.connect(self.server)

    def due(self, today: date) -> bool:
        return today.day == 1 if self.when == "monthly" else today.weekday() == self.day

    @property
    def not_due(self) -> str:
        day = "the first of the month" if self.when == "monthly" else f"{_DAYS[self.day]}s"
        every = ", every 2 weeks" if self.when == "fortnightly" else ""
        return f"Not due today. The email goes on {day}{every}"


@dataclass(frozen=True)
class Person:
    id: int
    account_id: int
    name: str
    owner: bool
    chosen: bool | None  # None follows `email.audience`, False is never
    restricted: bool
    #: The address the owner typed for them, "" for none. Kept out of `repr`, so it reaches no log.
    typed_address: str = field(default="", repr=False)
    stopped: bool = False  # off because they pressed the link in an email


def read_config(get: Callable[[str], Any], *, signed_in: bool) -> EmailConfig:
    """The email settings ``get`` answers. ``signed_in``: a Microsoft sign-in is saved."""
    provider = providers.read_provider(get)
    from_address = str(get("email.from_address") or "").strip()
    password = str(get("email.password") or "")
    preset = providers.PROVIDERS[provider] if provider in providers.PRESETS else None
    if preset:
        server = transport.MailServer(
            preset.host, preset.port, preset.security, from_address, password, refused=preset.refused
        )
    else:
        server = transport.MailServer(
            host=str(get("email.server") or "").strip(),
            port=int(get("email.port")),
            security=str(get("email.security")),
            username=str(get("email.username") or "") or (from_address if password else ""),
            password=password,
        )
    return EmailConfig(
        enabled=bool(get("email.enabled")),
        server=server,
        from_name=str(get("email.from_name") or ""),
        from_address=from_address,
        when=str(get("email.when")),
        day=int(get("email.day")),
        audience=str(get("email.audience")),
        count=int(get("email.count")),
        mode=effective_mode(get),
        provider=provider,
        signed_in=signed_in,
        subject=str(get("email.subject") or ""),
        note=str(get("email.note") or ""),
        intro=str(get("email.intro") or ""),
        public_url=str(get("email.public_url") or ""),
        ready_count=int(get("email.ready_count")),
        request_in=str(get("email.request_in")),
        overseerr_url=str(get("email.overseerr_url") or ""),
        finds_missing=bool(get("requests.enabled")),
    )


def saved_config(store: SettingsStore) -> EmailConfig:
    return read_config(store.get, signed_in=store.has_secret(account.MICROSOFT_KEY))


def _person(user: User) -> Person:
    return Person(
        user.id,
        user.plex_account_id,
        user.display_name,
        user.user_type == UserType.OWNER.value,
        user.email_picks,
        bool(user.restriction_profile),
        user.email_address or "",
        user.email_picks is False and user.email_stopped_at is not None,
    )


def people(session: Session) -> list[Person]:
    """Everyone enabled, on the server and not paused, whatever their email switch says."""
    users = session.query(User).filter(*BUILT_FOR)
    return [_person(u) for u in users.order_by(User.id) if not (u.prefs or {}).get("paused")]


def wants_email(audience: str, picks: bool | None) -> bool:
    """Whether "Who gets it" and the person's own switch add up to an email."""
    if picks is False or audience == "nobody":
        return False
    return audience == "everyone" or picks is True


def addresses(state: State, token: str, wanted: list[Person], *, for_page: bool = False) -> dict[int, MailContact]:
    """Each account's address by account id, from plex.tv now, "" where there is none. The owner's comes from their
    own account.

    A typed address replaces the Plex one only for an account plex.tv lists (or the owner): anyone else's age
    limit cannot be read, so they get nothing. A page asks once and gives up in seconds; a send rides out a blip.

    Raises:
        RuntimeError: plex.tv could not be read. The message holds nothing it said.
    """
    try:
        if for_page:
            found = PlexTvClient(token, "", timeout=_PAGE_TIMEOUT_S).mail_contacts(attempts=1)
        else:
            found = PlexTvClient(token, "").mail_contacts()
        for person in wanted:
            if person.owner:
                address = person.typed_address
                if not address:
                    account = plextv_account(token, state.client_id, timeout=_PAGE_TIMEOUT_S if for_page else 15)
                    address = str(account.get("email") or "").strip()
                found[person.account_id] = MailContact(address)
            elif person.typed_address and person.account_id in found:
                found[person.account_id] = replace(found[person.account_id], address=person.typed_address)
    except Exception as e:
        logger.warning("email: plex.tv could not be read for addresses ({})", type(e).__name__)
        raise RuntimeError("Couldn't read email addresses from plex.tv, so nothing was sent.") from None
    return {
        account: contact if transport.is_mail_address(contact.address) else replace(contact, address="")
        for account, contact in found.items()
    }


def mask(address: str) -> str:
    """``a***@example.com``: enough to recognise, never the address."""
    local, _, domain = address.partition("@")
    return f"{local[:1]}***@{domain}"


def server_name(state: State, *, for_page: bool = False) -> str:
    """What the Plex server calls itself, or "" when it cannot be asked. A page waits seconds for it, not a run's
    full timeout."""
    try:
        if for_page:
            plex = state.run_service.build_plex_reader()
            return str(plex.server_name) if plex else ""
        return str(state.run_service.build_context(dry_run=True, plex_only=True).plex.server_name)
    except Exception as e:
        logger.debug("email: the server name could not be read ({})", describe_error(e))
        return ""


def sender_name(from_name: str, server: str) -> str:
    """Who the email says it is from: the owner's words, else the Plex server's name."""
    return from_name.strip() or server or "Shortlist"


def _state(store: SettingsStore) -> dict:
    return dict((store.get(EMAIL_STATE_KEY) or {}).get("people") or {})


def forget_person_in_session(session: Session, user_id: int) -> None:
    """Drop when a removed person was last emailed. The caller owns the transaction."""
    store = SettingsStore(session)
    sent = _state(store)
    if sent.pop(str(user_id), None) is not None:
        store.set_in_transaction(EMAIL_STATE_KEY, {"people": sent})


def _recently_sent(entry: dict | None, today: date, gap_days: int) -> bool:
    return bool(entry) and (today - date.fromisoformat(entry["on"])).days < gap_days


def _count_recent(entry: dict, counts: _Counts) -> None:
    """Count someone left out because an email to them was tried too lately."""
    if entry.get("status") == "failed":
        counts.refused_earlier += 1
    else:
        counts.already += 1


def _still_wanted(session: Session, store: SettingsStore, person: Person, contents: _Contents) -> bool:
    """Whether this person would be sent this now. A pass takes minutes, and any switch can move meanwhile."""
    cfg = saved_config(store)
    now = next((p for p in people(session) if p.id == person.id), None)
    return (
        cfg.enabled
        and bool(cfg.ask_count or not contents.asks)
        and bool(cfg.ready_count or not contents.ready)
        and not store.get("paused_all")
        and now is not None
        and not now.restricted
        and now.typed_address == person.typed_address
        and wants_email(cfg.audience, now.chosen)
    )


@dataclass(frozen=True)
class _Contents:
    """What one person's email holds."""

    asks: list[tuple[Offer, MailTitle]]
    ready: list[tuple[ReadyTitle, MailTitle]]

    @property
    def ask_titles(self) -> list[MailTitle]:
        return [title for _, title in self.asks]

    @property
    def ready_titles(self) -> list[MailTitle]:
        return [title for _, title in self.ready]

    def __bool__(self) -> bool:
        return bool(self.asks or self.ready)


@dataclass(frozen=True)
class _Claimed:
    """What a claim wrote, so that a message that never left can be undone."""

    offers: list[int]
    #: This person's record before the claim.
    before: dict | None


def _claim(state: State, person: Person, contents: _Contents, today: date, counts: _Counts) -> _Claimed | None:
    """Record the titles and the send before the message goes. None, and counted, when it must not go."""
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        store = SettingsStore(session, state.secrets)
        sent = _state(store)
        before = sent.get(str(person.id))
        if _recently_sent(before, today, saved_config(store).min_gap_days):
            _count_recent(before, counts)
            return None
        if not _still_wanted(session, store, person, contents):
            counts.switched_off += 1
            return None
        rows = [
            PickOffer(
                user_id=person.id,
                tmdb_id=offer.title.tmdb_id,
                media=offer.title.media_type.value,
                title=offer.title.title[:512],
                year=offer.title.year,
                channel=CHANNEL,
                reason=offer.reason[:512],
                offered_at=datetime.now(UTC),
            )
            for offer, _ in contents.asks
        ]
        session.add_all(rows)
        # Kept apart from the offers, which are titles the server lacks and which count as asking for them.
        ready = still_recent((before or {}).get("ready"), today)
        ready |= {title.key: today.isoformat() for title, _ in contents.ready}
        sent[str(person.id)] = {"on": today.isoformat(), "status": "sending", "ready": ready}
        store.set_in_transaction(EMAIL_STATE_KEY, {"people": sent})
        session.commit()
        return _Claimed([row.id for row in rows], before)


def _settle(state: State, person: Person, status: str | None, claimed: _Claimed) -> None:
    """Write how a send ended. ``status`` None puts the record back as it was: the message certainly never left.
    "failed" was refused, so its titles were not seen and can be sent again."""
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        store = SettingsStore(session, state.secrets)
        sent = _state(store)
        entry = sent.pop(str(person.id), {})
        if status is not None:
            unseen = {"ready": (claimed.before or {}).get("ready", {})} if status == "failed" else {}
            sent[str(person.id)] = {**entry, "status": status, **unseen}
        elif claimed.before is not None:
            sent[str(person.id)] = claimed.before
        if status in (None, "failed") and claimed.offers:
            session.query(PickOffer).filter(PickOffer.id.in_(claimed.offers)).delete(synchronize_session=False)
        store.set_in_transaction(EMAIL_STATE_KEY, {"people": sent})
        session.commit()


def _pool_keys(session: Session, user_ids: list[int]) -> set[tuple[str, int]]:
    rows = session.query(MissingPick.media, MissingPick.tmdb_id).filter(MissingPick.user_id.in_(user_ids))
    return {(media, tmdb_id) for media, tmdb_id in rows}


def _curator(state: State):
    """The AI that picks and words the reasons, or None: the email goes without it."""
    with state.sessions() as session:
        try:
            return saved_curator(state, get=SettingsStore(session, state.secrets).get)
        except Exception as e:
            logger.warning("email: the AI provider could not be set up ({})", type(e).__name__)
            return None


class _TmdbFacts(LookupGuard):
    """IMDb ids and posters from TMDB, for one pass. A title TMDB does not answer for goes without them."""

    def __init__(self, tmdb: TmdbClient | None) -> None:
        super().__init__()
        self._tmdb = tmdb

    def imdb_id(self, tmdb_id: int, media: MediaType) -> str:
        return self._ask(tmdb_id, lambda tmdb: tmdb.imdb_id(tmdb_id, media))

    def poster_path(self, tmdb_id: int, media: MediaType) -> str:
        return self._ask(tmdb_id, lambda tmdb: tmdb.poster_path(tmdb_id, media))

    def _ask(self, tmdb_id: int, lookup: Callable[[TmdbClient], str | None]) -> str:
        tmdb = self._tmdb
        if tmdb is None:
            return ""
        found = self.call(f"TMDB {tmdb_id}", lambda: lookup(tmdb))
        return (found[0] if found else None) or ""

    def warn_failures(self) -> None:
        if self.failures:
            logger.warning(
                "email: {} IMDb links or posters were left out ({})", self.failures + self.skipped, self.reason
            )


def _with_links(
    cfg: EmailConfig, plextv: PlexTvClient, offers: list[Offer], count: int, facts: _TmdbFacts
) -> list[tuple[Offer, MailTitle]]:
    """At most ``count`` of the offers, each with the page its button opens. One with no page is left out."""
    titles: list[tuple[Offer, MailTitle]] = []
    for offer in offers:
        if len(titles) >= count:
            break
        t = offer.title
        if cfg.overseerr:
            url = request_url(cfg.overseerr_url, t.media_type.value, t.tmdb_id)
        else:
            slug = plextv.discover_slug(t.tmdb_id, MediaType(t.media_type))
            if slug is None:
                logger.info("email: TMDB {} has no watch.plex.tv page, left out", t.tmdb_id)
                continue
            url = watch_url(t.media_type.value, slug)
        titles.append((offer, _mail_title(offer, url, facts.imdb_id(t.tmdb_id, t.media_type))))
    return titles


def _mail_title(offer: Offer, url: str, imdb_id: str = "") -> MailTitle:
    t = offer.title
    return MailTitle(t.title, t.year, t.media_type.value, offer.reason, t.poster_path, url, t.genres, imdb_id)


def _ready_mail_title(ready: ReadyTitle, machine_id: str, facts: _TmdbFacts) -> MailTitle:
    t = ready.title
    return MailTitle(
        t.title,
        t.year,
        t.media.value,
        ready.reason,
        facts.poster_path(t.tmdb_id, t.media),
        play_url(machine_id, t.rating_key),
        tuple(t.main_genres),
        facts.imdb_id(t.tmdb_id, t.media),
        # The app shows which of its servers have the title. Plex Web needs a sign-in in the phone's browser.
        phone_url=watch_url(t.media.value, t.slug) if t.slug else "",
        rating_key=t.rating_key,
    )


@dataclass
class _Counts:
    sent: int = 0
    refused: int = 0
    nothing: int = 0
    no_address: int = 0
    restricted: int = 0
    already: int = 0
    refused_earlier: int = 0
    switched_off: int = 0
    not_prepared: int = 0


def run_email(state: State, *, dry_run: bool = False) -> dict:
    """One pass of the ``email.send`` job.

    Raises:
        RuntimeError: plex.tv or the mail server could not be used. The message is safe to show.
    """
    dry_run = dry_run or force_dry_run()
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        cfg = saved_config(store)
        paused = bool(store.get("paused_all"))
        token = store.get("plex.token")
        sent_to = _state(store)
        everyone = people(session)
    today = local_now().date()
    for skip, why in (
        (not cfg.enabled, "The email is off"),
        (not (cfg.count or cfg.ready_count), "The email is set to hold no titles, so nothing was sent"),
        (not (cfg.ask_count or cfg.ready_count), f"Nothing was sent. {cfg.ask_problem}"),
        (cfg.audience == "nobody", "Nobody is chosen to get the email"),
        (paused, "Shortlist is paused, so nothing was sent"),
        (not token, "Skipped. Plex is not connected yet"),
        (not cfg.due(today), cfg.not_due),
    ):
        if skip:
            return {"detail": why, "quiet": True}

    counts = _Counts()
    wanted = []
    for person in everyone:
        if not wants_email(cfg.audience, person.chosen):
            continue
        if person.restricted:
            counts.restricted += 1
        elif _recently_sent(sent_to.get(str(person.id)), today, cfg.min_gap_days):
            _count_recent(sent_to[str(person.id)], counts)
        else:
            wanted.append(person)
    stopped = _send_to(state, cfg, token, wanted, today, counts, dry_run) if wanted else ""
    return _finish(state, counts, dry_run, stopped)


def _message(
    state: State,
    cfg: EmailConfig,
    server: str,
    person: Person,
    titles: list[MailTitle],
    ready: list[MailTitle],
    to: str,
) -> EmailMessage:
    link = stop_url(state, cfg.public_url, person.account_id) if cfg.public_url else ""
    words = words_for(
        person.name,
        server,
        cfg.mode,
        titles,
        ready=ready,
        overseerr=cfg.overseerr,
        subject=cfg.subject,
        note=cfg.note,
        intro=cfg.intro,
        stop_link=bool(cfg.public_url),
    )
    return build_message(
        words,
        titles,
        ready=ready,
        to=to,
        from_name=sender_name(cfg.from_name, server),
        from_address=cfg.from_address,
        stop_url=link,
    )


def _ready_next(state: State, session: Session, user: User, count: int, today: date) -> list[ReadyTitle]:
    """The titles ready to watch for this person's next email: none an email held lately."""
    entry = _state(SettingsStore(session, state.secrets)).get(str(user.id)) or {}
    sent = still_recent(entry.get("ready"), today)
    return ready_for(session, state.run_service.library_table, user, count, sent=sent)


def _machine_id(session: Session) -> str:
    server = linked_server(session)
    return server.machine_id if server else ""


def _send_to(
    state: State, cfg: EmailConfig, token: str, wanted: list[Person], today: date, counts: _Counts, dry_run: bool
) -> str:
    """Send to each person in turn. Returns why the pass stopped early, or ""."""
    address = addresses(state, token, wanted)
    with state.sessions() as session:
        keys = _pool_keys(session, [p.id for p in wanted]) if cfg.ask_count else set()
        machine_id = _machine_id(session)
    # This also brings the copy of the libraries up to date, which titles ready to watch are read from.
    owned = owned_titles(state, keys) if keys or cfg.ready_count else set()
    if owned is None:
        raise RuntimeError("The libraries could not be read, so nothing was sent.")
    requests_cfg, tmdb = (
        state.run_service.build_requests_context() if cfg.ask_count else (None, state.run_service.build_tmdb_only())
    )
    plextv = PlexTvClient(token, "")
    curator = None if dry_run or not cfg.ask_count else _curator(state)
    facts = _TmdbFacts(None if dry_run else tmdb)
    name = server_name(state)

    def contents_for(person: Person) -> _Contents:
        with state.sessions() as session:
            user = session.get(User, person.id)
            ready = _ready_next(state, session, user, cfg.ready_count, today)
            offers = (
                offers_for(
                    session,
                    user,
                    # Only a Plex page can turn out to be missing.
                    cfg.ask_count + (0 if cfg.overseerr else _SPARE),
                    owned=owned,
                    # Overseerr has its own approvals, so what Shortlist would hold can still be asked for there.
                    mode="" if cfg.overseerr else cfg.mode,
                    cfg=requests_cfg,
                    tmdb=tmdb,
                    curator=curator,
                )
                if cfg.ask_count
                else []
            )
        return _Contents(
            _with_links(cfg, plextv, offers, cfg.ask_count, facts),
            [(title, _ready_mail_title(title, machine_id, facts)) for title in ready],
        )

    mail: transport.Connection | None = None
    try:
        if not dry_run:
            mail = cfg.connect(state)
        for person in wanted:
            contact = address.get(person.account_id)
            if contact is not None and contact.rated:
                counts.restricted += 1
                continue
            if contact is None or not contact.address:
                counts.no_address += 1
                continue
            try:
                contents = contents_for(person)
                if not contents:
                    counts.nothing += 1
                    continue
                message = _message(
                    state, cfg, name, person, contents.ask_titles, contents.ready_titles, contact.address
                )
            except Exception as e:
                logger.warning("email: person {}'s titles could not be prepared ({})", person.id, describe_error(e))
                counts.not_prepared += 1
                continue
            if mail is None:
                counts.sent += 1
                continue
            if not mail.is_alive():
                mail.close()
                mail = cfg.connect(state)
            stopped = _send_one(state, mail, message, person, contents, today, counts)
            if stopped:
                return stopped
    except transport.ServerUnreachable as e:
        return str(e)
    finally:
        facts.warn_failures()
        if mail is not None:
            mail.close()
    return ""


def _send_one(
    state: State,
    mail: transport.Connection,
    message: EmailMessage,
    person: Person,
    contents: _Contents,
    today: date,
    counts: _Counts,
) -> str:
    claimed = _claim(state, person, contents, today, counts)
    if claimed is None:
        return ""
    try:
        mail.send(message)
    except transport.NotSent:
        _settle(state, person, "failed", claimed)
        counts.refused += 1
    except transport.ServerUnreachable as e:
        _settle(state, person, None, claimed)
        return str(e)
    except transport.MailError as e:
        # It may have arrived, so the claim and the titles stay: better missed than sent twice.
        _settle(state, person, "unsure", claimed)
        return str(e)
    else:
        _settle(state, person, "sent", claimed)
        counts.sent += 1
    return ""


def _finish(state: State, counts: _Counts, dry_run: bool, stopped: str) -> dict:
    parts = [f"{'Would have sent' if dry_run else 'Sent'} {counts.sent} {'email' if counts.sent == 1 else 'emails'}"]
    for count, words in (
        (counts.refused, "refused by the mail server"),
        (counts.no_address, "with no email address"),
        (counts.nothing, "with nothing to offer"),
        (counts.restricted, "limited by age rating on Plex, who get nothing"),
        (counts.already, "already emailed lately"),
        (counts.refused_earlier, "refused earlier, to be tried again later"),
        (counts.switched_off, "switched off while it was sending"),
        (counts.not_prepared, "whose titles could not be checked"),
    ):
        if count:
            parts.append(f"{count} {words}")
    detail = ", ".join(parts)
    if dry_run:
        detail += ". Safe mode or a preview, so nothing was sent" if counts.sent else ""
    quiet = not (counts.sent or counts.refused or stopped)
    if not quiet:
        with state.sessions() as session:
            add_audit(
                session,
                "email.send",
                "warning" if stopped or counts.refused else "info",
                dry_run=dry_run,
                **vars(counts),
                stopped=stopped,
            )
            session.commit()
    if stopped:
        raise RuntimeError(f"{stopped} {detail}.")
    return {"detail": detail, "quiet": quiet}


def send_test(state: State) -> tuple[bool, str]:
    """Send the owner one email at their own Plex address, from the saved settings. Records no offer."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        cfg = saved_config(store)
        token = store.get("plex.token")
    if not cfg.can_send:
        return False, "Connect your email account first, under Settings, Requests from people."
    if not token:
        return False, "Plex is not connected yet."
    if not (cfg.count or cfg.ready_count):
        return False, "Choose at least one title for the email first."
    if cfg.count and cfg.overseerr and not cfg.overseerr_url:
        return False, "Enter the web address of Overseerr first."
    # As a real send leaves titles to request out. On their own they are shown, so an owner sees them before
    # switching requests on.
    asks = cfg.ask_count if cfg.ready_count else cfg.count
    owner = _owner(state)
    try:
        contact = addresses(state, token, [owner]).get(owner.account_id) if owner else None
    except RuntimeError as e:
        return False, str(e)
    if owner is None or contact is None or not contact.address:
        return False, "Your Plex account has no email address. Type one in Email address on your page under Users."
    titles, ready, note = _test_titles(state, token, cfg, owner, asks)
    held = len(titles) + len(ready)
    if force_dry_run():
        would = f"{held} {'title' if held == 1 else 'titles'}"
        return False, f"Safe mode is on, so nothing was sent. It would have sent {would} to you."
    message = _message(state, cfg, server_name(state), owner, titles, ready, contact.address)
    try:
        mail = cfg.connect(state)
        try:
            mail.send(message)
        finally:
            mail.close()
    except transport.MailError as e:
        return False, str(e)
    with state.sessions() as session:
        add_audit(session, "email.test", "info", titles=held)
        session.commit()
    if cfg.count and not asks:
        note += f" It leaves out titles to request. {cfg.ask_problem}"
    where = "" if owner.typed_address else ", your Plex address. To use another, type it on your page under Users"
    return True, f"Sent to {mask(contact.address)}{where}.{note}"


def _owner(state: State) -> Person | None:
    with state.sessions() as session:
        owner = session.query(User).filter_by(user_type=UserType.OWNER.value).first()
        if owner is None:
            return None
        return _person(owner)


def _local_offers(state: State, user_id: int, count: int) -> list[Offer]:
    """A person's offers from what is on file: no AI, no apps or holds, and the library table as it stands."""
    if not count:
        return []
    with state.sessions() as session:
        keys = _pool_keys(session, [user_id])
        table = state.run_service.library_table
        owned = {
            (media.value, row.tmdb_id)
            for media in MediaType
            for row in table.by_tmdb(media, [tmdb_id for kind, tmdb_id in keys if kind == media.value])
        }
        user = session.get(User, user_id)
        return offers_for(session, user, count, owned=owned) if user else []


def _samples(asks: int, ready_count: int) -> tuple[list[MailTitle], list[MailTitle]]:
    """Made-up titles to request and ready to watch, for the parts the email has."""
    film, show = _SAMPLES
    if asks and ready_count:
        return [show], [film]
    return ([], [film, show]) if ready_count else ([film, show], [])


def _test_titles(
    state: State, token: str, cfg: EmailConfig, owner: Person, asks: int
) -> tuple[list[MailTitle], list[MailTitle], str]:
    """Up to ``asks`` titles to request and the ones ready to watch for a test, and a note on any samples.

    A real email leaves out a part with nothing in it. A test shows a sample there, so an owner whose own account
    has no rows still sees every part they chose.
    """
    titles: list[MailTitle] = []
    ready: list[MailTitle] = []
    try:
        facts = _TmdbFacts(state.run_service.build_tmdb_only())
        offers = _local_offers(state, owner.id, asks)
        with state.sessions() as session:
            machine_id = _machine_id(session)
            user = session.get(User, owner.id)
            found = ready_for(session, state.run_service.library_table, user, cfg.ready_count) if user else []
        titles = [title for _, title in _with_links(cfg, PlexTvClient(token, ""), offers, asks, facts)]
        ready = [_ready_mail_title(title, machine_id, facts) for title in found]
        facts.warn_failures()
    except Exception as e:
        logger.warning("email: the test used sample titles ({})", describe_error(e))
    sample_titles, sample_ready = _samples(asks, cfg.ready_count)
    if not titles and not ready:
        return sample_titles, sample_ready, " It shows sample titles, because there is nothing to offer you yet."
    if not titles and sample_titles:
        return sample_titles, ready, " The title to request is a sample, because there is none to offer you yet."
    if not ready and sample_ready:
        note = " The title ready to watch is a sample, because your own rows have nothing to show yet."
        return titles, sample_ready, note
    return titles, ready, ""


@dataclass(frozen=True)
class Preview:
    words: Words
    #: The titles to request, and the ones ready to watch.
    titles: list[MailTitle]
    ready: list[MailTitle]
    #: What an owner starts from when they change how to ask.
    standard_intro: str


def preview(
    state: State,
    user_id: int,
    count: int | None = None,
    subject: str | None = None,
    note: str | None = None,
    intro: str | None = None,
    ready_count: int | None = None,
    request_in: str | None = None,
) -> Preview | None:
    """What one person would be sent, without the AI's wording and without links.

    Args:
        state: The app's state.
        user_id: The person.
        count: Titles to request to show, instead of the saved number.
        subject: The owner's subject as typed, instead of the saved one.
        note: The owner's message as typed, instead of the saved one.
        intro: The owner's way to ask as typed, instead of the saved one.
        ready_count: Titles ready to watch to show, instead of the saved number.
        request_in: ``email.request_in`` as chosen, instead of the saved one.

    Returns:
        None when the person is unknown.
    """
    with state.sessions() as session:
        cfg = saved_config(SettingsStore(session, state.secrets))
        user = session.get(User, user_id)
        if user is None:
            return None
        name = user.display_name
        ready_count = cfg.ready_count if ready_count is None else ready_count
        found = _ready_next(state, session, user, ready_count, local_now().date())
    count = cfg.count if count is None else count
    titles = [_mail_title(offer, "") for offer in _local_offers(state, user_id, count)]
    ready = [_ready_mail_title(title, "", _TmdbFacts(None)) for title in found]
    shown = (titles, ready) if titles or ready else _samples(count, ready_count)
    overseerr = (cfg.request_in if request_in is None else request_in) == IN_OVERSEERR
    server = server_name(state, for_page=True)
    words = words_for(
        name,
        server,
        cfg.mode,
        shown[0],
        ready=shown[1],
        overseerr=overseerr,
        subject=cfg.subject if subject is None else subject,
        note=cfg.note if note is None else note,
        intro=cfg.intro if intro is None else intro,
        stop_link=bool(cfg.public_url),
    )
    standard = standard_intro(server, cfg.mode, overseerr=overseerr, with_ready=bool(ready_count))
    return Preview(words, titles, ready, standard)
