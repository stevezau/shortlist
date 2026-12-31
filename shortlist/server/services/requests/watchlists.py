"""People's Plex Watchlists as Shortlist stored them, and the requests made from them.

The ``watchlists.read`` job reads every switched-on person's list, records it in ``watchlist_titles``, files the
missing titles in the request inbox and, when the owner chose it, sends some through the inbox's own send.
Nothing here writes to Plex or plex.tv.

A title is only ever marked as gone by a read that finished and held titles: a hidden list looks empty.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from loguru import logger
from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.engine.clients.plex_watchlist import (
    FAILED,
    KNOWN,
    NOT_FRIEND,
    PRIVATE,
    PersonRead,
    PlexWatchlistClient,
    WatchlistEntry,
)
from shortlist.engine.models import (
    MediaType,
    MissingTitle,
    RequestConfig,
    RequestWhy,
    SeerrTarget,
    TitleKey,
    UserProfile,
    UserType,
)
from shortlist.engine.requests.holds import hold_reason
from shortlist.engine.requests.missing import drop_what_apps_have, reason_to_wait, shows_without_tvdb
from shortlist.engine.rows.watchlist import collect_watchlists
from shortlist.server.db.assistant_models import AssistantRequestDispatch
from shortlist.server.db.models import (
    Collection,
    PickOffer,
    RequestCandidate,
    User,
    WatchlistTitle,
    iso_utc,
)
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.safe_mode import force_dry_run
from shortlist.server.services.jobs import enqueue_in_session
from shortlist.server.services.library import index as library_index
from shortlist.server.services.requests import arrivals
from shortlist.server.services.requests.actions import (
    config_for_row,
    recently_refused_requests,
    request_configs_by_row,
)
from shortlist.server.services.requests.filing import Key, candidate, missing_title
from shortlist.server.services.requests.pool import row_that_found
from shortlist.server.services.requests.send import send_inbox_requests
from shortlist.server.services.requests.title_state import handled_titles, once_held, owned_titles
from shortlist.server.services.trailers import overseerr
from shortlist.server.settings_store import WATCHLIST_STATE_KEY, SettingsStore

JOB_KIND = "watchlists.read"
ROW_NAME = "Watchlist"
MODE_KEY = "requests.watchlist_mode"
_SENDING = ("send_suggested", "send_all")
_WEEK = timedelta(days=7)
#: How long a title the app turned down waits before this feature asks again.
_RETRY_AFTER = timedelta(hours=24)
#: How many titles on a list that read as empty before still count as just added. An empty list and a hidden one
#: read the same, so more than this is taken for an old list that was unhidden.
_JUST_ADDED = 5
#: Why a Watchlist gave no titles, as the Requests page words it (`watchlists-unread.tsx`).
_UNREAD_WORDS = {PRIVATE: "hidden or empty", NOT_FRIEND: "not a Plex friend", FAILED: "couldn't be read"}


@dataclass(frozen=True)
class _Person:
    id: int
    account_id: int
    username: str
    slug: str
    owner: bool


def _state(store: SettingsStore) -> dict:
    return dict(store.get(WATCHLIST_STATE_KEY) or {})


def effective_mode(get: Callable[[str], object]) -> str:
    """What happens to a Watchlist title now: the setting, or "off" while requests themselves are off."""
    return str(get(MODE_KEY)) if get("requests.enabled") else "off"


def switch_on_in_session(session: Session, secrets) -> None:
    """Watchlist requests were just switched on or changed: every title already listed waits for the owner.

    Rows on file are marked now. ``baselined`` is emptied so each person's next reads mark whatever else they
    find, except what they are offered after this moment. A read is queued. The caller owns the transaction.
    """
    session.query(WatchlistTitle).update({WatchlistTitle.before_switch: True}, synchronize_session=False)
    store = SettingsStore(session, secrets)
    switched = {"mode_on": True, "switched_on_at": iso_utc(datetime.now(UTC)), "baselined": {}, "empty": {}}
    store.set_in_transaction(WATCHLIST_STATE_KEY, {**_state(store), **switched})
    enqueue_in_session(session, JOB_KIND)


def mode_changed_in_session(session: Session, secrets, old: str, new: str) -> None:
    """Hold what is already listed whenever the effective mode changes to one that requests. The caller owns the
    transaction."""
    if new not in ("off", old):
        switch_on_in_session(session, secrets)


def forget_person_in_session(session: Session, user_id: int) -> None:
    """Take a removed person out of the Watchlist state and off the sends made for them."""
    store = SettingsStore(session)
    saved = _state(store)
    if saved:
        for key in saved.keys() & {"baselined", "known", "empty", "people", "read_whole"}:
            saved[key] = {k: v for k, v in saved[key].items() if k != str(user_id)}
        store.set_in_transaction(WATCHLIST_STATE_KEY, saved)
    person = AssistantRequestDispatch.request_body["watchlist_user_id"].as_integer()
    for claim in session.query(AssistantRequestDispatch).filter(person == user_id):
        claim.request_body = {k: v for k, v in claim.request_body.items() if k != "watchlist_user_id"}


def _needed(session: Session, mode: str) -> bool:
    if mode != "off":
        return True
    wanted = or_(Collection.watchlist_row, Collection.trailer_row)
    if session.query(Collection.id).filter(Collection.enabled, wanted).first() is not None:
        return True
    agents = session.query(Collection.agent_tools).filter(Collection.enabled, Collection.theme_mode == "agent")
    return any("watchlist" in (tools or []) for (tools,) in agents)


def read_for(session: Session) -> list[User]:
    """Whose Watchlists are read: everyone switched on, on the server and not paused."""
    return [u for u in session.query(User).filter(*BUILT_FOR) if not (u.prefs or {}).get("paused")]


def _people(session: Session) -> list[_Person]:
    return [
        _Person(u.id, u.plex_account_id, u.username, u.slug, u.user_type == UserType.OWNER.value)
        for u in read_for(session)
    ]


def _still_eligible(session: Session, people: list[_Person]) -> list[_Person]:
    """Those of ``people`` not removed, paused or switched off since they were listed."""
    now = {p.id for p in _people(session)}
    return [p for p in people if p.id in now]


@dataclass(frozen=True)
class FeedReader:
    """What watching the Watchlist feeds needs to know."""

    token: str
    people: frozenset[int]  # the plex.tv account ids whose lists are read
    owner: int
    read_at: datetime  # when every list was last read


def feed_reader(state: State) -> FeedReader | None:
    """Whose additions to watch for, or None while nothing needs the Watchlists or none was read yet."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        read_at, token = _state(store).get("read_at"), store.get("plex.token")
        if not read_at or not token or not _needed(session, effective_mode(store.get)):
            return None
        people = _people(session)
        owner = session.query(User.plex_account_id).filter(User.user_type == UserType.OWNER.value).scalar()
    return FeedReader(str(token), frozenset(p.account_id for p in people), owner or 0, datetime.fromisoformat(read_at))


