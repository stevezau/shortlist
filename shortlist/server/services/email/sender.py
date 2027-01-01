"""Who gets the picks email, when, and the record that stops it going twice.

An address is read from plex.tv when a message is about to go and is never stored, logged, audited or
returned in full. What the owner typed for a person (`users.email_address`) replaces it, and is never logged
or audited either. That may be several addresses: they get one message between them, so the person is still
emailed once. A person's offers and the send are recorded before the message is handed over, so a crash
never mails anyone twice. Nothing here writes to Plex or plex.tv.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, fields, replace
from datetime import UTC, date, datetime, time, timedelta
from email.message import EmailMessage
from typing import Any

from apscheduler.triggers.base import BaseTrigger
from loguru import logger
from sqlalchemy import func, text
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plextv import MailContact, PlexTvClient
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType, UserType
from shortlist.engine.picking.limits import LookupGuard
from shortlist.engine.requests.offers import MAX_CONSIDERED, Offer
from shortlist.server.db.models import MissingPick, PickOffer, User, UtcDateTime, WatchedTitle, WatchSyncState
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.scheduler import crontab_trigger
from shortlist.server.services.audit import add_audit
from shortlist.server.services.email import account, image, microsoft, mix, providers, template, transport
from shortlist.server.services.email.message import (
    NO_SCORES,
    STANDARD_WATCH_BUTTON,
    Design,
    MailTitle,
    OwnWords,
    Scores,
    Words,
    build_message,
    html_for,
    play_url,
    request_url,
    standard_button,
    standard_headings,
    standard_intro,
    watch_url,
    words_for,
)
from shortlist.server.services.email.ready import Found, ReadyTitle, ready_for, still_recent
from shortlist.server.services.email.recipients import Person, addresses, mask, people, person_of, wants_email
from shortlist.server.services.email.scores import ListedScores
from shortlist.server.services.email.stop import stop_url
from shortlist.server.services.requests.offering import AppCheck, offers_for
from shortlist.server.services.requests.title_state import owned_titles
from shortlist.server.services.requests.watchlists import effective_mode
from shortlist.server.services.runs.context_builder import local_now, saved_curator
from shortlist.server.services.setup.linked_server import linked_server
from shortlist.server.settings_store import EMAIL_STATE_KEY, SettingsStore

CHANNEL = "email"
#: ``email.request_in``: where the button of a title the server lacks goes.
IN_PLEX, IN_OVERSEERR = "plex", "overseerr"
#: Extra titles asked for, so one with no watch.plex.tv page still leaves a full email.
_SPARE = 3
#: Plex down mid-send must not cost everyone left a full timeout, so this many people it could not answer for, with no
#: answer for anybody between them, stop the send. The message that stops it says "three".
_UNCHECKED_IN_A_ROW = 3
#: The shortest time between two emails to one person, so moving the day cannot send twice in a week.
_MIN_GAP_DAYS = 6
#: Every two weeks is every second chosen day: longer than one week, shorter than two.
_FORTNIGHT_GAP_DAYS = 13
#: How far ahead the next email is looked for.
_NEXT_SEND_HORIZON = timedelta(days=400)
_DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_SAMPLES = (
    MailTitle(
        "A sample film",
        2024,
        "movie",
        "In a real email, this line says why they might like it.",
        url="https://watch.plex.tv",
        genres=("Adventure", "Comedy"),
        summary="In a real email, this says what the film is about, in a sentence or two.",
        scores=Scores(7.4, 8.4),
    ),
    MailTitle(
        "A sample show",
        2023,
        "show",
        "In a real email, this button opens the show's own page.",
        url="https://watch.plex.tv",
        genres=("Drama", "Mystery"),
        summary="In a real email, this says what the show is about, in a sentence or two.",
        scores=Scores(8.1, 9.2),
    ),
)
#: A second of each, for an email that holds only films or only shows.
_MORE_SAMPLES = (
    replace(_SAMPLES[0], title="Another sample film", year=2022, genres=("Drama",)),
    replace(_SAMPLES[1], title="Another sample show", year=2021, genres=("Comedy",)),
)


@dataclass(frozen=True)
class RequestEmail(OwnWords):
    """One of the two emails about a person's own request: the owner's words for it, and their template."""

    template_mode: str = "standard"
    template: str = ""

    @property
    def own_template(self) -> str | None:
        """The template it is drawn from, None for the Standard look."""
        return self.template if self.template_mode == "own" else None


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
    #: ``email.send_cron``, which alone says when for ``when`` "custom".
    send_cron: str = ""
    #: Where people can open Overseerr, for `IN_OVERSEERR`.
    overseerr_url: str = ""
    #: ``requests.enabled``: rows look for titles the server lacks.
    finds_missing: bool = False
    #: ``email.style``, ``email.button_color`` and ``email.image_position``.
    style: str = "light"
    button_color: str = ""
    image_position: str = "full"
    #: Where the image is online, "" to put it inside each message.
    image_url: str = ""
    #: ``email.request_button_color``, and ``email.imdb_links``: each title has its scores and links to them.
    request_button_color: str = ""
    imdb_links: bool = True
    #: The owner's own words over the titles ready to watch; "" is the standard ones.
    ready_text: str = ""
    #: ``email.standard_words``: a box the owner left empty is written in the standard words.
    standard_words: bool = True
    #: The owner's own headline and last words; "" is none.
    heading: str = ""
    inbox_line: str = ""
    closing: str = ""
    #: ``email.media``: films, shows or both.
    media: str = mix.BOTH
    #: ``email.kind_labels``: each title says whether it is a movie or a show.
    kind_labels: bool = False
    #: ``email.descriptions``: each title says what it is about.
    descriptions: bool = False
    #: ``email.one_of_each``: with both kinds, a part gives its last title to the other one (`mix.top`).
    one_of_each: bool = False
    #: ``email.reasons`` and ``email.genres``: each title says why it was picked, and its genres.
    reasons: bool = True
    genres: bool = True
    #: The owner's own section headings and buttons; "" is the standard words.
    ready_heading: str = ""
    ready_button: str = ""
    ask_heading: str = ""
    ask_button: str = ""
    #: ``email.skip_quiet``.
    skip_quiet: bool = False
    #: ``email.user_name``: what an email calls a person with no name typed for them (`Person.called`).
    user_name: str = "username"
    #: ``email.template_mode`` and ``email.template``: "own" draws the HTML from the owner's template.
    template_mode: str = "standard"
    template: str = ""
    #: Tell someone their request came in, and that it arrived (`news`). Neither needs ``enabled``.
    on_request: bool = False
    on_ready: bool = False
    #: What those two say, and their templates (`request_emails`).
    asked: RequestEmail = RequestEmail()
    arrived: RequestEmail = RequestEmail()

    @property
    def own_template(self) -> str | None:
        """The template the picks email is drawn from, None for the Standard look."""
        return self.template if self.template_mode == "own" else None

    @property
    def only(self) -> MediaType | None:
        """The one kind of title the email holds, None for both."""
        return None if self.media == mix.BOTH else MediaType(self.media)

    @property
    def mixes(self) -> bool:
        """A part of two or more holds a movie and a show when the person has both (`mix.top`)."""
        return self.media == mix.BOTH and self.one_of_each

    @property
    def overseerr(self) -> bool:
        return self.request_in == IN_OVERSEERR

    @property
    def ask_problem(self) -> str:
        """What stops somebody asking for a title from the email, as the owner should fix it, or ""."""
        if not self.finds_missing:
            return "Turn on Find missing titles first, under Settings, Requests, Basics."
        if self.overseerr:
            where = "Enter the web address of Overseerr first, under Settings, Requests, Email."
            return "" if self.overseerr_url else where
        if self.mode == "off":
            return "Turn on Watchlist requests first, under Settings, Requests, Basics."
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
        if self.when == "custom":
            # The job can also be started by hand, on a day its schedule does not name.
            midnight = datetime.combine(today, time.min).astimezone()
            fires = crontab_trigger(self.send_cron).get_next_fire_time(None, midnight) if self.send_cron else None
            return fires is not None and fires.date() == today
        return today.day == 1 if self.when == "monthly" else today.weekday() == self.day

    @property
    def not_due(self) -> str:
        if self.when == "custom":
            return "Not due today by its own schedule" if self.send_cron else "It has no schedule yet"
        day = "the first of the month" if self.when == "monthly" else f"{_DAYS[self.day]}s"
        every = ", every 2 weeks" if self.when == "fortnightly" else ""
        return f"Not due today. The email goes on {day}{every}"


def _request_email(get: Callable[[str], Any], kind: str) -> RequestEmail:
    """``kind`` is "asked" or "arrived", as in the names of its settings."""
    # A title that was only asked for has no button.
    names = [field.name for field in fields(RequestEmail) if kind == "arrived" or field.name != "button"]
    return RequestEmail(**{name: str(get(f"email.{kind}_{name}") or "") for name in names})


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
        send_cron=str(get("email.send_cron") or ""),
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
        style=str(get("email.style")),
        button_color=str(get("email.button_color") or ""),
        image_position=str(get("email.image_position")),
        image_url=str(get("email.image_url") or ""),
        request_button_color=str(get("email.request_button_color") or ""),
        imdb_links=bool(get("email.imdb_links")),
        ready_text=str(get("email.ready_text") or ""),
        standard_words=bool(get("email.standard_words")),
        heading=str(get("email.heading") or ""),
        inbox_line=str(get("email.inbox_line") or ""),
        closing=str(get("email.closing") or ""),
        media=str(get("email.media")),
        kind_labels=bool(get("email.kind_labels")),
        descriptions=bool(get("email.descriptions")),
        one_of_each=bool(get("email.one_of_each")),
        reasons=bool(get("email.reasons")),
        genres=bool(get("email.genres")),
        ready_heading=str(get("email.ready_heading") or ""),
        ready_button=str(get("email.ready_button") or ""),
        ask_heading=str(get("email.ask_heading") or ""),
        ask_button=str(get("email.ask_button") or ""),
        skip_quiet=bool(get("email.skip_quiet")),
        user_name=str(get("email.user_name")),
        template_mode=str(get("email.template_mode")),
        template=str(get("email.template") or ""),
        on_request=bool(get("email.on_request")),
        on_ready=bool(get("email.on_ready")),
        asked=_request_email(get, "asked"),
        arrived=_request_email(get, "arrived"),
    )


def saved_config(store: SettingsStore) -> EmailConfig:
    return read_config(store.get, signed_in=store.has_secret(account.MICROSOFT_KEY))


def account_connected(get: Callable[[str], Any], store: SettingsStore) -> bool:
    """Whether email can be sent with the settings ``get`` answers, saved or proposed."""
    return read_config(get, signed_in=store.has_secret(account.MICROSOFT_KEY)).connected_as is not None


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


def _state(store: SettingsStore) -> tuple[dict, dict]:
    """What is on record, by user id: the scheduled sends, and the ones sent by hand.

    They are kept under separate keys because an earlier version reads ``on`` from every entry in ``people``, and
    someone only ever sent the email by hand has no scheduled one.
    """
    saved = store.get(EMAIL_STATE_KEY) or {}
    return dict(saved.get("people") or {}), dict(saved.get("hand") or {})


def _save_state(store: SettingsStore, people_sent: dict, hand: dict) -> None:
    value = {"people": people_sent, **({"hand": hand} if hand else {})}
    store.set_in_transaction(EMAIL_STATE_KEY, value)


def _ready_sent(store: SettingsStore, user_id: int, today: date) -> dict[str, str]:
    """The ready titles an email to this person held lately, scheduled or by hand."""
    merged: dict[str, str] = {}
    for record in _state(store):
        for key, day in still_recent(record.get(str(user_id), {}).get("ready"), today).items():
            merged[key] = max(day, merged.get(key, day))
    return merged


def last_sent(store: SettingsStore) -> dict[int, str]:
    """The day each person was last sent the email, on its schedule or by hand, by user id. One the mail server
    refused does not count."""
    days: dict[int, str] = {}
    for record in _state(store):
        for user, send in record.items():
            if send.get("on") and send.get("status") != "failed":
                days[int(user)] = max(send["on"], days.get(int(user), send["on"]))
    return days


def scheduled_on(store: SettingsStore) -> dict[int, date]:
    """The day each person was last tried by the schedule, by user id. A send by hand is not one."""
    people_sent, _ = _state(store)
    return {int(user): date.fromisoformat(entry["on"]) for user, entry in people_sent.items() if entry.get("on")}


def next_send(
    cfg: EmailConfig,
    last_on: Mapping[int, date],
    wanted: Collection[int],
    trigger: BaseTrigger | None,
    now: datetime,
) -> datetime | None:
    """When the schedule will next send an email.

    Args:
        cfg: The saved settings.
        last_on: The day each person was last tried by the schedule (`scheduled_on`).
        wanted: Who gets the email, by user id. Empty while everything is paused.
        trigger: The send job's schedule, or None when it has none.
        now: The local time.

    Returns:
        The first time, in local time without a zone, the job fires on a day the email is due and somebody in
        ``wanted`` was not tried too lately. None when the email is off, holds nothing, or that never happens.
    """
    if not (cfg.enabled and trigger and wanted and (cfg.ask_count or cfg.ready_count)):
        return None
    after = now.astimezone()
    end = after + _NEXT_SEND_HORIZON
    while (fires := trigger.get_next_fire_time(None, after)) is not None and fires <= end:
        fires = fires.astimezone()
        today = fires.date()
        if cfg.due(today) and any(
            user not in last_on or (today - last_on[user]).days >= cfg.min_gap_days for user in wanted
        ):
            return fires.replace(tzinfo=None)
        # Every other time that day gets the same answer.
        after = datetime.combine(today + timedelta(days=1), time.min).astimezone()
    return None


def forget_person_in_session(session: Session, user_id: int) -> None:
    """Drop when a removed person was last emailed. The caller owns the transaction."""
    store = SettingsStore(session)
    people_sent, hand = _state(store)
    found = [record.pop(str(user_id), None) for record in (people_sent, hand)]
    if any(entry is not None for entry in found):
        _save_state(store, people_sent, hand)


def _recently_sent(entry: dict | None, today: date, gap_days: int) -> bool:
    return bool(entry and entry.get("on")) and (today - date.fromisoformat(entry["on"])).days < gap_days


@dataclass(frozen=True)
class ByHand:
    """An email the owner sends now, to people they ticked. It asks neither whether the email is on, nor who gets it,
    nor whether one is due, and the schedule takes no notice of it."""

    #: Names this one send. A job that failed half way runs again, and must not write to anyone twice.
    id: str
    user_ids: frozenset[int]


def _had_already(entry: dict | None, today: date, cfg: EmailConfig, by_hand: ByHand | None) -> bool:
    """``entry`` is the person's record of the same sort: by hand for ``by_hand``, else scheduled."""
    if by_hand:
        return (entry or {}).get("send") == by_hand.id
    return _recently_sent(entry, today, cfg.min_gap_days)


