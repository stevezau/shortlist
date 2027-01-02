"""Which titles each person's trailer row shows."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial

from sqlalchemy.orm import Query, Session
from starlette.datastructures import State

from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType, is_blocked
from shortlist.engine.picking.limits import outside_year, rated_enough
from shortlist.engine.requests.offers import MAX_CONSIDERED, Offer
from shortlist.server.db.models import (
    Collection,
    CollectionUserOverride,
    PickOffer,
    RequestCandidate,
    TrailerChoice,
    TrailerFile,
    TrailerPick,
    User,
    WatchlistTitle,
)
from shortlist.server.prefs import blocked_keys
from shortlist.server.services.people.library_access import library_keys
from shortlist.server.services.people.person_row_overrides import usable_override_values
from shortlist.server.services.requests.offering import AppCheck, limits_of, offers_for, waiting_for
from shortlist.server.services.requests.pool import pool_of
from shortlist.server.services.requests.title_state import handled_titles, waiting_titles
from shortlist.server.services.requests.watchlists import effective_mode
from shortlist.server.services.themes.theme_rotation import rotating_users
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.answers import asks_for
from shortlist.server.services.trailers.ledger import CHANNEL
from shortlist.server.services.trailers.removal import KEEP_FOR
from shortlist.server.services.trailers.state import Key, Outcome
from shortlist.server.settings_store import SettingsStore, row_recency

#: How long a title whose clip could not be used is offered to nobody, by the state it was left in.
_RETRY_AFTER = {"failed": timedelta(days=14), "later": timedelta(days=1)}


@dataclass(frozen=True)
class Place:
    """One person's place in a row, before anything is chosen for them."""

    #: What they hold and keep, longest held first, with each name and year.
    kept: dict[Key, tuple[str, int | None]]
    #: Those of ``kept`` that go once a clip is ready in their place.
    going: list[Key]
    #: Every title they keep is in a library they can open and that takes clips now.
    in_reach: bool
    #: All their titles are chosen again: the row's lean on release date changed, or the AI picked a whole new row.
    again: bool
    #: The lean their titles were last chosen by, or are chosen by now.
    lean: float
    #: What the AI last picked for them.
    choice: TrailerChoice | None

    @property
    def stays(self) -> list[Key]:
        return [key for key in self.kept if key not in self.going]

    def free(self, size: int) -> int:
        """How many of a row's ``size`` places can take another title."""
        return size if self.again else max(0, size - len(self.stays))


@dataclass(frozen=True)
class Standing:
    """What is on file about the rows before any person is looked at."""

    mode: str  # `requests.watchlist_mode`
    rows: list[Collection]
    #: Per row, who it builds for. Someone paused keeps nothing, and a restriction profile is offered nothing.
    people: dict[int, list[User]]
    leans: dict[int, float]
    sizes: dict[tuple[int, int], int | None]
    #: As `trailers.state` keeps them, per row and person.
    chosen_by: dict[str, dict[str, float]]
    going: dict[str, dict[str, list[Key]]]
    #: Titles whose clip could not be used last time. One may fill a free place later, but makes no title go.
    tried: set[Key]
    #: Those of ``tried`` it is too soon to offer again.
    failed: set[Key]
    #: Titles nobody keeps.
    leaving: set[Key]
    #: Titles on the Requests page the owner has not decided on.
    waiting: set[Key]

    def size(self, row: Collection, user: User) -> int:
        return self.sizes.get((row.id, user.id)) or row.size

    def place(
        self,
        session: Session,
        row: Collection,
        user: User,
        *,
        usable: AbstractSet[MediaType],
        libraries: AbstractSet[MediaType],
        dry_run: bool,
    ) -> Place:
        """Where ``user`` stands in ``row``. Drops the titles that leave, unless it is a dry run.

        Args:
            session: An open session. This commits it.
            row: The row.
            user: The person.
            usable: The kinds they can open a library of that takes clips.
            libraries: The kinds that have such a library now.
            dry_run: Whether to leave the database alone.
        """
        kept = _kept_picks(session, row, user, self.leaving, dry_run)
        # Before the lean was recorded, every title was chosen without one.
        chosen_with = self.chosen_by.get(str(row.id), {}).get(str(user.id), 0.0)
        # Titles from a library that is out of reach stay as they are, so choosing again waits for it.
        in_reach = bool(usable) and all(MediaType(media) in libraries for media, _tmdb_id in kept)
        choice = session.query(TrailerChoice).filter_by(collection_id=row.id, user_id=user.id).one_or_none()
        again = in_reach and (self.leans[row.id] != chosen_with or (choice is not None and choice.whole_row))
        was_going = {tuple(key) for key in self.going.get(str(row.id), {}).get(str(user.id), ())}
        going = [] if again else [key for key in kept if key in was_going and key not in self.waiting]
        return Place(kept, going, in_reach, again, self.leans[row.id] if again else chosen_with, choice)


