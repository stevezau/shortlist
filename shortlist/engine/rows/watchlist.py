"""The read behind a "From your watchlist" row: each person's own Plex watchlist, from plex.tv, else Seerr.

A list plex.tv shows the owner is used as read (``overlay_plex_watchlists``). Everyone else is read through Seerr,
as below. An empty plex.tv read says nothing (a hidden list looks empty), so it never changes what Seerr said.

The row is for "that thing I saved is here now": the titles on a person's watchlist that are in the library
and that they have not watched. Seerr serves each account's watchlist at ``/user/{id}/watchlist``; a person is
tied to a Seerr account the same way the requests row does it (``rows.requested.seerr_identity``), so a
watchlist only ever lands in the private row of the person whose account it is.

Read once per run, only for the people whose row is due, a few at a time. Whether each person's read finished
is recorded, because an empty row removes its collection and a Seerr outage must not look like an empty
watchlist. A plex.tv failure behind Seerr is harder: Seerr reports it as an empty watchlist (see
``SeerrClient.user_watchlist``). When it hits everyone at once, ``distrust_an_all_empty_read`` catches it. When
it hits one person, their row is removed that night and rebuilt on the next good read; Seerr gives no signal to
hold it on, and it leaks nothing.
"""

from __future__ import annotations

import contextvars
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_watchlist import FAILED, PlexWatchlistClient
from shortlist.engine.clients.seerr import SEERR_MEDIA_TYPE, SeerrClient, int_or_none
from shortlist.engine.models import MediaType, Pick, RowSpec, SeerrTarget, TitleKey, UserProfile, UserType
from shortlist.engine.rows.ledger import is_watched, ledger_picks, record_selection, section_lookup
from shortlist.engine.rows.requested import seerr_identity, verify_chosen

if TYPE_CHECKING:
    # rows/personal.py imports this module and row_pools; a type-only import keeps this module off that chain.
    from shortlist.engine.rows.pools import RowPolicy

# Seerr proxies each read to plex.tv, so a few at a time is plenty and keeps a large roster polite.
_CONCURRENCY = 4
# How many people who had a watchlist row must all read empty, with nobody reading anything, before it is taken
# for plex.tv failing behind Seerr. One person emptying their own watchlist must still remove their row.
_OUTAGE_HOLDERS = 2


@dataclass(frozen=True)
class WatchlistTitle:
    """One title on one person's watchlist."""

    tmdb_id: int
    media_type: MediaType
    title: str = ""


@dataclass
class WatchlistLedger:
    """Every due person's watchlist, read once, plus which reads finished."""

    #: Plex account id -> their watchlist, in the order Seerr served it.
    titles: dict[int, list[WatchlistTitle]] = field(default_factory=dict)
    #: Plex account ids whose read finished. A person absent here reads as incomplete.
    read: set[int] = field(default_factory=set)
    problems: list[str] = field(default_factory=list)

    def for_person(self, plex_account_id: int) -> list[WatchlistTitle]:
        return self.titles.get(plex_account_id, [])

    def complete_for(self, plex_account_id: int) -> bool:
        """Whether Seerr answered for this person's whole watchlist, so an empty one is believed.

        Seerr answers "empty" for a failed plex.tv read too, so this cannot tell that from a real empty list.
        """
        return plex_account_id in self.read


def collect_watchlists(
    target: SeerrTarget,
    roster: list[UserProfile],
    viewers: list[UserProfile],
    *,
    seerr: SeerrClient | None = None,
) -> WatchlistLedger:
    """Read each viewer's watchlist from Seerr and return the ledger. Never raises.

    A read that fails leaves that viewer out of ``read``, which is what stops their row being removed on
    the strength of a read that did not happen. A viewer with no Seerr account has a complete, empty read.

    Args:
        target: The Seerr instance to read.
        roster: Everyone who could own a Seerr account: an account two people claim belongs to neither.
        viewers: The people to read a watchlist for.
        seerr: Injectable client; built from ``target`` when None.

    Returns:
        The ledger.
    """
    ledger = WatchlistLedger()
    client = seerr or SeerrClient(target)
    try:
        live = client.user_identities()
    except Exception as e:
        ledger.problems.append(f"Overseerr's users could not be read: {describe_error(e)}")
        logger.warning("watchlist row: Overseerr's users could not be read ({})", describe_error(e))
        return ledger
    roster, _mismatched = verify_chosen(roster, live)
    seerr_plex, _chosen = seerr_identity(roster, {uid: identity["plex_id"] for uid, identity in live.items()})
    accounts: dict[int, list[int]] = {}
    for uid, plex_id in sorted(seerr_plex.items()):
        if plex_id is None:
            continue
        # Seerr reads a watchlist with the Plex token the account signed in with, so it is always that Plex
        # account's watchlist, whoever the owner chose the account for. A local account serves its own.
        signed_in_as = live.get(uid, {}).get("plex_id")
        if signed_in_as is not None and signed_in_as != plex_id:
            logger.info("watchlist row: Overseerr account {} is read for the Plex account it signed in with", uid)
            plex_id = signed_in_as
        accounts.setdefault(plex_id, []).append(uid)

    with ThreadPoolExecutor(max_workers=_CONCURRENCY, thread_name_prefix="watchlist-row") as pool:
        # Each submit runs in a copy of this thread's context, or loguru's `contextualize` run key is lost
        # on the pool threads' retry warnings.
        reads = [
            (
                viewer.plex_account_id,
                pool.submit(
                    contextvars.copy_context().run, _read_viewer, client, accounts.get(viewer.plex_account_id, [])
                ),
            )
            for viewer in viewers
        ]
        for plex_id, future in reads:
            try:
                ledger.titles[plex_id] = future.result()
            except Exception as e:
                ledger.problems.append(f"A watchlist could not be read: {describe_error(e)}")
                logger.warning("watchlist row: a watchlist read failed ({})", describe_error(e))
                continue
            ledger.read.add(plex_id)
    return ledger