def run_watchlists(state: State, accounts: Sequence[int] = ()) -> dict:
    """One pass of the job. Returns its result; ``quiet`` is True when nothing changed.

    ``accounts`` reads only these people's lists, for a title the feed showed them adding. What is on file about
    everyone else stays as it is.
    """
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        mode = effective_mode(store.get)
        if not _needed(session, mode):
            if (saved := _state(store)).get("known") or saved.get("empty"):
                # What is added from here on is seen late, so the next read can't say when.
                store.set_in_transaction(WATCHLIST_STATE_KEY, {**saved, "known": {}, "empty": {}})
            arrivals.stop_waiting(session)
            session.commit()
            return {"detail": "Nothing needs the Watchlists, so none were read", "quiet": True}
        token = store.get("plex.token")
        if not token:
            return {"detail": "Skipped. Plex is not connected yet", "quiet": True}
        if mode == "off":
            saved = _state(store)
            if saved.get("mode_on"):
                store.set_in_transaction(WATCHLIST_STATE_KEY, {**saved, "mode_on": False})
        elif not _state(store).get("mode_on"):
            switch_on_in_session(session, state.secrets)
        session.commit()
        people = [p for p in _people(session) if not accounts or p.account_id in accounts]
        switched_on_at = _state(store).get("switched_on_at")

    sources, profiles, _ = state.run_service.build_request_sources_only()
    reads = PlexWatchlistClient(token, known=KNOWN).read((p.account_id, p.owner) for p in people)
    from_seerr = _read_through_seerr(sources.overseerr if sources else None, profiles, people, reads)

    added, gone = _record(state, people, reads, from_seerr, mode, switched_on_at, everyone=not accounts)
    unread = Counter(why for person in people if (why := reads[person.account_id].why))
    detail = f"Read {len(people) - unread.total()} of {len(people)} Watchlists"
    if unread:
        detail += f" ({', '.join(f'{unread[why]} {words}' for why, words in _UNREAD_WORDS.items() if unread[why])})"
    detail += f"; {added} added, {gone} taken off"
    filed = sent = 0
    seen = _seen(people, reads)
    # First, or a film Overseerr takes for available is never asked for. The feed can queue a read of a few people every
    # few seconds, and Overseerr lists all it has for this, so theirs asks only about the titles they list.
    overseerr.put_right(state, only=set().union(*seen.values()) if accounts else None)
    if mode != "off":
        filed, sent, note = _request(state, people, mode, seen, everyone=not accounts)
        detail += f"; {filed} added to Requests, {sent} sent"
        if note:
            detail += f". {note}"
    arrivals.note(state, new=True)
    return {"detail": detail, "quiet": not (added or gone or filed or sent)}