def _count_recent(entry: dict, counts: _Counts) -> None:
    """Count someone left out because an email to them was tried too lately."""
    if entry.get("status") == "failed":
        counts.refused_earlier += 1
    elif entry.get("status") == "unsure":
        counts.unsure += 1
    else:
        counts.already += 1


def _still_wanted(
    session: Session, store: SettingsStore, person: Person, contents: _Contents, by_hand: ByHand | None
) -> bool:
    """Whether this person would be sent this now. A pass takes minutes, and any switch can move meanwhile."""
    cfg = saved_config(store)
    now = next((p for p in people(session) if p.id == person.id), None)
    return (
        (cfg.enabled or by_hand is not None)
        and bool(cfg.ask_count or not contents.asks)
        and bool(cfg.ready_count or not contents.ready)
        and not store.get("paused_all")
        and now is not None
        and not now.restricted
        and now.typed_address == person.typed_address
        and (not now.stopped if by_hand else wants_email(cfg.audience, now.chosen))
    )


def on_the_schedule(cfg: EmailConfig, everyone: Collection[Person], contacts: Mapping[int, MailContact]) -> list[int]:
    """Who the scheduled email is for, by user id, whether or not one is due: whom `run_email` sends to."""
    return [
        person.id
        for person in everyone
        if wants_email(cfg.audience, person.chosen)
        and not (person.restricted or person.stopped)
        and not ((contact := contacts.get(person.account_id)) and contact.rated)
    ]