def standing(state: State, owned: set[Key]) -> Standing:
    """Read what is on file. ``owned`` as in `choose`."""
    now = datetime.now(UTC)
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        mode = effective_mode(store.get)
        rows = session.query(Collection).filter(Collection.enabled, Collection.trailer_row).all()
        if mode == "off":
            rows = []
        saved = trailer_state.read(session)
        unusable = session.query(TrailerFile).filter(TrailerFile.state.in_(_RETRY_AFTER)).all()
        failed = {(f.media, f.tmdb_id) for f in unusable if now - f.last_used_at < _RETRY_AFTER[f.state]}
        turned_down = {
            (m, t)
            for m, t in session.query(RequestCandidate.media_type, RequestCandidate.tmdb_id).filter(
                RequestCandidate.excluded
            )
        }
        return Standing(
            mode=mode,
            rows=rows,
            people={row.id: [u for u in rotating_users(session, row) if not u.restriction_profile] for row in rows},
            leans={row.id: row_recency(store, row.recency) for row in rows},
            sizes=_own_sizes(session, rows),
            chosen_by=saved.get("leans") or {},
            going=saved.get("going") or {},
            tried={(f.media, f.tmdb_id) for f in unusable},
            failed=failed,
            leaving=owned | turned_down | failed | handled_titles(session),
            waiting=waiting_titles(session),
        )


def access_of(ctx: EngineContext, now: Standing, libraries: dict[MediaType, str]) -> dict[int, set[MediaType] | None]:
    """Per person in a row, which of the libraries that hold clips they can open, or None when Plex could not say."""
    everyone = {user.id: user for users in now.people.values() for user in users} if libraries else {}
    listed = {user_id: library_keys(ctx, user) for user_id, user in everyone.items()}
    return {
        user_id: None if found is None else {media for media, key in libraries.items() if key in found}
        for user_id, found in listed.items()
    }


def still_on(state: State) -> bool:
    """Asking everyone takes a while, and the owner may turn the row off or pause Shortlist meanwhile."""
    with state.sessions() as session:
        paused = SettingsStore(session, state.secrets).get("paused_all")
        return trailer_state.setup_of(session).on and not paused


def still_theirs(session: Session, asked: Collection, user_id: int) -> bool:
    """Whether the row is still there and on, still asks for what it did in ``asked`` and still builds for this
    person."""
    row = session.query(Collection).filter_by(id=asked.id, enabled=True, trailer_row=True).one_or_none()
    if row is None or asks_for(row) != asks_for(asked):
        return False
    return any(user.id == user_id and not user.restriction_profile for user in rotating_users(session, row))


def only_kind(usable: AbstractSet[MediaType]) -> MediaType | None:
    """The one kind of title someone can be shown, or None for both."""
    return next(iter(usable)) if len(usable) == 1 else None


def app_check(state: State) -> AppCheck | None:
    """The check of the download apps one pass shares, or None when nothing can be asked for."""
    cfg, tmdb = state.run_service.build_requests_context()
    return AppCheck(cfg, tmdb) if cfg else None