def _read_through_seerr(
    target: SeerrTarget | None, roster: list[UserProfile], people: list[_Person], reads: dict[int, PersonRead]
) -> set[int]:
    """Fill in the people whose list plex.tv doesn't show from Overseerr, which reads with their own sign-in.

    Not for a failed read: another source's list would pass for theirs. Only a list with titles counts,
    since Overseerr answers a failed read with an empty one. Returns the accounts filled in.
    """
    unread = {p.account_id for p in people if reads[p.account_id].why in (NOT_FRIEND, PRIVATE)}
    viewers = [profile for profile in roster if profile.plex_account_id in unread]
    filled: set[int] = set()
    if target is None or not viewers:
        return filled
    ledger = collect_watchlists(target, roster, viewers)
    for account in unread & ledger.read:
        titles = [WatchlistEntry(t.tmdb_id, t.media_type, t.title) for t in ledger.for_person(account)]
        if titles:
            reads[account] = PersonRead(titles, complete=True)
            filled.add(account)
    return filled


def _record(
    state: State,
    people: list[_Person],
    reads: dict[int, PersonRead],
    from_seerr: set[int],
    mode: str,
    switched_on_at: str | None,
    *,
    everyone: bool,
) -> tuple[int, int]:
    """Store what was read and who could not be. Returns how many titles were added and taken off."""
    added = taken_off = 0
    #: Titles somebody lists for the first time.
    fresh: set[Key] = set()
    gone: set[Key] = set()
    now = datetime.now(UTC)
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        store = SettingsStore(session, state.secrets)
        saved = _state(store)
        baselined = dict(saved.get("baselined") or {})
        # Whose list was read to the end last time, and from where: only for them does a new title have a date.
        followed = dict(saved.get("known") or {})
        read_now = {str(p.id) for p in people}
        known = {} if everyone else {k: v for k, v in followed.items() if k not in read_now}
        # Where each person's last list with nothing missing came from.
        read_whole = dict(saved.get("read_whole") or {})
        # Whose list has read as empty since the switch, and shown nothing yet.
        empty = dict(saved.get("empty") or {})
        # Switched while the lists were being read: this read is from before it, so it baselines nobody.
        current = effective_mode(store.get) == mode and saved.get("switched_on_at") == switched_on_at
        people = _still_eligible(session, people)
        for person in people:
            read = reads[person.account_id]
            if not read.titles:
                if read.why == PRIVATE and current:
                    empty[str(person.id)] = True
                continue
            source = "overseerr" if person.account_id in from_seerr else "plex"
            whole = read.complete or read.answered
            # Not a list plex.tv hides: Overseerr may have failed when it read as empty, and it would look the same.
            was_empty = str(person.id) in empty and source == "plex"
            held = {(r.media, r.tmdb_id): r for r in session.query(WatchlistTitle).filter_by(user_id=person.id)}
            now_listed = {(entry.media_type.value, entry.tmdb_id) for entry in read.titles}
            # One that still has what it had before was hidden, not emptied.
            was_empty = was_empty and not any(row.gone_at is None and key in now_listed for key, row in held.items())
            just_added = whole and was_empty and len(read.titles) <= _JUST_ADDED
            first = mode != "off" and baselined.get(str(person.id)) != source and not just_added
            unknown = followed.get(str(person.id)) != source and not just_added
            # Offered since the switch, so added since the switch: a first read must not hold it back.
            offered = _offered_since(session, person.id, saved.get("switched_on_at")) if first or unknown else set()
            for entry in read.titles:
                key = (entry.media_type.value, entry.tmdb_id)
                row = held.get(key)
                if row is None:
                    row = WatchlistTitle(user_id=person.id, tmdb_id=entry.tmdb_id, media=key[0], first_seen_at=now)
                    session.add(row)
                    fresh.add(key)
                    came = True
                else:
                    came = row.gone_at is not None
                    # A list can read short once and look as if titles went and came back. Overseerr's says it is whole
                    # even then, so what comes back in one is never taken for a new request.
                    if came and source != "plex":
                        row.asked_told_at = row.asked_told_at or now
                    elif came and row.asked_told_at is not None and now - row.asked_told_at > _WEEK:
                        row.asked_told_at = None
                if came:
                    row.gone_at, row.first_seen_at = None, now
                    row.already_listed = unknown and key not in offered
                    if row.arrival == arrivals.DONE:
                        row.arrival = ""
                    added += 1
                row.title = entry.title[:512] or row.title or ""
                row.year = entry.year or row.year
                row.before_switch = bool(row.before_switch) or (first and key not in offered)
            if read.complete:
                # Overseerr serves an empty page when its own plex.tv read fails, and a different list once the person
                # has used its own watchlist, so a title missing there never takes a request away.
                sure = source == "plex" and read_whole.get(str(person.id)) == source
                read_whole[str(person.id)] = source
                for key, row in held.items():
                    if key not in now_listed and row.gone_at is None:
                        row.gone_at = now
                        taken_off += 1
                        if sure:
                            gone.add(key)
            # A read that failed part way leaves titles that would look new next time. One title plex.tv does not
            # know must not hold this person's list back for good.
            if whole:
                known[str(person.id)] = source
                empty.pop(str(person.id), None)
                if mode != "off" and current:
                    baselined[str(person.id)] = source
        unsure = {int(user_id) for user_id, source in {**followed, **read_whole}.items() if source != "plex"}
        withdrawn = _withdraw(session, gone, unsure)
        # One the owner deleted is filed again when somebody new lists it. Not one still in Requests, which would
        # come back when it is deleted later, and never one a library held.
        waiting = {(m, t) for m, t in session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id)}
        ask_again = withdrawn | (fresh - waiting - _held(saved))
        unread = {str(p.id): reads[p.account_id].why for p in people if reads[p.account_id].why}
        failed = sum(1 for why in unread.values() if why == FAILED)
        if not everyone:
            unread |= {k: v for k, v in (saved.get("people") or {}).items() if k not in read_now}
        store.set_in_transaction(
            WATCHLIST_STATE_KEY,
            {
                **saved,
                "baselined": baselined,
                "known": known,
                "read_whole": read_whole,
                "empty": empty,
                "people": unread,
                # Not filed any more, so adding it again asks again.
                "filed": [key for key in saved.get("filed") or [] if tuple(key) not in ask_again],
                "read_at": iso_utc(now) if everyone else saved.get("read_at"),
            },
        )
        session.commit()
    if failed:
        logger.warning("watchlists: {} of {} lists could not be read this time", failed, len(people))
    return added, taken_off