@dataclass(frozen=True)
class _Contents:
    """What one person's email holds."""

    asks: list[tuple[Offer, MailTitle]]
    ready: list[tuple[ReadyTitle, MailTitle]]
    #: Plex could not say what they can open, so ``ready`` is empty for that reason.
    unchecked: bool = False
    #: Plex was asked what they can see and answered, whether or not a title was left.
    answered: bool = False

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
    #: This person's record of the same sort (scheduled, or by hand) before the claim.
    before: dict | None
    by_hand: bool


def _claim(
    state: State, person: Person, contents: _Contents, today: date, counts: _Counts, by_hand: ByHand | None
) -> _Claimed | None:
    """Record the titles and the send before the message goes. None, and counted, when it must not go."""
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        store = SettingsStore(session, state.secrets)
        people_sent, hand = _state(store)
        record = hand if by_hand else people_sent
        before = record.get(str(person.id))
        if _had_already(before, today, saved_config(store), by_hand):
            _count_recent(before, counts)
            return None
        if not _still_wanted(session, store, person, contents, by_hand):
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
        send = {"on": today.isoformat(), "status": "sending", **({"send": by_hand.id} if by_hand else {})}
        record[str(person.id)] = {**(before or {}), **send, "ready": ready}
        _save_state(store, people_sent, hand)
        session.commit()
        return _Claimed([row.id for row in rows], before, by_hand is not None)


def _settle(state: State, person: Person, status: str | None, claimed: _Claimed) -> None:
    """Write how a send ended. ``status`` None puts the record back as it was: the message certainly never left.
    "failed" was refused, so its titles were not seen and can be sent again."""
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        store = SettingsStore(session, state.secrets)
        people_sent, hand = _state(store)
        record = hand if claimed.by_hand else people_sent
        entry = record.pop(str(person.id), {})
        if status is not None:
            unseen = {"ready": (claimed.before or {}).get("ready", {})} if status == "failed" else {}
            record[str(person.id)] = {**entry, "status": status, **unseen}
        elif claimed.before is not None:
            record[str(person.id)] = claimed.before
        if status in (None, "failed") and claimed.offers:
            session.query(PickOffer).filter(PickOffer.id.in_(claimed.offers)).delete(synchronize_session=False)
        _save_state(store, people_sent, hand)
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


class TmdbFacts(LookupGuard):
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