def picked_by_ai(choice: TrailerChoice | None, lean: float) -> dict[Key, str]:
    """The titles of ``choice`` with their reasons, best first. None of them count once the row leans another way."""
    if choice is None or choice.recency != lean:
        return {}
    return {(str(media), int(tmdb_id)): str(reason) for media, tmdb_id, reason in choice.titles}


def choose(
    state: State, ctx: EngineContext, libraries: dict[MediaType, str], owned: set[Key], outcome: Outcome
) -> dict[Key, tuple[str, int | None]]:
    """Bring each person's chosen titles up to date. Returns every title somebody holds, with its name and year.

    A title stays for up to 14 days, unless it falls outside the row's limits, with two exceptions. One that waits on
    the Requests page takes the place of the title that person has had longest. And when the row's lean on release date
    changed since the last pass, or the AI picks for someone for the first time or by new words, that person's titles
    are chosen again: one they hold stays only while it is still among the best for them. A title that makes room stays
    until `let_go` finds a clip in its place.

    A row hidden where it has too few titles gets that many of each kind before the best of either fill the rest, in a
    full row in place of the titles held longest.

    Args:
        state: The app state.
        ctx: The pass's engine context.
        libraries: The library clips of each kind can go into now.
        owned: Which titles the libraries hold, as themselves or as another tool's trailer.
        outcome: The pass's outcome.
    """
    now = standing(state, owned)
    if now.mode == "off":
        outcome.problems.append(
            "Find missing titles or Watchlist requests are off, so the Titles to ask for row is emptied"
        )
    held: dict[Key, tuple[str, int | None]] = {}
    seen: set[tuple[int, int]] = set()
    #: Per row and person, the lean their titles were last chosen by.
    chosen_now: dict[str, dict[str, float]] = {str(row.id): {} for row in now.rows}
    #: Per row and person, the titles that go once a clip is ready in their place.
    going_now: dict[str, dict[str, list[Key]]] = {str(row.id): dict(now.going.get(str(row.id), {})) for row in now.rows}
    #: Waiting titles a download app has or would not take, so nobody else with a full row asks about them again.
    refused: set[Key] = set()

    allow, dry_run = app_check(state), outcome.dry_run
    access = access_of(ctx, now, libraries)
    outcome.no_access = sum(1 for found in access.values() if found is not None and not found)

    for row in now.rows:
        for user in now.people[row.id]:
            seen.add((row.id, user.id))
            size, usable = now.size(row, user), access.get(user.id) or set()
            with state.sessions() as session:
                place = now.place(session, row, user, usable=usable, libraries=libraries.keys(), dry_run=dry_run)
                kept, going, again, stays = place.kept, place.going, place.again, place.stays
                chosen_now[str(row.id)][str(user.id)] = place.lean
                going_now[str(row.id)][str(user.id)] = going
                held.update(kept)
                if not usable:
                    continue
                may_go = [key for key in stays if key not in now.waiting and MediaType(key[0]) in usable]
                has_place = place.free(size) > 0
                if not (has_place or may_go):
                    continue
                fewest = _fewest_of_each(row, size, usable)
                short = Counter({kind: fewest for kind in MediaType if kind in usable}) - _kinds(() if again else stays)
                person = session.get(User, user.id)
                scope = {
                    "owned": owned | (now.failed if has_place else now.tried),
                    "media": only_kind(usable),
                    "row": row,
                }
                could_wait = set() if has_place else waiting_for(session, person, **scope)
                new_waiting = could_wait - kept.keys() - refused
                if not (has_place or new_waiting or short):
                    continue
                ask = partial(
                    offers_for,
                    session,
                    person,
                    size * 2,
                    allow=allow,
                    recency=now.leans[row.id],
                    held=kept.keys() if again else frozenset(),
                    chosen=picked_by_ai(place.choice, now.leans[row.id]),
                )
                offers = ask(**scope)
                # Asked for apart, as the best of one kind can leave the other out of what is looked through.
                lead = [o for kind, n in short.items() for o in _enough(ask(**scope | {"media": kind}), n, kept, again)]
                if again and place.choice and not dry_run:
                    # Only the picks read above: the AI may have saved new ones for them since.
                    used = {"id": place.choice.id, "chosen_at": place.choice.chosen_at}
                    session.query(TrailerChoice).filter_by(**used).update({"whole_row": False})
                # Waiting titles come first, so with another title last none of them was cut off unasked.
                if len(could_wait) <= MAX_CONSIDERED and not (offers and _key(offers[-1]) in now.waiting):
                    refused |= new_waiting - {_key(o) for o in offers}
                leads = {_key(o) for o in lead}
                offers = lead + [o for o in offers if _key(o) not in leads]
                wanted = (now.waiting | leads) - now.tried
                best = [_key(o) for o in offers if again or _key(o) in wanted][:size]
                make_room = _displaced(may_go, best, _kinds({*stays, *best}), size, fewest)
                going += make_room
                places = size - (len(stays) - len(make_room))
                for offer in [o for o in offers if _key(o) not in kept][: max(0, places)]:
                    title, key = offer.title, _key(offer)
                    held[key] = (title.title, title.year)
                    if not dry_run:
                        session.add(
                            TrailerPick(
                                collection_id=row.id,
                                user_id=user.id,
                                tmdb_id=title.tmdb_id,
                                media=key[0],
                                title=title.title[:512],
                                year=title.year,
                                reason=offer.reason[:255],
                            )
                        )
                if make_room and not dry_run:  # with the titles, so a pass that stops here leaves no row too long
                    trailer_state.update_in_transaction(session, going=going_now)
                session.commit()

    if not dry_run:
        with state.sessions() as session:
            for table in (TrailerPick, TrailerChoice):
                for record in session.query(table):
                    if (record.collection_id, record.user_id) not in seen:
                        session.delete(record)
            going_now = {
                row_id: {user_id: keys for user_id, keys in going.items() if (int(row_id), int(user_id)) in seen}
                for row_id, going in going_now.items()
            }
            trailer_state.update_in_transaction(session, leans=chosen_now, going=going_now)
            session.commit()
    return held