def _held(saved: dict) -> set[Key]:
    """Titles a library held when they were first listed. Before these were kept apart, they were among the filed."""
    return {tuple(key) for key in saved.get("held", saved.get("filed")) or []}


def _withdraw(session: Session, gone: set[Key], unsure: set[int]) -> set[Key]:
    """Delete the waiting requests that only Watchlists asked for and nobody lists any more. Returns their titles.

    One a row or an agent also asked for stays, and so does one whose send has started or that someone in ``unsure``
    ever had listed: their lists can read short, so theirs may still be there.
    """
    if not gone:
        return set()
    session.flush()
    listed = or_(WatchlistTitle.gone_at.is_(None), WatchlistTitle.user_id.in_(unsure))
    still = {(m, t) for m, t in session.query(WatchlistTitle.media, WatchlistTitle.tmdb_id).filter(listed)}
    left = gone - still - handled_titles(session)
    withdrawn = set()
    for row in session.query(RequestCandidate).filter_by(status="pending"):
        key = (row.media_type, row.tmdb_id)
        if key in left and row.why and all(why.get("source") == "watchlist" for why in row.why):
            session.delete(row)
            withdrawn.add(key)
    if withdrawn:
        logger.info("watchlists: {} waiting titles left Requests, nobody lists them any more", len(withdrawn))
    return withdrawn