def listed_scores(state: State, cfg: EmailConfig, *, cached_only: bool = False) -> ListedScores:
    """The scores of titles to request, for one pass. None are looked up for an email that leaves them out."""
    client = None
    if cfg.imdb_links:
        try:
            client = state.run_service.build_mdblist_only()
        except Exception as e:  # a saved key this server cannot read, say: no score is worth an email
            logger.warning("email: scores of titles to request were left out ({})", describe_error(e))
    return ListedScores(client, cached_only=cached_only)


def _with_links(
    cfg: EmailConfig, plextv: PlexTvClient, offers: list[Offer], count: int, facts: TmdbFacts, scores: ListedScores
) -> list[tuple[Offer, MailTitle]]:
    """At most ``count`` of the offers, each with the page its button opens. One with no page is left out."""

    def linked(offer: Offer) -> tuple[Offer, MailTitle] | None:
        t = offer.title
        if cfg.overseerr:
            url = request_url(cfg.overseerr_url, t.media_type.value, t.tmdb_id)
        else:
            slug = plextv.discover_slug(t.tmdb_id, MediaType(t.media_type))
            if slug is None:
                logger.info("email: TMDB {} has no watch.plex.tv page, left out", t.tmdb_id)
                return None
            url = watch_url(t.media_type.value, slug)
        listed = scores.of(t.tmdb_id, t.media_type)
        return offer, _mail_title(offer, url, facts.imdb_id(t.tmdb_id, t.media_type), listed)

    return mix.top(offers, count, kind=lambda offer: offer.title.media_type, usable=linked, mix=cfg.mixes)


def _candidates(cfg: EmailConfig, count: int) -> int:
    """How many titles to request are read for a part of ``count``. One that mixes films and shows reads every
    candidate, so the best of the other kind is there to take."""
    return MAX_CONSIDERED if cfg.mixes and count >= 2 else count


def _mail_title(offer: Offer, url: str, imdb_id: str = "", scores: Scores = NO_SCORES) -> MailTitle:
    t = offer.title
    return MailTitle(
        t.title,
        t.year,
        t.media_type.value,
        offer.reason,
        t.poster_path,
        url,
        t.genres,
        imdb_id,
        summary=t.overview,
        watched=t.seed_title,
        scores=scores,
    )


def ready_mail_title(ready: ReadyTitle, machine_id: str, facts: TmdbFacts) -> MailTitle:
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
        summary=t.summary,
        scores=Scores(t.imdb, t.rt_critic),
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
    #: Titles ready to watch were left out, as Plex could not say what they can open.
    unchecked: int = 0
    #: The connection broke while their email went, so it may not have arrived. It is not sent again.
    unsure: int = 0
    opted_out: int = 0
    switched_off: int = 0
    not_prepared: int = 0
    partly_refused: int = 0
    quiet: int = 0
    #: Sent in the standard look because the owner's template could not be filled in, and why.
    standard_instead: int = 0
    template_problem: str = ""


def run_email(state: State, *, dry_run: bool = False, by_hand: ByHand | None = None) -> dict:
    """One pass of the ``email.send`` job: whoever is due one, or the people in ``by_hand``.

    Raises:
        RuntimeError: plex.tv or the mail server could not be used. The message is safe to show.
    """
    dry_run = dry_run or force_dry_run()
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        cfg = saved_config(store)
        paused = bool(store.get("paused_all"))
        token = store.get("plex.token")
        people_sent, hand = _state(store)
        sent_to = hand if by_hand else people_sent
        last_on = last_sent(store)
        everyone = people(session)
    today = local_now().date()
    for skip, why in (
        (not (cfg.enabled or by_hand), "The email is off"),
        (not (cfg.count or cfg.ready_count), "The email is set to hold no titles, so nothing was sent"),
        (not (cfg.ask_count or cfg.ready_count), f"Nothing was sent. {cfg.ask_problem}"),
        (cfg.audience == "nobody" and not by_hand, "Nobody is chosen to get the email"),
        (paused, "Shortlist is paused, so nothing was sent"),
        (not token, "Skipped. Plex is not connected yet"),
        (not (by_hand or cfg.due(today)), cfg.not_due),
    ):
        if skip:
            return {"detail": why, "quiet": True}

    counts = _Counts()
    wanted = []
    for person in everyone:
        if not (person.id in by_hand.user_ids if by_hand else wants_email(cfg.audience, person.chosen)):
            continue
        if person.restricted:
            counts.restricted += 1
        elif person.stopped:
            counts.opted_out += 1
        elif _had_already(sent_to.get(str(person.id)), today, cfg, by_hand):
            _count_recent(sent_to[str(person.id)], counts)
        else:
            wanted.append(person)
    if cfg.skip_quiet and not by_hand and wanted:
        with state.sessions() as session:
            quiet = _quiet(session, last_on, [person.id for person in wanted])
        counts.quiet = len(quiet)
        wanted = [person for person in wanted if person.id not in quiet]
    stopped = _send_to(state, cfg, token, wanted, today, counts, dry_run, by_hand) if wanted else ""
    return _finish(state, counts, dry_run, stopped)


def _quiet(session: Session, last_on: Mapping[int, str], wanted: Collection[int]) -> set[int]:
    """Who of ``wanted`` has watched nothing since the day they were last sent the email (``last_on``), by user id.
    Someone never emailed, or whose history has not been read from Plex since that day, is not one: what they watched
    is not known."""
    watched = func.max(func.coalesce(WatchedTitle.source_viewed_at, WatchedTitle.viewed_at), type_=UtcDateTime())
    latest = session.query(WatchedTitle.user_id, watched).filter(WatchedTitle.user_id.in_(wanted))
    # `astimezone` gives the server's day, which is the one `local_now` records a send on.
    days = {user: at.astimezone().date().isoformat() for user, at in latest.group_by(WatchedTitle.user_id)}
    reads = session.query(WatchSyncState.user_id, WatchSyncState.last_full_at, WatchSyncState.last_incremental_at)
    known = {
        user
        for user, *times in reads.filter(WatchSyncState.user_id.in_(wanted))
        if user in last_on and any(at and at.astimezone().date().isoformat() > last_on[user] for at in times)
    }
    return {user for user in known if days.get(user, "") < last_on[user]}