def let_go(state: State, *, dry_run: bool) -> None:
    """Take away the titles `choose` found better ones for, longest held first, as far as the row stays as full.

    Run after the clips are made. When they could not be made, a row keeps what it had. Safe mode takes nothing away.
    """
    if dry_run:
        return
    with state.sessions() as session:
        going_before = trailer_state.read(session).get("going") or {}
        rows = session.query(Collection).filter(Collection.id.in_([int(row_id) for row_id in going_before])).all()
        sizes = _own_sizes(session, rows)
        ready = {
            (media, tmdb_id)
            for media, tmdb_id in session.query(TrailerFile.media, TrailerFile.tmdb_id).filter(
                TrailerFile.state == "ready", TrailerFile.rating_key.is_not(None)
            )
        }
        unfinished = {(f.media, f.tmdb_id) for f in session.query(TrailerFile).filter_by(state="new")}
        going_now: dict[str, dict[str, list[Key]]] = {}
        for row in rows:
            left = going_now.setdefault(str(row.id), {})
            for user_id, keys in going_before[str(row.id)].items():
                going = {tuple(key) for key in keys}
                picks = {(p.media, p.tmdb_id): p for p in _picks_of(session, row.id, int(user_id))}
                in_place = sum(1 for key in picks if key not in going and key in ready)
                places = max(0, (sizes.get((row.id, int(user_id))) or row.size) - in_place)
                # One with no clip fills no place, so it never stays instead of one that has.
                shown = [key for key in picks if key in going and key in ready]
                # Nor does one Plex has yet to list, but only a clip somebody holds is finished by the next pass.
                left[user_id] = shown[max(0, len(shown) - places) :] + [k for k in picks if k in going & unfinished]
                for key in going & picks.keys() - set(left[user_id]):
                    session.delete(picks[key])
        trailer_state.update_in_transaction(session, going=going_now)
        session.commit()


def _key(offer: Offer) -> Key:
    return offer.title.media_type.value, offer.title.tmdb_id