def _offered_since(session: Session, user_id: int, since: str | None) -> set[Key]:
    if not since:
        return set()
    offers = session.query(PickOffer.media, PickOffer.tmdb_id).filter(
        PickOffer.user_id == user_id, PickOffer.offered_at > datetime.fromisoformat(since)
    )
    return {(media, tmdb_id) for media, tmdb_id in offers}


def _may_send(
    session: Session, store: SettingsStore, mode: str, ids: list[int]
) -> Callable[[_Person, WatchlistTitle], bool]:
    """Whether the mode sends a title, one of ``ids``, for the person who lists it.

    `send_suggested` needs Shortlist to have suggested it to them, or to anyone before they added it: a household
    shares browsers, so a title is often added from another person's account. That order is only known for a list
    read from plex.tv, since Overseerr's copy can leave a title out and show it again.
    """
    if mode == "send_all":
        return lambda person, entry: True
    theirs: set[tuple[int, str, int]] = set()
    first: dict[Key, datetime] = {}
    offers = session.query(PickOffer.user_id, PickOffer.media, PickOffer.tmdb_id, PickOffer.offered_at)
    for user_id, media, tmdb_id, at in offers.filter(PickOffer.tmdb_id.in_(ids)).order_by(PickOffer.offered_at):
        theirs.add((user_id, media, tmdb_id))
        first.setdefault((media, tmdb_id), at)
    dated = {int(user_id) for user_id, source in (_state(store).get("known") or {}).items() if source == "plex"}

    def may_send(person: _Person, entry: WatchlistTitle) -> bool:
        key = (entry.media, entry.tmdb_id)
        if (person.id, *key) in theirs:
            return True
        return key in first and person.id in dated and not entry.already_listed and entry.first_seen_at > first[key]

    return may_send


def _listed(session: Session, people: list[_Person]) -> dict[Key, list[tuple[_Person, WatchlistTitle]]]:
    """Each title now on someone's Watchlist, with who has it, earliest first."""
    by_id = {p.id: p for p in people}
    rows = (
        session.query(WatchlistTitle)
        .filter(WatchlistTitle.gone_at.is_(None), WatchlistTitle.user_id.in_(by_id))
        .order_by(WatchlistTitle.first_seen_at, WatchlistTitle.id)
    )
    out: dict[Key, list[tuple[_Person, WatchlistTitle]]] = {}
    for row in rows:
        out.setdefault((row.media, row.tmdb_id), []).append((by_id[row.user_id], row))
    return out


def asked_for(session: Session, secrets) -> dict[TitleKey, set[str]]:
    """Whose Watchlist holds each title now, by username, for a run to count as people who want it.

    Nobody's while Watchlist requests are off. A title listed before they were switched on waits for the owner, so it
    counts for nobody.
    """
    if effective_mode(SettingsStore(session, secrets).get) == "off":
        return {}
    listed = _listed(session, _people(session))
    asked = {key: {p.username for p, entry in wanting if not entry.before_switch} for key, wanting in listed.items()}
    return {TitleKey(tmdb_id, MediaType(media)): names for (media, tmdb_id), names in asked.items() if names}