def design_of(state: State, cfg: EmailConfig) -> Design:
    """How the email looks now, with its image as it is in the config folder."""
    return Design(
        cfg.style,
        cfg.button_color,
        image.load(state.config_dir),
        image_url=cfg.image_url,
        image_position=cfg.image_position,
        request_button_color=cfg.request_button_color,
    )


def _words(cfg: EmailConfig, server: str, name: str, titles: list[MailTitle], ready: list[MailTitle]) -> Words:
    """The words of one person's email, for the message and for the preview alike."""
    return words_for(
        name,
        server,
        cfg.mode,
        titles,
        ready=ready,
        overseerr=cfg.overseerr,
        subject=cfg.subject,
        note=cfg.note,
        intro=cfg.intro,
        heading=cfg.heading,
        inbox_line=cfg.inbox_line,
        closing=cfg.closing,
        ready_text=cfg.ready_text,
        ready_heading=cfg.ready_heading,
        ready_button=cfg.ready_button,
        ask_heading=cfg.ask_heading,
        ask_button=cfg.ask_button,
        standard_words=cfg.standard_words,
        imdb_links=cfg.imdb_links,
        kind_labels=cfg.kind_labels,
        descriptions=cfg.descriptions,
        reasons=cfg.reasons,
        genres=cfg.genres,
        stop_link=bool(cfg.public_url),
        today=local_now().date(),
    )


@dataclass(frozen=True)
class Letter:
    """What one person's email holds, before it is drawn."""

    #: Which email it is: "picks", "asked" or "arrived".
    email: str
    #: The person.
    name: str
    words: Words
    #: The titles to request, or that they asked for.
    titles: list[MailTitle]
    ready: list[MailTitle]
    #: The owner's template, None for the Standard look.
    template: str | None


def _own_html(
    letter: Letter,
    server: str,
    *,
    stop_url: str,
    design: Design,
    image_src: str,
    poster_src: Callable[[MailTitle], str],
    imdb_href: Callable[[MailTitle], str],
    on_stop_line_added: Callable[[], None] | None = None,
) -> str:
    """One person's email from the owner's own template, for a message and for the preview alike.

    Raises:
        template.TemplateProblem: There is no template, it is not allowed, or it cannot be filled in for them.
    """
    source = letter.template or ""
    if not source.strip():
        raise template.TemplateProblem(template.WRITE_FIRST)
    values = template.values_for(
        letter.words,
        letter.titles,
        letter.ready,
        stop_url=stop_url,
        design=design,
        image_src=image_src,
        server=server,
        user=letter.name,
        today=local_now().date(),
        poster_src=poster_src,
        imdb_href=imdb_href,
    )
    return template.render(source, values, email=letter.email, on_stop_line_added=on_stop_line_added)


def _check_saveable(source: str, email: str) -> None:
    """What a save of ``source`` as the owner's template for this email would refuse.

    Raises:
        template.TemplateProblem: There is no template, or it is not allowed.
    """
    if not source.strip():
        raise template.TemplateProblem(template.WRITE_FIRST)
    template.check(source, email)


def message_for(
    state: State,
    cfg: EmailConfig,
    server: str,
    letter: Letter,
    to: str,
    design: Design,
    *,
    stop_for: Person,
    on_template_problem: Callable[[template.TemplateProblem], None],
) -> EmailMessage:
    """One person's message.

    Args:
        state: The app's state.
        cfg: The email settings.
        server: The Plex server's name.
        letter: What it holds.
        to: The addresses the owner or Plex has for them.
        design: How it looks.
        stop_for: Whose stop link it carries: the person's, or the owner's in a test.
        on_template_problem: Told why the owner's template could not be filled in. The message then has the
            standard look.
    """
    link = stop_url(state, cfg.public_url, stop_for.account_id) if cfg.public_url else ""

    def own_html(image_src: str) -> str | None:
        try:
            return _own_html(
                letter,
                server,
                stop_url=link,
                design=design,
                image_src=image_src,
                poster_src=lambda title: title.big_poster_url,
                imdb_href=lambda title: title.imdb_url,
            )
        except template.TemplateProblem as problem:
            on_template_problem(problem)
            return None

    return build_message(
        letter.words,
        letter.titles,
        ready=letter.ready,
        # One message to every address the owner typed for them: a mail header takes commas between addresses.
        to=", ".join(transport.split_addresses(to)),
        from_name=sender_name(cfg.from_name, server),
        from_address=cfg.from_address,
        stop_url=link,
        design=design,
        html_part=None if letter.template is None else own_html,
    )


def _letter(cfg: EmailConfig, server: str, name: str, titles: list[MailTitle], ready: list[MailTitle]) -> Letter:
    """The picks email for one person."""
    return Letter("picks", name, _words(cfg, server, name, titles, ready), titles, ready, cfg.own_template)


def _ready_next(
    state: State,
    session: Session,
    user: User,
    count: int,
    today: date,
    cfg: EmailConfig,
    ctx: EngineContext | None,
) -> Found | None:
    """The titles ready to watch for this person's next email: none an email held lately. None when Plex could not
    say (`ready_for`)."""
    sent = _ready_sent(SettingsStore(session, state.secrets), user.id, today)
    table = state.run_service.library_table
    return ready_for(session, table, user, count, ctx=ctx, sent=sent, media=cfg.only, mixed=cfg.mixes)


def _plex_to_ask(state: State) -> EngineContext | None:
    """What an email asks Plex through about what a person can see, or None when it cannot be built."""
    try:
        return state.run_service.build_context(dry_run=True, plex_only=True)
    except Exception as e:
        # A send's job keeps only the message it raises, not what caused it.
        logger.warning("email: Plex could not be asked who can open what ({})", describe_error(e))
        return None


def linked_machine_id(session: Session) -> str:
    server = linked_server(session)
    return server.machine_id if server else ""


