"""The read behind a "From your watchlist" row: each person's own Plex watchlist, through Seerr.

The row is for "that thing I saved is here now": the titles on a person's watchlist that are in the library
and that they have not watched. Seerr serves each account's watchlist at ``/user/{id}/watchlist``; a person is
tied to a Seerr account the same way the requests row does it (``requests_row.seerr_identity``), so a
watchlist only ever lands in the private row of the person whose account it is.

Read once per run, only for the people whose row is due, a few at a time. Whether each person's read finished
is recorded, because an empty row removes its collection and a Seerr outage must not look like an empty
watchlist. A plex.tv failure behind Seerr still does: Seerr reports it as an empty watchlist (see
``SeerrClient.user_watchlist``), so that person's row is removed that night and rebuilt on the next good read.
Accepted: it leaks nothing, and Seerr gives no other signal to hold the row on.
"""

from __future__ import annotations

import contextvars
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from loguru import logger

from shortlist.engine.clients.seerr import SeerrClient, _int_or_none
from shortlist.engine.delivery import section_kind
from shortlist.engine.models import MediaType, Pick, RowSpec, SeerrTarget, UserProfile
from shortlist.engine.requests_row import is_watched, seerr_identity, verify_chosen

if TYPE_CHECKING:
    # rows.py imports this module; a runtime import here would close the cycle.
    from shortlist.engine.rows import RowPolicy

_SEERR_MEDIA_TYPES = {"movie": MediaType.MOVIE, "tv": MediaType.SHOW}
# Seerr proxies each read to plex.tv, so a few at a time is plenty and keeps a large roster polite.
_CONCURRENCY = 4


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
        ledger.problems.append(f"Overseerr's users could not be read: {e}")
        logger.warning("watchlist row: Overseerr's users could not be read ({})", e)
        return ledger
    roster, _mismatched = verify_chosen(roster, live)
    seerr_plex, _chosen = seerr_identity(roster, {uid: identity["plex_id"] for uid, identity in live.items()})
    accounts: dict[int, list[int]] = {}
    for uid, plex_id in sorted(seerr_plex.items()):
        if plex_id is not None:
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
                ledger.problems.append(f"A watchlist could not be read: {e}")
                logger.warning("watchlist row: a watchlist read failed ({})", e)
                continue
            ledger.read.add(plex_id)
    return ledger


def _read_viewer(client: SeerrClient, seerr_user_ids: list[int]) -> list[WatchlistTitle]:
    """One person's watchlist across their Seerr accounts, each title once, in Seerr's order."""
    seen: set[tuple[MediaType, int]] = set()
    out: list[WatchlistTitle] = []
    for uid in seerr_user_ids:
        for row in client.user_watchlist(uid):
            media_type = _SEERR_MEDIA_TYPES.get(str(row.get("mediaType") or ""))
            tmdb_id = _int_or_none(row.get("tmdbId"))
            if media_type is None or tmdb_id is None or (media_type, tmdb_id) in seen:
                continue
            seen.add((media_type, tmdb_id))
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
        ``{section.key: picks}`` for every target section.
    """
    ctx, user = policy.ctx, policy.user
    mine = ledger.for_person(user.plex_account_id)
    out: dict[str, list[Pick]] = {}
    for section in targets:
        kind = section_kind(section)
        sec_idx = ctx.section_index.get(section.key, {})
        # The index keeps an Agregarr trailer for a title Plex has nothing else of (#151): on a row of
        # things they saved, that would hand them the trailer as the film.
        trailers = ctx.plex.placeholder_keys(section.key, kind) or frozenset()
        rows: dict[int, dict] = {}
        keep: list[tuple[WatchlistTitle, int]] = []
        for t in (x for x in mine if x.media_type is kind):
            key = sec_idx.get(t.tmdb_id)
            result = "in_row"
            if key is None or key in trailers:
                result = "not_on_plex"
            elif is_watched(policy, t.media_type, t.tmdb_id):
                result = "watched"
            rows[t.tmdb_id] = {
                "tmdb_id": t.tmdb_id,
                "media_type": t.media_type.value,
                "title": t.title,
                "result": result,
            }
            if result == "in_row" and key is not None:
                keep.append((t, key))
        seen = policy.visible([key for _, key in keep]) if keep else None
        if seen is not None:
            for t, key in keep:
                if key not in seen:
                    rows[t.tmdb_id]["result"] = "hidden"
            keep = [(t, key) for t, key in keep if key in seen]
        for t, _key in keep[k:]:
            rows[t.tmdb_id]["result"] = "over_size"
        keep = keep[:k]
        items, _missing = ctx.plex.fetch_items([key for _, key in keep]) if keep else ([], [])
        by_key = {int(getattr(i, "ratingKey", 0)): i for i in items}
        picks: list[Pick] = []
        for t, key in keep:
            item = by_key.get(key)
            if item is None:
                rows[t.tmdb_id]["result"] = "not_on_plex"
                continue
            picks.append(
                Pick(
                    tmdb_id=t.tmdb_id,
                    rating_key=key,
                    title=str(getattr(item, "title", "") or t.title),
                    rank=len(picks) + 1,
                    reason="On your watchlist",
                    media_type=kind,
                    sources=["watchlist"],
                    year=getattr(item, "year", None),
                )
            )
        out[section.key] = picks
        policy.report.trace.setdefault("selection", []).append(
            {
                "row": spec.slug,
                "library": getattr(section, "title", str(section.key)),
                "decision": "watchlist",
                "size": k,
                "delivered": len(picks),
                "candidates": len(rows),
                "pick_order": "watchlist",
                "watchlist": list(rows.values()),
            }
        )
    return out