def _wanted_by(cfg: RequestConfig, wanting: list[tuple[_Person, WatchlistTitle]]) -> dict:
    """The fields of a filed title that say who has it listed."""
    return {
        "demand": len(wanting),
        "tags": {person.slug for person, _ in wanting} if cfg.auto_user_tag else set(),
        "wanters": {person.username for person, _ in wanting},
        "why": [
            RequestWhy(person.username, ROW_NAME, source="watchlist", account_id=person.account_id)
            for person, _ in wanting
        ],
    }


def _seen(people: list[_Person], reads: dict[int, PersonRead]) -> dict[int, set[Key]]:
    """What this pass saw on each person's list. Anything else on file for them may have been taken off since."""
    return {p.id: {(entry.media_type.value, entry.tmdb_id) for entry in reads[p.account_id].titles} for p in people}


def _request(
    state: State, people: list[_Person], mode: str, seen: dict[int, set[Key]], *, everyone: bool
) -> tuple[int, int, str]:
    """File the missing titles and send what the mode allows. Returns filed, sent and what stopped it."""
    cfg, tmdb = state.run_service.build_requests_context()
    if cfg is None:
        return 0, 0, "Turn on Find missing titles under Settings, Requests, Basics"
    with state.sessions() as session:
        # Everyone who lists a title is named on its request, also when only some lists were read now.
        listed = _listed(session, _still_eligible(session, people) if everyone else _people(session))
    if not everyone:
        theirs = {person.id for person in people}
        listed = {key: found for key, found in listed.items() if theirs & {person.id for person, _ in found}}
    if not listed:
        return 0, 0, ""
    owned = owned_titles(state, listed, followed=library_index.is_followed(state))
    if owned is None:
        return 0, 0, "The libraries could not be read, so nothing was requested"

    filed = _file(state, cfg, tmdb, listed, owned, mode, everyone=everyone)
    if mode not in _SENDING:
        return filed, 0, ""
    if force_dry_run():
        return filed, 0, "Safe mode is on, so nothing was sent"
    return filed, _send(state, cfg, tmdb, listed, owned, mode, seen), ""


def titles_apps_have(session: Session) -> set[Key]:
    """Listed titles the last read left alone because Overseerr, Radarr or Sonarr has them already."""
    return {(media, tmdb_id) for media, tmdb_id in _state(SettingsStore(session)).get("in_apps") or []}


def _file(state: State, cfg: RequestConfig, tmdb, listed: dict, owned: set[Key], mode: str, *, everyone: bool) -> int:
    """Put each newly missing title in the inbox, once.

    A title the owner deletes there stays deleted while the same people list it, and is filed again when somebody
    lists it for the first time (`_record`). One a library held stays out whoever adds it.
    """
    with state.sessions() as session:
        saved = _state(SettingsStore(session, state.secrets))
        filed = {tuple(k) for k in saved.get("filed") or []}
        skip = owned | filed | handled_titles(session) | once_held(session, listed)
        skip |= {(m, t) for m, t in session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id)}
    titles = [
        title
        for key, wanting in listed.items()
        if key not in skip
        and (title := missing_title(tmdb, key, wanting[0][1].year, _wanted_by(cfg, wanting))) is not None
    ]
    wanted = drop_what_apps_have(cfg, tmdb, titles) if titles else []
    left = {title.key for title in wanted}
    in_apps = {(t.media_type.value, t.tmdb_id) for t in titles if t.key not in left}
    excluded = sum(1 for title in wanted if title.excluded)
    if excluded:
        logger.info("watchlists: {} titles are on an exclusion list, left out of Requests", excluded)

    added = 0
    with state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        store = SettingsStore(session, state.secrets)
        if effective_mode(store.get) != mode:
            return 0
        eligible = {p.id for p in _people(session)}
        on_file = {(m, t) for m, t in session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id)}
        # Remembered for as long as anyone's rows hold the title, read this pass or not. One a library holds
        # counts as filed, so deleting it there never brings it back.
        listable = session.query(WatchlistTitle.media, WatchlistTitle.tmdb_id).distinct()
        filed = {tuple(k) for k in _state(store).get("filed") or []} | (owned & set(listed))
        listable = {(m, t) for m, t in listable}
        filed &= listable
        held = _held(_state(store)) | (owned & set(listed))
        held &= listable
        for title in wanted:
            key = (title.media_type.value, title.tmdb_id)
            wanting = [entry for entry in listed[key] if entry[0].id in eligible]
            if title.excluded or key in on_file or not wanting:
                continue
            filing = candidate(replace(title, **_wanted_by(cfg, wanting)))
            filing.row_slug = row_that_found(session, *key, [person.id for person, _ in wanting])
            session.add(filing)
            filed.add(key)
            added += 1
        if not everyone:
            in_apps |= {tuple(key) for key in _state(store).get("in_apps") or []} - listed.keys()
        kept = {"filed": sorted(filed), "held": sorted(held), "in_apps": sorted(in_apps)}
        store.set_in_transaction(WATCHLIST_STATE_KEY, {**_state(store), **kept})
        session.commit()
    return added