def _send_to(
    state: State,
    cfg: EmailConfig,
    token: str,
    wanted: list[Person],
    today: date,
    counts: _Counts,
    dry_run: bool,
    by_hand: ByHand | None = None,
) -> str:
    """Send to each person in turn. Returns why the pass stopped early, or ""."""
    address = addresses(state, token, wanted)
    with state.sessions() as session:
        keys = _pool_keys(session, [p.id for p in wanted]) if cfg.ask_count else set()
        machine_id = linked_machine_id(session)
    # This also brings the copy of the libraries up to date, which titles ready to watch are read from.
    owned = owned_titles(state, keys) if keys or cfg.ready_count else set()
    if owned is None:
        raise RuntimeError("The libraries could not be read, so nothing was sent.")
    requests_cfg, tmdb = (
        state.run_service.build_requests_context() if cfg.ask_count else (None, state.run_service.build_tmdb_only())
    )
    allow = AppCheck(requests_cfg, tmdb) if requests_cfg else None
    plextv = PlexTvClient(token, "")
    curator = None if dry_run or not cfg.ask_count else _curator(state)
    facts = TmdbFacts(None if dry_run else tmdb)
    scores = ListedScores(None) if dry_run else listed_scores(state, cfg)
    name = server_name(state)
    design = design_of(state, cfg)
    # One for the whole send, so plex.tv's list of everyone's tokens is read once.
    ctx = _plex_to_ask(state) if cfg.ready_count else None
    if cfg.ready_count and ctx is None:
        raise RuntimeError(
            "Plex could not say who can open what, so nothing was sent. Check that Plex is running, then send again."
        )

    def contents_for(person: Person) -> _Contents:
        with state.sessions() as session:
            user = session.get(User, person.id)
            found = (
                _ready_next(state, session, user, cfg.ready_count, today, cfg, ctx) if cfg.ready_count else Found([])
            )
            # As with the Watchlist emails, nobody is told of a title we cannot vouch for.
            unchecked = found is None
            if unchecked:
                logger.warning(
                    "email: person {} gets no titles ready to watch, as Plex could not say what they can open",
                    person.id,
                )
            ready = found.titles if found is not None else []
            answered = found is not None and found.answered
            # Only a Plex page can turn out to be missing. The AI words no more titles than it did before.
            worded = cfg.ask_count + (0 if cfg.overseerr else _SPARE)
            offers = (
                offers_for(
                    session,
                    user,
                    max(worded, _candidates(cfg, cfg.ask_count)),
                    owned=owned,
                    allow=allow,
                    curator=curator,
                    media=cfg.only,
                    ask_for=worded,
                )
                if cfg.ask_count
                else []
            )
        return _Contents(
            _with_links(cfg, plextv, offers, cfg.ask_count, facts, scores),
            [(title, ready_mail_title(title, machine_id, facts)) for title in ready],
            unchecked,
            answered,
        )

    mail: transport.Connection | None = None
    unchecked_in_a_row = 0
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
            if unchecked_in_a_row >= _UNCHECKED_IN_A_ROW:
                return (
                    "Plex could not say what three people in a row can open, so the remaining emails were not sent. "
                    "Check that Plex is running, then send again."
                )
            problems: list[template.TemplateProblem] = []
            try:
                contents = contents_for(person)
                if contents.unchecked:
                    counts.unchecked += 1
                    unchecked_in_a_row += 1
                elif contents.answered:
                    # Somebody Plex was never asked about says nothing about whether it is back.
                    unchecked_in_a_row = 0
                if not contents:
                    if not contents.unchecked:
                        counts.nothing += 1
                    continue
                message = message_for(
                    state,
                    cfg,
                    name,
                    _letter(cfg, name, person.called(cfg.user_name), contents.ask_titles, contents.ready_titles),
                    contact.address,
                    design,
                    stop_for=person,
                    on_template_problem=problems.append,
                )
            except Exception as e:
                logger.warning("email: person {}'s titles could not be prepared ({})", person.id, describe_error(e))
                counts.not_prepared += 1
                continue
            if problems:
                logger.warning(
                    "email: person {} gets the standard email, as the template could not be filled in: {}",
                    person.id,
                    problems[0],
                )
            sent = counts.sent
            if mail is None:
                counts.sent += 1
            else:
                if not mail.is_alive():
                    mail.close()
                    mail = cfg.connect(state)
                stopped = _send_one(state, mail, message, person, contents, today, counts, by_hand)
                if stopped:
                    return stopped
            if problems and counts.sent > sent:
                counts.standard_instead += 1
                counts.template_problem = str(problems[0])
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
    by_hand: ByHand | None,
) -> str:
    claimed = _claim(state, person, contents, today, counts, by_hand)
    if claimed is None:
        return ""
    try:
        partly_refused = mail.send(message)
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
        counts.partly_refused += partly_refused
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
        (counts.unsure, "whose last email may not have arrived because the connection broke"),
        (counts.opted_out, "who stopped the emails themselves"),
        (counts.switched_off, "switched off while it was sending"),
        (counts.not_prepared, "whose titles could not be checked"),
        (counts.unchecked, "whose titles ready to watch were left out because Plex could not say what they can open"),
        (counts.partly_refused, "with an address the mail server refused"),
        (counts.quiet, "who haven't watched anything since their last email"),
    ):
        if count:
            parts.append(f"{count} {words}")
    if counts.standard_instead:
        got = "would have got" if dry_run else "got"
        parts.append(
            f"{counts.standard_instead} {got} the Standard email because your template could not be filled in: "
            f"{counts.template_problem.rstrip('.')}"
        )
    detail = ", ".join(parts)
    if dry_run:
        detail += ". Safe mode or a preview, so nothing was sent" if counts.sent else ""
    quiet = not (counts.sent or counts.refused or counts.unchecked or stopped)
    if not quiet:
        with state.sessions() as session:
            add_audit(
                session,
                "email.send",
                "warning" if stopped or counts.refused or counts.unchecked else "info",
                dry_run=dry_run,
                **vars(counts),
                stopped=stopped,
            )
            session.commit()
    if stopped:
        raise RuntimeError(f"{stopped} {detail}.")
    return {"detail": detail, "quiet": quiet}