def _fewest_of_each(row: Collection, size: int, usable: AbstractSet[MediaType]) -> int:
    """How many titles of each kind a row needs to show in both libraries. 0 when it is one library, or too small."""
    fewest = row.min_titles or 0
    return fewest if len(usable) > 1 and size >= fewest * len(usable) else 0


def _kinds(keys: Iterable[Key]) -> Counter[MediaType]:
    return Counter(MediaType(media) for media, _tmdb_id in keys)


def _enough(offers: list[Offer], count: int, kept: AbstractSet[Key], again: bool) -> list[Offer]:
    """The best ``count`` of one kind, or none when there are fewer: the row would not show there with them either."""
    new = [o for o in offers if again or _key(o) not in kept][:count]
    return new if len(new) == count else []


def _displaced(may_go: list[Key], best: list[Key], left: Counter[MediaType], size: int, fewest: int) -> list[Key]:
    """Which titles make room for the ``best``: the first of those that ``may_go``, until the row's ``size`` is left.
    None goes that would leave fewer than ``fewest`` of its kind. ``left`` counts each kind, the ``best`` included."""
    going = []
    for key in may_go:
        kind = MediaType(key[0])
        if left.total() > size and key not in best and left[kind] > fewest:
            left[kind] -= 1
            going.append(key)
    return going


def _own_sizes(session: Session, rows: list[Collection]) -> dict[tuple[int, int], int | None]:
    """``(row, person)`` -> the number of titles set for that person alone."""
    by_id = {row.id: row for row in rows}
    return {
        (o.collection_id, o.user_id): usable_override_values(o, by_id[o.collection_id])["row_size"]
        for o in session.query(CollectionUserOverride).filter(CollectionUserOverride.collection_id.in_(by_id))
    }


def _picks_of(session: Session, row_id: int, user_id: int) -> Query[TrailerPick]:
    """One person's titles in a row, longest held first."""
    return session.query(TrailerPick).filter_by(collection_id=row_id, user_id=user_id).order_by(TrailerPick.id)


def chosen(session: Session) -> dict[Key, tuple[str, int | None]]:
    """Every title somebody holds now, with its name and year."""
    return {(pick.media, pick.tmdb_id): (pick.title, pick.year) for pick in session.query(TrailerPick)}


def _kept_picks(
    session: Session, row: Collection, user: User, leaving: set[Key], dry_run: bool
) -> dict[Key, tuple[str, int | None]]:
    """The titles this person keeps. One leaves once it is in ``leaving``, on their Watchlist, blocked or outside the
    row's limits, or 14 days after it was first offered to them. Longest held first."""
    listed = session.query(WatchlistTitle.media, WatchlistTitle.tmdb_id).filter(
        WatchlistTitle.user_id == user.id, WatchlistTitle.gone_at.is_(None)
    )
    leaving = leaving | {(media, tmdb_id) for media, tmdb_id in listed}
    blocked = blocked_keys(dict(user.prefs or {}))
    limits = limits_of(row)
    if limits.rating_limited:  # one their runs no longer find has no rating on file, so it stays its 14 days
        leaving |= {
            (t.media_type.value, t.tmdb_id)
            for t in pool_of(session, user.id)
            if not rated_enough(t.rating, limits.min_rating or 0)
        }
    expired_before = datetime.now(UTC) - KEEP_FOR
    offered = {
        (o.media, o.tmdb_id): o.offered_at
        for o in session.query(PickOffer)
        .filter(PickOffer.user_id == user.id, PickOffer.channel == CHANNEL)
        .order_by(PickOffer.offered_at)
    }
    kept: dict[Key, tuple[str, int | None]] = {}
    for pick in _picks_of(session, row.id, user.id):
        key = (pick.media, pick.tmdb_id)
        expired = key in offered and offered[key] < expired_before
        unwanted = is_blocked(blocked, pick.tmdb_id, MediaType(pick.media)) or outside_year(pick.year, limits)
        if key in leaving or unwanted or expired:
            if not dry_run:
                session.delete(pick)
            continue
        kept[key] = (pick.title, pick.year)
    session.commit()
    return kept