def _claims_since(session: Session, since: datetime) -> list[tuple[int, Key, str, str | None]]:
    """``(person, title, status, outcome)`` of every send this feature started since then."""
    body = AssistantRequestDispatch.request_body
    person = body["watchlist_user_id"].as_integer()
    rows = session.execute(
        select(
            person,
            body["title"]["media_type"].as_string(),
            body["title"]["tmdb_id"].as_integer(),
            AssistantRequestDispatch.status,
            AssistantRequestDispatch.result["outcome"].as_string(),
        ).where(person.is_not(None), AssistantRequestDispatch.created_at >= since)
    )
    return [(user_id, (media, tmdb_id), status, outcome) for user_id, media, tmdb_id, status, outcome in rows]


def _used_this_week(session: Session, now: datetime) -> dict[int, int]:
    """How many titles each person has had sent in the last week. One refused before or by the app asked for
    nothing."""
    used: dict[int, int] = {}
    for user_id, _, status, _ in _claims_since(session, now - _WEEK):
        if status != "refused":
            used[user_id] = used.get(user_id, 0) + 1
    return used


def _not_yet(session: Session, now: datetime) -> set[Key]:
    """Titles not to send now whoever asks: just tried or refused, or dealt with already.

    One that never reached the app (``skipped_not_sent``: unreachable, asked to slow down) goes at the next check.
    """
    claims = _claims_since(session, now - _RETRY_AFTER)
    held = {key for _, key, _, outcome in claims if outcome != "skipped_not_sent"}
    held |= {(k.media_type.value, k.tmdb_id) for k in recently_refused_requests(session)}
    return held | handled_titles(session)