def send_to_owner(
    state: State,
    user_id: int | None,
    changed: Callable[[EmailConfig], EmailConfig],
    letter_for: Callable[[EmailConfig, str, str, Person, bool], tuple[Letter, str]],
    refusal: Callable[[EmailConfig], str] = lambda _: "",
) -> tuple[bool, str] | None:
    """Send the owner one email at their own Plex address.

    Args:
        state: The app's state.
        user_id: Whose email to show, None for the owner's own. It never changes who the message goes to, or
            whose stop link it carries.
        changed: Lays what the page holds and has not saved over the saved settings. It must change nothing about
            the account or the sending address.
        letter_for: What the message holds, and a note for the owner, given the settings, the Plex token, the server's
            name, the person and whether that is the owner.
        refusal: Why these settings make no email, or "".

    Returns:
        Whether it was sent, and a sentence for the owner. None when ``user_id`` names nobody.
    """
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        saved = saved_config(store)
        token = store.get("plex.token")
        shown = None
        if user_id is not None:
            user = session.get(User, user_id)
            if user is None:
                return None
            shown = person_of(user)
    # The stop link is the owner's own and goes where the saved settings say, never where a draft does.
    cfg = replace(changed(saved), public_url=saved.public_url)
    if not cfg.can_send:
        return False, "Connect your email account first, under Settings, Requests, Email."
    if not token:
        return False, "Plex is not connected yet."
    if refused := refusal(cfg):
        return False, refused
    owner = _owner(state)
    try:
        contact = addresses(state, token, [owner]).get(owner.account_id) if owner else None
    except RuntimeError as e:
        return False, str(e)
    if owner is None or contact is None or not contact.address:
        return False, "Your Plex account has no email address. Type one in Email address on your page under Users."
    person = shown or owner
    server = server_name(state)
    letter, note = letter_for(cfg, token, server, person, person.id == owner.id)
    held = len(letter.titles) + len(letter.ready)
    if force_dry_run():
        would = f"{held} {'title' if held == 1 else 'titles'}"
        return False, f"Safe mode is on, so nothing was sent. It would have sent {would} to you."
    if letter.template is not None:
        try:
            # So a test never passes a template that cannot be kept.
            _check_saveable(letter.template, letter.email)
        except template.TemplateProblem as problem:
            return False, str(problem)
    problems: list[template.TemplateProblem] = []
    message = message_for(
        state,
        cfg,
        server,
        letter,
        contact.address,
        design_of(state, cfg),
        stop_for=owner,
        on_template_problem=problems.append,
    )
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
    if problems:
        reason = str(problems[0]).rstrip(".")
        note += f" This is the Standard email, because your template could not be filled in: {reason}."
    where = "" if owner.typed_address else ", your Plex address. To use another, type it on your page under Users"
    return True, f"Sent to {mask(contact.address)}{where}.{note}"


def send_test(
    state: State, *, user_id: int | None = None, draft: Mapping[str, object] | None = None
) -> tuple[bool, str] | None:
    """Send the owner one picks email (`send_to_owner`). Records no offer.

    ``draft`` is what the page holds and has not saved, under `EmailConfig`'s field names.
    """

    def refusal(cfg: EmailConfig) -> str:
        if not (cfg.count or cfg.ready_count):
            return "Choose at least one title for the email first."
        if cfg.count and cfg.overseerr and not cfg.overseerr_url:
            return "Enter the web address of Overseerr first."
        return ""

    def letter_for(cfg: EmailConfig, token: str, server: str, person: Person, whose_own: bool) -> tuple[Letter, str]:
        # As a real send leaves titles to request out. On their own they are shown, so an owner sees them before
        # switching requests on.
        asks = cfg.ask_count if cfg.ready_count else cfg.count
        titles, ready, note = _test_titles(state, token, cfg, person, asks, whose_own=whose_own)
        if cfg.count and not asks:
            note += f" It leaves out titles to request. {cfg.ask_problem}"
        return _letter(cfg, server, person.called(cfg.user_name), titles, ready), note

    return send_to_owner(state, user_id, lambda saved: replace(saved, **(draft or {})), letter_for, refusal)


def _owner(state: State) -> Person | None:
    with state.sessions() as session:
        owner = session.query(User).filter_by(user_type=UserType.OWNER.value).first()
        if owner is None:
            return None
        return person_of(owner)


def _local_offers(state: State, user_id: int, count: int, cfg: EmailConfig) -> list[Offer]:
    """The offers an email of ``count`` is chosen from, from what is on file: no AI, no apps or holds, and the
    library table as it stands."""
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
        return offers_for(session, user, _candidates(cfg, count), owned=owned, media=cfg.only) if user else []


def _samples(asks: int, ready_count: int, media: str = mix.BOTH) -> tuple[list[MailTitle], list[MailTitle]]:
    """Made-up titles to request and ready to watch, for the parts the email has and the kinds it holds."""
    one, other = {
        mix.MOVIE: (_SAMPLES[0], _MORE_SAMPLES[0]),
        mix.SHOW: (_SAMPLES[1], _MORE_SAMPLES[1]),
    }.get(media, _SAMPLES)
    if asks and ready_count:
        return [other], [one]
    return ([], [one, other]) if ready_count else ([one, other], [])


def _test_titles(
    state: State, token: str, cfg: EmailConfig, person: Person, asks: int, *, whose_own: bool
) -> tuple[list[MailTitle], list[MailTitle], str]:
    """Up to ``asks`` titles to request and the ones ready to watch for a test, and a note on any samples.

    A real email leaves out a part with nothing in it. A test shows a sample there, so an owner whose own account
    has no rows still sees every part they chose. ``whose_own``: ``person`` is the owner, so the note says "you".
    """
    titles: list[MailTitle] = []
    ready: list[MailTitle] = []
    kept_back = shown_unchecked = False
    try:
        facts = TmdbFacts(state.run_service.build_tmdb_only())
        scores = listed_scores(state, cfg)
        offers = _local_offers(state, person.id, asks, cfg)
        ctx = _plex_to_ask(state) if cfg.ready_count else None
        with state.sessions() as session:
            machine_id = linked_machine_id(session)
            user = session.get(User, person.id)
            table = state.run_service.library_table
            count, only, mixed = cfg.ready_count, cfg.only, cfg.mixes
            found = ready_for(session, table, user, count, ctx=ctx, media=only, mixed=mixed) if user else Found([])
            shown_unchecked = ctx is None or found is None
            if user and ctx and (found is None or not found.titles):
                without = ready_for(session, table, user, count, ctx=None, media=only, mixed=mixed) or Found([])
                if found is None:
                    # Plex cannot say: the owner is shown them anyway, as nobody else is sent a test.
                    found = without
                else:
                    kept_back = bool(without.titles)
        titles = [title for _, title in _with_links(cfg, PlexTvClient(token, ""), offers, asks, facts, scores)]
        ready = [ready_mail_title(title, machine_id, facts) for title in (found.titles if found is not None else [])]
        facts.warn_failures()
    except Exception as e:
        logger.warning("email: the test used sample titles ({})", describe_error(e))
    sample_titles, sample_ready = _samples(asks, cfg.ready_count, cfg.media)
    them, their = ("you", "your own") if whose_own else ("them", "their")
    if kept_back:
        one = len(sample_ready) == 1
        what = "The title ready to watch is a sample" if one else "The titles ready to watch are samples"
        note = f" {what}, because a real email would leave out every title in {their} rows."
        if not titles and sample_titles:
            note += f" The title to request is a sample, because there is none to offer {them} yet."
        return titles or sample_titles, sample_ready, note
    unchecked = ""
    if shown_unchecked and ready:
        they = "you" if whose_own else "they"
        unchecked = (
            f" Plex could not say what {they} can see, so these titles were not checked."
            " A real email holds only checked ones."
        )
    if not titles and not ready:
        return sample_titles, sample_ready, f" It shows sample titles, because there is nothing to offer {them} yet."
    if not titles and sample_titles:
        note = f" The title to request is a sample, because there is none to offer {them} yet."
        return sample_titles, ready, note + unchecked
    if not ready and sample_ready:
        note = f" The title ready to watch is a sample, because {their} rows have nothing to show yet."
        return titles, sample_ready, note
    return titles, ready, unchecked