def overlay_plex_watchlists(ledger: WatchlistLedger, client: PlexWatchlistClient, viewers: list[UserProfile]) -> None:
    """Put each viewer's plex.tv watchlist over what Seerr said, where plex.tv showed any titles.

    A read that might be missing titles is used but never marks the person complete, so it removes no row.
    Nor does a failed one, whatever Seerr said: a person with no Seerr account reads as complete and empty there.

    Args:
        ledger: This run's reads, changed in place.
        client: The plex.tv reader. It never raises.
        viewers: The people to read.
    """
    reads = client.read((viewer.plex_account_id, viewer.user_type is UserType.OWNER) for viewer in viewers)
    for account, read in reads.items():
        if read.why == FAILED:
            ledger.read.discard(account)
        if not read.titles:
            continue
        ledger.titles[account] = [WatchlistTitle(t.tmdb_id, t.media_type, t.title) for t in read.titles]
        if read.complete:
            ledger.read.add(account)
        else:
            ledger.read.discard(account)


def distrust_an_all_empty_read(ledger: WatchlistLedger, holders: set[int]) -> bool:
    """Mark every read incomplete when everyone's watchlist came back empty and two or more of them had a row.

    Seerr answers a failed plex.tv read with an empty watchlist, so one plex.tv blip during the read would
    otherwise remove every watchlist row on the server. Several people emptying their watchlists on the same
    night, with nobody else's holding anything, is not a real night. Then no row is removed, and each stays as
    it was until a read returns something.

    Args:
        ledger: This run's reads, changed in place when it is distrusted.
        holders: Plex account ids of the people whose watchlist row was delivered on the last run.

    Returns:
        Whether the reads were distrusted.
    """
    if len(holders & ledger.read) < _OUTAGE_HOLDERS or any(ledger.titles.get(p) for p in ledger.read):
        return False
    ledger.read.clear()
    problem = "Every watchlist came back empty, so plex.tv is taken to be failing behind Overseerr; no row is removed"
    ledger.problems.append(problem)
    logger.warning("watchlist row: {}", problem)
    return True


def _read_viewer(client: SeerrClient, seerr_user_ids: list[int]) -> list[WatchlistTitle]:
    """One person's watchlist across their Seerr accounts, each title once, in Seerr's order."""
    seen: set[TitleKey] = set()
    out: list[WatchlistTitle] = []
    for uid in seerr_user_ids:
        for row in client.user_watchlist(uid):
            media_type = SEERR_MEDIA_TYPE.get(str(row.get("mediaType") or ""))
            tmdb_id = int_or_none(row.get("tmdbId"))
            if media_type is None or tmdb_id is None or (tmdb_id, media_type) in seen:
                continue
            seen.add(TitleKey(tmdb_id, media_type))
            out.append(WatchlistTitle(tmdb_id=tmdb_id, media_type=media_type, title=str(row.get("title") or "")))
    return out


def build_watchlist_picks(
    policy: RowPolicy, spec: RowSpec, targets: list, k: int, ledger: WatchlistLedger
) -> dict[str, list[Pick]]:
    """This person's watchlist titles that are on Plex, unwatched and visible to them, in Seerr's order.

    No pool, no curator, no padding: the row is what they saved that is here now, or nothing. Every title
    on their watchlist is written to the trace with the reason it is or isn't in the row.

    Args:
        policy: The person's row policy: their watched breakdown, visibility check and the run context.
        spec: The watchlist row being built.
        targets: The Plex library sections this row is delivered into.
        k: The row size.
        ledger: Every watchlist read this run.

    Returns:
        ``{str(section.key): picks}`` for every target section.
    """
    user = policy.user
    mine = ledger.for_person(user.plex_account_id)
    out: dict[str, list[Pick]] = {}
    for section in targets:
        kind, sec_idx, trailers = section_lookup(policy, section)
        rows: dict[int, dict] = {}
        keep: list[tuple[WatchlistTitle, int]] = []
        for t in (x for x in mine if x.media_type is kind):
            key = sec_idx.get(t.tmdb_id)
            if key is None or key in trailers:
                result = "not_on_plex"
            elif is_watched(policy, t.media_type, t.tmdb_id):
                result = "watched"
            else:
                result = "in_row"
                keep.append((t, key))
            rows[t.tmdb_id] = {
                "tmdb_id": t.tmdb_id,
                "media_type": t.media_type.value,
                "title": t.title,
                "result": result,
            }
        picks = ledger_picks(policy, kind, keep, rows, k, reason=lambda _t: "On your watchlist", source="watchlist")
        out[str(section.key)] = picks
        record_selection(
            policy,
            spec,
            section,
            decision="watchlist",
            size=k,
            delivered=len(picks),
            candidates=len(rows),
            pick_order="watchlist",
            watchlist=list(rows.values()),
        )
    return out