def _send(
    state: State, cfg: RequestConfig, tmdb, listed: dict, owned: set[Key], mode: str, seen: dict[int, set[Key]]
) -> int:
    """Send the Watchlist titles that may go without the owner, within each person's week.

    Not called in safe mode, where the send path would only preview and audit the same titles every pass.
    """
    now = datetime.now(UTC)
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        if store.get("paused_all") or effective_mode(store.get) != mode:
            return 0
        eligible = {p.id for p in _people(session)}
        listed = {
            key: wanting
            for key, entries in listed.items()
            if (wanting := [e for e in entries if e[0].id in eligible and key in seen.get(e[0].id, ())])
        }
        weekly = int(store.get("requests.watchlist_weekly"))
        used = _used_this_week(session, now)
        waits = owned | _not_yet(session, now)
        configs = request_configs_by_row(session, cfg)
        pending = [
            (row.id, _as_missing(row), config_for_row(configs, row.row_slug))
            for row in session.query(RequestCandidate).filter_by(status="pending", excluded=False)
            if (row.media_type, row.tmdb_id) in listed and (row.media_type, row.tmdb_id) not in waits
        ]
        may_send = _may_send(session, store, mode, [title.tmdb_id for _, title, _ in pending])

    def who(key: Key) -> _Person | None:
        return next(
            (
                person
                for person, entry in listed[key]
                if not entry.before_switch and used.get(person.id, 0) < weekly and may_send(person, entry)
            ),
            None,
        )

    pending = [entry for entry in pending if who((entry[1].media_type.value, entry[1].tmdb_id))]
    if not pending:
        return 0
    wanted = drop_what_apps_have(cfg, tmdb, [title for _, title, _ in pending])
    still = {TitleKey(t.tmdb_id, t.media_type) for t in wanted if not t.excluded}

    notes: dict[int, dict] = {}
    held: dict[int, str] = {}
    for candidate_id, title, row_cfg in pending:
        if len(notes) >= cfg.max_per_run:
            break
        key = (title.media_type.value, title.tmdb_id)
        person = who(key)
        if title.key not in still or person is None:
            continue
        reason = reason_to_wait(
            row_cfg,
            title,
            no_tvdb=bool(shows_without_tvdb(tmdb, [title])),
            hold=hold_reason(tmdb, title, row_cfg.holds_for(title.media_type)),
        )
        if reason:
            held[candidate_id] = reason
            continue
        notes[candidate_id] = {"watchlist_user_id": person.id}
        used[person.id] = used.get(person.id, 0) + 1

    if held:
        with state.sessions() as session:
            for row in session.query(RequestCandidate).filter(RequestCandidate.id.in_(held)):
                if not row.send_failed:
                    row.detail = held[row.id]
            session.commit()
    # Read again: the TMDB and app lookups above take time, and either may have changed.
    with state.sessions() as session:
        if effective_mode(SettingsStore(session, state.secrets).get) != mode:
            return 0
        eligible = {p.id for p in _people(session)}
    notes = {cid: note for cid, note in notes.items() if note["watchlist_user_id"] in eligible}
    if not notes:
        return 0
    result = send_inbox_requests(state, list(notes), dry_run=False, actor="watchlist", claim_notes=notes)
    return result["sent"]


def waiting_reasons(session: Session, secrets, keys: list[Key]) -> dict[Key, str]:
    """Why each of ``keys`` waits, for those held by the weekly limit of everyone it could be sent for, on all
    of their lists before the setting was turned on, or never suggested when only suggestions are sent.

    Reads the database only, by the same rules as `_send`.
    """
    store = SettingsStore(session, secrets)
    mode = effective_mode(store.get)
    if mode not in _SENDING or not keys or force_dry_run() or store.get("paused_all"):
        return {}
    weekly = int(store.get("requests.watchlist_weekly"))
    now = datetime.now(UTC)
    used, held = _used_this_week(session, now), _not_yet(session, now)
    ids = [tmdb_id for _, tmdb_id in keys]
    may_send = _may_send(session, store, mode, ids)
    offers = session.query(PickOffer.media, PickOffer.tmdb_id).filter(PickOffer.tmdb_id.in_(ids))
    suggested = {(media, tmdb_id) for media, tmdb_id in offers}
    unread = _state(store).get("people") or {}
    names = {u.id: u.display_name or u.username for u in session.query(User)}
    listed = _listed(session, _people(session))
    out: dict[Key, str] = {}
    for key in keys:
        wanting = [entry for entry in listed.get(key, []) if may_send(*entry)]
        could = [person for person, entry in wanting if not entry.before_switch]
        seen = [person for person in could if str(person.id) not in unread]
        if key in held:
            continue
        if mode == "send_suggested" and key in listed and not wanting and key not in suggested:
            out[key] = "Waiting: Shortlist didn't suggest this one."
        elif wanting and not could:
            out[key] = "Waiting: it may already have been on a Watchlist when you last changed this."
        elif could and not seen:
            who = could[0].id
            found = "was hidden or empty" if unread[str(who)] == PRIVATE else "couldn't be read"
            out[key] = f"Waiting: {names[who]}'s Watchlist {found} at the last check."
        elif seen and all(used.get(p.id, 0) >= weekly for p in seen):
            person = seen[0]
            out[key] = f"Waiting: {names[person.id]} has had {used[person.id]} sent this week."
    return out


def _as_missing(row: RequestCandidate) -> MissingTitle:
    return MissingTitle(
        tmdb_id=row.tmdb_id,
        title=row.title,
        media_type=MediaType(row.media_type),
        year=row.year,
        rating=row.rating,
        vote_count=row.vote_count,
        language=row.language or "",
        demand=row.demand,
    )