@dataclass(frozen=True, kw_only=True)
class Page:
    """One email drawn for the settings page, with its pictures read from this server."""

    #: "" when the template is ``refused``.
    html: str
    #: What is wrong with the owner's own template, or None.
    template_problem: template.TemplateProblem | None = None
    #: A save would refuse the template. False with a `template_problem`: it cannot be filled in for this person, and
    #: `html` is the standard email they would be sent.
    refused: bool = False
    #: The owner's template left the stop link out, so its line was added.
    stop_line_added: bool = False


def page_for(state: State, cfg: EmailConfig, server: str, letter: Letter) -> Page:
    """The email as `message_for` would send it."""
    design = design_of(state, cfg)
    api = f"{state.base_path}/api"
    # As a message does: the linked copy when there is one, and only for an image that was uploaded.
    image_src = (design.image_url or f"{api}/email/image?v={design.image.version}") if design.image else ""

    def poster_src(title: MailTitle) -> str:
        # A title in a library has no TMDB poster here: the page shows the one Plex has.
        if title.rating_key:
            return f"{api}/picks/{title.rating_key}/poster"
        return title.big_poster_url if letter.words.descriptions else title.poster_url

    def imdb_href(title: MailTitle) -> str:
        # No title is looked up for a page, so each link is drawn and goes nowhere, as the stop link does.
        return title.imdb_url or "#"

    def standard_page() -> str:
        return html_for(
            letter.words,
            letter.titles,
            letter.ready,
            # Drawn as a link, and never one that stops anybody's emails.
            stop_url="#" if cfg.public_url else "",
            design=design,
            image_src=image_src,
            image_alt=sender_name(cfg.from_name, server),
            poster_src=poster_src,
            imdb_href=imdb_href,
        )

    if letter.template is None:
        return Page(html=standard_page())
    try:
        # What a save would refuse shows here too, before the owner presses it.
        _check_saveable(letter.template, letter.email)
    except template.TemplateProblem as problem:
        return Page(html="", template_problem=problem, refused=True)
    added: list[bool] = []
    try:
        page = _own_html(
            letter,
            server,
            # An address no link in a template is likely to equal, so the stop line is added when it is missing.
            stop_url="#stop" if cfg.public_url else "",
            design=design,
            image_src=image_src,
            poster_src=poster_src,
            imdb_href=imdb_href,
            on_stop_line_added=lambda: added.append(True),
        )
    except template.TemplateProblem as problem:
        return Page(html=standard_page(), template_problem=problem)
    # Without a public address the line says how to stop, and holds no link.
    return Page(html=page, stop_line_added=bool(cfg.public_url and added))


@dataclass(frozen=True, kw_only=True)
class Preview(Page):
    words: Words
    #: The titles to request, and the ones ready to watch.
    titles: list[MailTitle]
    ready: list[MailTitle]
    #: What an owner starts from when they change the words.
    standard_intro: str
    standard_ready_heading: str
    standard_ready_button: str
    standard_ask_heading: str
    standard_ask_button: str


def preview(state: State, user_id: int, draft: Mapping[str, object]) -> Preview | None:
    """What one person would be sent, without the AI's wording and without links.

    Args:
        state: The app's state.
        user_id: The person.
        draft: What the page holds and has not saved, under `EmailConfig`'s field names. It is laid over the saved
            settings.

    Returns:
        None when the person is unknown.
    """
    with state.sessions() as session:
        cfg = replace(saved_config(SettingsStore(session, state.secrets)), **draft)
        user = session.get(User, user_id)
        if user is None:
            return None
        name = person_of(user).called(cfg.user_name)
        # A preview sends nothing, and asking would cost a round trip to plex.tv on every refresh and hold the page
        # when plex.tv hangs.
        found = _ready_next(state, session, user, cfg.ready_count, local_now().date(), cfg, ctx=None)
    # A page asks MDBList nothing, so a title it never answered for shows no score here.
    scores = listed_scores(state, cfg, cached_only=True)
    titles = mix.top(
        _local_offers(state, user_id, cfg.count, cfg),
        cfg.count,
        kind=lambda offer: offer.title.media_type,
        usable=lambda offer: _mail_title(
            offer, "", scores=scores.of(offer.title.tmdb_id, MediaType(offer.title.media_type))
        ),
        mix=cfg.mixes,
    )
    ready = [ready_mail_title(title, "", TmdbFacts(None)) for title in (found.titles if found is not None else [])]
    shown = (titles, ready) if titles or ready else _samples(cfg.count, cfg.ready_count, cfg.media)
    server = server_name(state, for_page=True)
    letter = _letter(cfg, server, name, *shown)
    ready_heading, ask_heading = standard_headings(len(shown[0]))
    how_to_ask = standard_intro(server, cfg.mode, overseerr=cfg.overseerr, one=cfg.count == 1, button=cfg.ask_button)
    return Preview(
        words=letter.words,
        titles=titles,
        ready=ready,
        standard_intro=how_to_ask,
        standard_ready_heading=ready_heading,
        standard_ready_button=STANDARD_WATCH_BUTTON,
        standard_ask_heading=ask_heading,
        standard_ask_button=standard_button(cfg.overseerr),
        **vars(page_for(state, cfg, server, letter)),
    )
