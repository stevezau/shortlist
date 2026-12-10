"""Who asked for what: the read behind a "Your requests" row (issue #127).

Two sources, merged so a title counts once per person and row. Overseerr's request list covers requests that
are still there; Radarr/Sonarr requester tags (``<seerrUserId>-<username>``, written by Seerr's
"Tag Requests" and never removed when the request is deleted — fixture ``radarr_request_tags.json``)
cover the ones an owner tidied away. A person is identified by Plex account ID, or by an Overseerr
account the owner chose for them by hand (``UserProfile.seerr_user_id``, for a local account, a managed
profile, or a person who asks as one account and watches as another): an Overseerr tag resolves through
Overseerr's user list, an own-pattern tag through the roster, and a tag that fits nobody or two people
is reported, never guessed — a wrong guess puts one person's
requests in another person's private row.
"""

from __future__ import annotations

import contextvars
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Protocol

from loguru import logger

from shortlist.engine.clients.arr import RadarrClient, SonarrClient
from shortlist.engine.clients.seerr import SeerrClient, _int_or_none
from shortlist.engine.delivery import section_kind
from shortlist.engine.models import MediaType, Pick, RequestSources, RowSpec, UserProfile

if TYPE_CHECKING:
    # rows.py imports this module; a runtime import here would close the cycle.
    from shortlist.engine.rows import RowPolicy

# The name may be empty: Seerr's MediaRequestSubscriber.sanitizeDisplayName strips every character outside
# [a-z0-9-], so an account whose name has no Latin letters is tagged just `12-`.
REQUESTER_TAG = re.compile(r"^(\d+)\s?-")
# Seerr's enums: MediaRequestStatus and MediaStatus (server/constants/media.ts).
_REQ_APPROVED, _REQ_COMPLETED = 2, 5
_MEDIA_AVAILABLE = 5
# Radarr/Sonarr lower-case a tag and turn spaces into dashes, so "Sarah Jones" is stored "sarah-jones".
_TAG_CHARSET = re.compile(r"[^a-z0-9-]")
_SEERR_MEDIA_KIND = {MediaType.MOVIE: "movie", MediaType.SHOW: "tv"}


@dataclass(frozen=True)
class RequestedTitle:
    """One title one person asked for, with when it was asked for and when it arrived."""

    tmdb_id: int
    media_type: MediaType
    plex_account_id: int
    requested_at: datetime | None
    landed_at: datetime | None
    on_disk: bool
    seasons_landed: bool
    found_in: tuple[str, ...]
    title: str = ""
    #: The own-pattern that matched its tag; empty for Overseerr and override matches. A tag that
    #: several patterns render for this one person gives one copy per pattern, one for each such row.
    pattern: str = ""


@dataclass(frozen=True)
class TagMatch:
    """How one requester tag resolved, for the owner to check the mapping.

    ``titles`` counts every item carrying the tag, including ones that yielded nothing because the
    tag was ambiguous or the item is Shortlist's own.
    """

    label: str
    source: str  # "overseerr" | "pattern" | "override"
    plex_account_id: int | None
    titles: int
    ambiguous: bool


@dataclass
class RequestLedger:
    """Every configured source read once, plus what went wrong doing it."""

    titles: list[RequestedTitle]
    complete: bool
    problems: list[str] = field(default_factory=list)
    tag_matches: list[TagMatch] = field(default_factory=list)
    seerr_requests: int = 0
    seerr_requesters: int = 0
    seerr_linked: int = 0
    seerr_servers: list[dict] = field(default_factory=list)
    #: Every Plex account id an Overseerr account is linked to — how "linked" is told apart from
    #: "has asked for something": a person with an account and no requests is still linked.
    seerr_plex_ids: set[int] = field(default_factory=set)
    #: App names ("Overseerr", "Radarr", "Sonarr") whose read FAILED — the same events that flip
    #: ``complete``. Advice and degradations land in ``problems`` only, so a setup screen can say
    #: "unreachable" about a source that is down and nothing else.
    unreadable: set[str] = field(default_factory=set)
    #: Overseerr user id -> identity, for chosen accounts that had none stored. The server records these
    #: after the run (trust on first use).
    seerr_identity_seen: dict[int, dict] = field(default_factory=dict)

    def for_person(self, plex_account_id: int) -> list[RequestedTitle]:
        """The titles one person asked for, newest arrival first."""
        return [t for t in self.titles if t.plex_account_id == plex_account_id]


def parse_requester_tag(label: str) -> int | None:
    """The Seerr user id in an Overseerr-format requester tag (``12-sarah``), else None."""
    m = REQUESTER_TAG.match(label.strip())
    return int(m.group(1)) if m else None


def _norm(label: str) -> str:
    return _TAG_CHARSET.sub("", label.strip().lower().replace(" ", "-").replace("_", "-"))


def pattern_matches(label: str, pattern: str, people: list[UserProfile]) -> list[UserProfile]:
    """Every person whose ``{username}``/``{name}`` rendering of ``pattern`` is this tag.

    Case-insensitive, and spaces read as dashes, because that is how the Arr stores a tag. A pattern
    with no placeholder renders the same for everyone, so it can name nobody.
    """
    if "{username}" not in pattern and "{name}" not in pattern:
        return []
    want = _norm(label)
    out = []
    for p in people:
        rendered = pattern.replace("{username}", p.username).replace("{name}", p.display_name)
        if _norm(rendered) == want:
            out.append(p)
    return out


def parse_iso_utc(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Every source stamps UTC; a bare timestamp would make the ledger's sort raise on comparison.
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def seerr_identity(
    people: list[UserProfile], read: dict[int, int | None]
) -> tuple[dict[int, int | None], dict[int, int | None]]:
    """Resolve Overseerr user ids to Plex account ids; the one place a requester becomes a person.

    Args:
        people: The roster.
        read: Overseerr user id -> ``plexId`` as Overseerr reports it (empty when it could not be read).

    Returns:
        ``(seerr_plex, chosen)``: ``chosen`` holds the accounts the owner picked per person, and
        ``seerr_plex`` is ``read`` overlaid by ``chosen``, so a chosen account beats ``plexId``.
    """
    # An account two people claim maps to nobody: the database forbids that, but a wrong guess here
    # would put one person's requests in another's row.
    chosen: dict[int, int | None] = {}
    for p in people:
        if p.seerr_user_id:
            chosen[p.seerr_user_id] = None if p.seerr_user_id in chosen else p.plex_account_id
    return {**read, **chosen}, chosen


def verify_chosen(people: list[UserProfile], live: dict[int, dict]) -> tuple[list[UserProfile], list[UserProfile]]:
    """Drop the choice of an Overseerr account that is no longer the account that was chosen.

    A chosen account is remembered by ``createdAt`` and ``plexId``. If Overseerr was reset and gave the id
    to someone else, either differs, and crediting that id's requests would land them in the wrong person's
    private row. So the mismatch reads as "not chosen". A choice with no stored identity, or one Overseerr
    no longer lists, is left as it is.

    Args:
        people: The roster.
        live: Overseerr user id -> ``{"created_at", "plex_id"}`` as Overseerr reports it now.

    Returns:
        ``(people, mismatched)``: the roster with each mismatch's ``seerr_user_id`` set to 0 (copies; the
        input is not changed), and the original profiles of the people whose choice was dropped.
    """
    verified: list[UserProfile] = []
    mismatched: list[UserProfile] = []
    for p in people:
        stored, now = p.seerr_identity, live.get(p.seerr_user_id)
        if p.seerr_user_id and stored is not None and now is not None and not _same_account(stored, now):
            mismatched.append(p)
            verified.append(replace(p, seerr_user_id=0))
        else:
            verified.append(p)
    return verified, mismatched


def _same_account(stored: dict, live: dict) -> bool:
    if stored.get("created_at") != live.get("created_at"):
        return False
    return stored.get("plex_id") is None or stored.get("plex_id") == live.get("plex_id")


def unverified_identities(people: list[UserProfile], live: dict[int, dict]) -> dict[int, dict]:
    """Overseerr user id -> identity, for each chosen account with none stored that Overseerr lists."""
    return {
        p.seerr_user_id: live[p.seerr_user_id]
        for p in people
        if p.seerr_user_id and p.seerr_identity is None and p.seerr_user_id in live
    }


def collect_requests(
    sources: RequestSources,
    people: list[UserProfile],
    *,
    seerr: SeerrClient | None = None,
    radarr: RadarrClient | None = None,
    sonarr: SonarrClient | None = None,
    patterns: frozenset[str] = frozenset(),
) -> RequestLedger:
    """Read every configured source once and return the ledger.

    Never raises: a source that fails is recorded in ``problems`` and flips ``complete`` to False,
    which is what stops any row being REMOVED on the strength of a read that did not happen.

    Args:
        sources: Where to read; a source that is None is skipped.
        people: The roster; a request is only ever attributed to one of these, by Plex account ID.
        seerr: Injectable Overseerr client; built from ``sources.overseerr`` when None.
        radarr: Injectable Radarr client; built from ``sources.radarr`` when None.
        sonarr: Injectable Sonarr client; built from ``sources.sonarr`` when None.
        patterns: Every distinct own-tag pattern across the requests rows (``req-{username}``).

    Returns:
        The ledger, titles sorted newest arrival first.
    """
    ledger = RequestLedger(titles=[], complete=True)
    by_plex = {p.plex_account_id: p for p in people}
    seerr_plex, chosen = seerr_identity(people, {})
    seerr_client = seerr or (SeerrClient(sources.overseerr) if sources.overseerr else None)
    # (media, tmdb id, person) -> pattern -> title. Pattern "" holds in every requests row the person
    # has; any other only in the rows using that pattern.
    merged: dict[tuple[MediaType, int, int], dict[str, RequestedTitle]] = {}

    def add(t: RequestedTitle) -> None:
        by_pattern = merged.setdefault((t.media_type, t.tmdb_id, t.plex_account_id), {})
        if "" in by_pattern or not t.pattern:
            # Proof for every row absorbs the copies scoped to one pattern.
            for prev in [by_pattern.pop(p) for p in list(by_pattern)]:
                t = _merge_titles(prev, t)
            by_pattern[""] = t
        else:
            prev = by_pattern.get(t.pattern)
            by_pattern[t.pattern] = t if prev is None else _merge_titles(prev, t)

    arr_clients = [
        (kind, client)
        for kind, client in (
            (MediaType.MOVIE, radarr or (RadarrClient(sources.radarr) if sources.radarr else None)),
            (MediaType.SHOW, sonarr or (SonarrClient(sources.sonarr) if sources.sonarr else None)),
        )
        if client is not None
    ]
    # Each Arr library is one whole-library dump its server takes seconds to build (live: 5.3s to first
    # byte for 10,211 movies, 4.1s for 4,992 series), and the three apps are independent servers. So both
    # Arr reads start now and run beside the Overseerr read below: the wall time is the slowest read, not
    # the sum of all three. Their results are still APPLIED in the old order — Overseerr, Radarr, Sonarr —
    # because an Overseerr-format tag resolves through Overseerr's user list, and merge ties and the
    # order of `problems` must not depend on which server answered first.
    pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="requests-row")
    # Each submit runs in a copy of this thread's context, or loguru's `contextualize` run key is lost
    # on the pool threads' retry warnings.
    arr_reads = [
        (kind, client, pool.submit(contextvars.copy_context().run, _read_arr, kind, client))
        for kind, client in arr_clients
    ]
    pool.shutdown(wait=False)  # takes no more work; each read submitted above still runs to its end

    if seerr_client is not None:
        try:
            live = seerr_client.user_identities()
            read = {uid: identity["plex_id"] for uid, identity in live.items()}
            ledger.seerr_identity_seen = unverified_identities(people, live)
            people, mismatched = verify_chosen(people, live)
            by_plex = {p.plex_account_id: p for p in people}
            for p in mismatched:
                ledger.problems.append(
                    f"The Overseerr account chosen for {p.display_name} is no longer the same account, so it is "
                    "ignored. On their page, under Overseerr account, pick Automatic, then choose their account "
                    "again (click Change if the list is hidden)."
                )
            seerr_plex, chosen = seerr_identity(people, read)
            # Only accounts Overseerr still has: a chosen one since deleted keeps crediting its tags, but
            # "linked" would contradict the picker, which says the account is gone.
            ledger.seerr_plex_ids = {pid for uid, pid in seerr_plex.items() if pid is not None and uid in read}
            rows = seerr_client.requests()
            ledger.seerr_servers = [
                {
                    "kind": kind,
                    "name": s.get("name", ""),
                    "is4k": bool(s.get("is4k")),
                    "tag_requests": bool(s.get("tagRequests")),
                }
                for kind, servers in seerr_client.arr_settings().items()
                for s in servers
            ]
            if not rows and not read:
                # A Seerr with an admin has at least one user, so this shape is a broken read.
                ledger.complete = False
                ledger.unreadable.add("Overseerr")
                ledger.problems.append("Overseerr answered with no users and no requests, so the read counts as failed")
            ledger.seerr_requests = len(rows)
            requesters = {r.get("requestedBy", {}).get("id") for r in rows if isinstance(r.get("requestedBy"), dict)}
            ledger.seerr_requesters = len(requesters)
            ledger.seerr_linked = len({u for u in requesters if seerr_plex.get(u) in by_plex})
            for r in rows:
                t = seerr_request_title(r, seerr_plex, chosen, by_plex, sources.exclude_seerr_user_id)
                if t is not None:
                    add(t)
        except Exception as e:
            ledger.complete = False
            ledger.unreadable.add("Overseerr")
            ledger.problems.append(f"Overseerr could not be read: {e}")
            logger.warning("requests row: Overseerr read failed ({})", e)

    for kind, client, read in arr_reads:
        try:
            tags, items = read.result()
        except Exception as e:
            ledger.complete = False
            ledger.unreadable.add(client.app_name)
            ledger.problems.append(f"{client.app_name} could not be read: {e}")
            logger.warning("requests row: {} read failed ({})", client.app_name, e)
            continue
        _add_tagged(
            ledger, kind, items, tags, people, by_plex, seerr_plex, seerr_client is not None, sources, patterns, add
        )

    # A title found only by tag has no request to date it from. Seerr's media table knows when Plex
    # got it (and, for a show, when the latest season did), which is the arrival the person saw;
    # the Arr's own date is the fallback, and for Sonarr that is the day the series was ADDED, not
    # when anything landed. The table is one paged walk, so it is read only when a title needs it.
    tag_only = [
        (by_pattern, pattern)
        for by_pattern in merged.values()
        for pattern, t in by_pattern.items()
        if "overseerr" not in t.found_in
    ]
    if tag_only and seerr_client is not None:
        media_dates: dict[tuple[str, int], dict] = {}
        try:
            media_dates = seerr_client.media_dates()
        except Exception as e:
            ledger.problems.append(f"Overseerr media dates could not be read: {e}")
            logger.warning("requests row: Overseerr media dates failed ({})", e)
        for by_pattern, pattern in tag_only:
            t = by_pattern[pattern]
            rec = media_dates.get((_SEERR_MEDIA_KIND[t.media_type], t.tmdb_id))
            if not rec:
                continue
            landed = parse_iso_utc(rec.get("lastSeasonChange")) if t.media_type is MediaType.SHOW else None
            landed = landed or parse_iso_utc(rec.get("mediaAddedAt"))
            if landed:
                by_pattern[pattern] = replace(t, landed_at=landed)

    ledger.titles = sorted(
        (t for by_pattern in merged.values() for t in by_pattern.values()),
        key=lambda t: t.landed_at or datetime(1, 1, 1, tzinfo=UTC),
        reverse=True,
    )
    ledger.tag_matches = _merge_tag_matches(ledger.tag_matches)
    return ledger


def _read_arr(kind: MediaType, client: RadarrClient | SonarrClient) -> tuple[dict[int, str], list[dict]]:
    """One Arr's tags and its whole library, read off the calling thread by `collect_requests`."""
    tags = client.tags()
    items = client.movies() if kind is MediaType.MOVIE else client.series()
    return tags, items


def _merge_titles(prev: RequestedTitle, t: RequestedTitle) -> RequestedTitle:
    """One title one person asked for, found twice: keep the better-proven copy, union where it was found.

    The Overseerr request carries the dates the person saw; a tag only proves they asked. The request
    side wins its ``pattern`` too (empty): Overseerr proof holds in every row for the person, whatever
    tag pattern that row uses. Between two tags, the override's empty pattern wins for the same reason.
    """
    if "overseerr" in prev.found_in or ("overseerr" not in t.found_in and not prev.pattern):
        return replace(prev, found_in=tuple(dict.fromkeys(prev.found_in + t.found_in)), title=prev.title or t.title)
    return replace(t, found_in=tuple(dict.fromkeys(t.found_in + prev.found_in)), title=t.title or prev.title)


def _merge_tag_matches(matches: list[TagMatch]) -> list[TagMatch]:
    """One entry per (label, source): Radarr and Sonarr each report the tag, and the owner wants one line.

    A tag resolves to the same person in both arrs (same label, same roster), so only the counts differ.
    First-seen order is kept.
    """
    by_key: dict[tuple[str, str], TagMatch] = {}
    for m in matches:
        key = (m.label, m.source)
        seen = by_key.get(key)
        by_key[key] = (
            m if seen is None else replace(seen, titles=seen.titles + m.titles, ambiguous=seen.ambiguous or m.ambiguous)
        )
    return list(by_key.values())


def seerr_request_title(
    r: dict,
    seerr_plex: dict[int, int | None],
    chosen: dict[int, int | None],
    by_plex: dict[int, UserProfile],
    exclude_uid: int,
) -> RequestedTitle | None:
    who = r.get("requestedBy") if isinstance(r.get("requestedBy"), dict) else {}
    uid = who.get("id")
    if uid is None or (exclude_uid and uid == exclude_uid):
        return None
    if r.get("status") not in (_REQ_APPROVED, _REQ_COMPLETED):
        return None
    # A chosen account is the owner's word and beats the account's own Plex link, even when it names nobody.
    plex_id = seerr_plex.get(uid) if uid in chosen else seerr_plex.get(uid) or _int_or_none(who.get("plexId"))
    if plex_id not in by_plex:
        return None
    media = r.get("media") if isinstance(r.get("media"), dict) else {}
    tmdb_id = media.get("tmdbId")
    kind = MediaType.MOVIE if r.get("type") == "movie" else MediaType.SHOW if r.get("type") == "tv" else None
    if not isinstance(tmdb_id, int) or kind is None:
        return None
    # A 4K request is fulfilled by the 4K copy: Seerr tracks the two libraries separately.
    status = media.get("status4k" if r.get("is4k") else "status")
    on_disk = status == _MEDIA_AVAILABLE or (kind is MediaType.SHOW and r.get("status") == _REQ_COMPLETED)
    seasons = r.get("seasons") if isinstance(r.get("seasons"), list) else []
    seasons_landed = (
        kind is MediaType.MOVIE
        or r.get("status") == _REQ_COMPLETED
        or (bool(seasons) and all(s.get("status") == _REQ_COMPLETED for s in seasons))
    )
    landed = None
    if kind is MediaType.SHOW:
        done = [parse_iso_utc(s.get("updatedAt")) for s in seasons if s.get("status") == _REQ_COMPLETED]
        landed = max((d for d in done if d), default=None) or parse_iso_utc(media.get("lastSeasonChange"))
    landed = landed or parse_iso_utc(media.get("mediaAddedAt"))
    return RequestedTitle(
        tmdb_id=tmdb_id,
        media_type=kind,
        plex_account_id=int(plex_id),
        requested_at=parse_iso_utc(r.get("createdAt")),
        landed_at=landed,
        on_disk=bool(on_disk),
        seasons_landed=bool(seasons_landed),
        found_in=("overseerr",),
    )


def _add_tagged(
    ledger: RequestLedger,
    kind: MediaType,
    items: list[dict],
    tags: dict[int, str],
    people: list[UserProfile],
    by_plex: dict[int, UserProfile],
    seerr_plex: dict[int, int | None],
    seerr_connected: bool,
    sources: RequestSources,
    patterns: frozenset[str],
    add: Callable[[RequestedTitle], None],
) -> None:
    shortlist_tag_ids = {
        i for i, label in tags.items() if sources.shortlist_tag and _norm(label) == _norm(sources.shortlist_tag)
    }
    override: dict[str, list[UserProfile]] = {}
    for p in people:
        if p.requested_by_tag:
            override.setdefault(_norm(p.requested_by_tag), []).append(p)
    counts: dict[tuple[str, str], int] = {}
    # tag id -> (person, source, the row patterns it holds for — "" is every row, ambiguous)
    owner_of: dict[int, tuple[UserProfile | None, str, tuple[str, ...], bool]] = {}
    warned_seerr = False
    for tag_id, label in tags.items():
        uid = parse_requester_tag(label)
        if (
            seerr_connected
            and uid is not None
            and sources.exclude_seerr_user_id
            and uid == sources.exclude_seerr_user_id
        ):
            # The account Shortlist files its own requests as: its tag rides on every title we added, and
            # its requests are left out of the Overseerr read for the same reason. Before the override
            # check, so a person's `requested_by_tag` naming it can't hand them the owner's titles.
            owner_of[tag_id] = (None, "overseerr", ("",), False)
            continue
        if _norm(label) in override:
            # Before the Overseerr-format branch: an owner who typed `12-sarah` on a person meant that
            # person, whether or not Overseerr is connected to say who user 12 is, except the Request-as
            # account while Overseerr is connected (above).
            # Two people who typed the same tag: nobody's, the same as an ambiguous pattern match. So is a
            # tag whose number the owner chose on the Users page for someone else: that account's live
            # requests already go to that person, and the tag would split them across two rows.
            claimants = override[_norm(label)]
            chosen_for = {p.plex_account_id for p in people if uid and p.seerr_user_id == uid}
            # The same holds for an account Overseerr matched to someone else by plexId.
            matched_plex_id = seerr_plex.get(uid) if uid is not None else None
            auto_matched = by_plex.get(matched_plex_id) if matched_plex_id is not None else None
            ambiguous = (
                len(claimants) > 1
                or bool(chosen_for - {claimants[0].plex_account_id})
                or (auto_matched is not None and auto_matched.plex_account_id != claimants[0].plex_account_id)
            )
            owner_of[tag_id] = (None if ambiguous else claimants[0], "override", ("",), ambiguous)
            continue
        if uid is not None:
            # The number is a Seerr user id, meaningful only through Seerr's user list — the name
            # after it is whatever the person was called when the tag was made, never a key.
            if not seerr_connected:
                if not warned_seerr:
                    ledger.problems.append(
                        "Overseerr requester tags were found in Radarr/Sonarr, but Overseerr isn't connected, "
                        "so they can't be traced to a person"
                    )
                    warned_seerr = True
                continue
            plex_id = seerr_plex.get(uid)
            owner_of[tag_id] = (by_plex.get(plex_id), "overseerr", ("",), False)
            continue
        # Every pattern, not the first that fits: `req-{username}` and `req-{name}` can render one tag
        # for two different people, and whichever sorted first would take the other's request.
        claimants: dict[int, UserProfile] = {}
        matched: list[str] = []
        for pattern in sorted(patterns):
            hits = pattern_matches(label, pattern, people)
            if hits:
                matched.append(pattern)
                claimants.update((p.plex_account_id, p) for p in hits)
        if matched:
            only = next(iter(claimants.values())) if len(claimants) == 1 else None
            owner_of[tag_id] = (only, "pattern", tuple(matched), len(claimants) > 1)
    for item in items:
        tmdb_id = item.get("tmdbId")
        if not isinstance(tmdb_id, int):
            if any(t in owner_of for t in item.get("tags", [])):
                ledger.problems.append(
                    f"{item.get('title', '?')} carries a requester tag but has no TMDB id, "
                    "so it can't be matched to Plex"
                )
            continue
        item_tags = [t for t in item.get("tags", []) if t in owner_of]
        # Shortlist's own additions carry its tag and usually the owner's requester tag too; only an
        # Overseerr tag proves the person asked, an own-pattern match on such an item is the owner's.
        ours = bool(shortlist_tag_ids & set(item.get("tags", [])))
        for tag_id in item_tags:
            person, source, row_patterns, _ambiguous = owner_of[tag_id]
            counts[(tags[tag_id], source)] = counts.get((tags[tag_id], source), 0) + 1
            if person is None or (ours and source != "overseerr"):
                continue
            if kind is MediaType.MOVIE:
                on_disk = bool(item.get("hasFile"))
                landed = parse_iso_utc((item.get("movieFile") or {}).get("dateAdded"))
            else:
                on_disk = int((item.get("statistics") or {}).get("episodeFileCount") or 0) > 0
                landed = parse_iso_utc(item.get("added"))
            for pattern in row_patterns:
                add(
                    RequestedTitle(
                        tmdb_id=tmdb_id,
                        media_type=kind,
                        plex_account_id=person.plex_account_id,
                        requested_at=parse_iso_utc(item.get("added")),
                        landed_at=landed if on_disk else None,
                        on_disk=on_disk,
                        seasons_landed=True,
                        found_in=("tag",),
                        title=str(item.get("title") or ""),
                        pattern=pattern,
                    )
                )
    for tag_id, (person, source, _patterns, ambiguous) in owner_of.items():
        ledger.tag_matches.append(
            TagMatch(
                label=tags[tag_id],
                source=source,
                plex_account_id=person.plex_account_id if person else None,
                titles=counts.get((tags[tag_id], source), 0),
                ambiguous=ambiguous,
            )
        )


def build_requests_picks(
    policy: RowPolicy, spec: RowSpec, targets: list, k: int, ledger: RequestLedger, *, now: datetime
) -> dict[str, list[Pick]]:
    """This person's requested titles that are on Plex, unwatched, visible to them and recent — newest first.

    No pool, no curator, no padding: the row is exactly what they asked for, or nothing. Every title
    the ledger holds for them is written to the trace with the reason it is or isn't in the row.

    Args:
        policy: The person's row policy — their watched breakdown, visibility check and the run context.
        spec: The requests row being built; its window and own-tag pattern decide what qualifies.
        targets: The Plex library sections this row is delivered into.
        k: The row size.
        ledger: Every request read this run, for everyone.
        now: The moment the window is measured from.

    Returns:
        ``{section.key: picks}`` for every target section, ranked newest arrival first.
    """
    user = policy.user
    mine = [t for t in ledger.for_person(user.plex_account_id) if t.pattern in ("", spec.requests_tag_pattern)]
    cutoff = now - timedelta(days=spec.requests_window_days) if spec.requests_window_days > 0 else None
    out: dict[str, list[Pick]] = {}
    for section in targets:
        kind, sec_idx, trailers = section_lookup(policy, section)
        # One trace row per title, keyed by tmdb_id: `mine` holds a title once (a second copy carries
        # another row's pattern), and a section holds one media type, so the key is unique within a section.
        rows: dict[int, dict] = {}
        keep: list[tuple[RequestedTitle, int]] = []
        for t in (x for x in mine if x.media_type is kind):
            key = sec_idx.get(t.tmdb_id)
            result = "in_row"
            # The library index comes first on purpose: a completed request whose media Seerr has
            # since deleted still reads on_disk=True, and only Plex knows whether the title is here.
            if key is None or key in trailers or not t.on_disk:
                result = "not_on_plex"
            elif not t.seasons_landed:
                result = "season_not_landed"
            elif is_watched(policy, t.media_type, t.tmdb_id):
                result = "watched"
            elif cutoff and t.landed_at and t.landed_at < cutoff:
                result = "too_old"
            rows[t.tmdb_id] = {
                "tmdb_id": t.tmdb_id,
                "media_type": t.media_type.value,
                "title": t.title,
                "asked_at": _stamp(t.requested_at),
                "landed_at": _stamp(t.landed_at),
                "found_in": list(t.found_in),
                "result": result,
            }
            if result == "in_row":
                keep.append((t, key))
        keep.sort(key=lambda tk: tk[0].landed_at or datetime(1, 1, 1, tzinfo=UTC), reverse=True)
        picks = ledger_picks(policy, kind, keep, rows, k, reason=_reason, source="requests")
        out[section.key] = picks
        policy.report.trace.setdefault("selection", []).append(
            {
                "row": spec.slug,
                "library": getattr(section, "title", str(section.key)),
                "decision": "requests",
                "size": k,
                "delivered": len(picks),
                "candidates": len(rows),
                "pick_order": "newest",
                # The setting behind a `too_old` verdict, as it was on the night — the row may be edited later.
                "requests_window_days": spec.requests_window_days,
                "requests": list(rows.values()),
            }
        )
    return out


class LedgerTitle(Protocol):
    """A title a ledger row holds for one person: a request, or a watchlist entry."""

    @property
    def tmdb_id(self) -> int: ...

    @property
    def title(self) -> str: ...


def section_lookup(policy: RowPolicy, section: Any) -> tuple[MediaType, dict[int, int], frozenset[int]]:
    """A library section's media type, its tmdb_id -> rating key index, and its Agregarr trailer keys.

    The index keeps an Agregarr trailer for a title Plex has nothing else of (#151). On a row of things a person
    asked for or saved, that would hand them the trailer as the film, so callers treat a trailer key as absent.
    """
    ctx = policy.ctx
    kind = section_kind(section)
    return kind, ctx.section_index.get(section.key, {}), ctx.plex.placeholder_keys(section.key, kind) or frozenset()


def ledger_picks[T: LedgerTitle](
    policy: RowPolicy,
    kind: MediaType,
    keep: list[tuple[T, int]],
    rows: dict[int, dict],
    k: int,
    *,
    reason: Callable[[T], str],
    source: str,
) -> list[Pick]:
    """The picks a ledger row delivers into one section, from its eligible titles in row order.

    Drops what this person can't see, cuts to the row size and fetches the rest from Plex. Each dropped title's
    trace row in ``rows`` (keyed by tmdb_id) is marked ``hidden``, ``over_size`` or ``not_on_plex``.

    Args:
        policy: The person's row policy: its visibility check and the run context.
        kind: The section's media type.
        keep: ``(title, rating key)`` for every eligible title, already in row order.
        rows: The section's trace rows, updated in place.
        k: The row size.
        reason: The line a pick shows under its title.
        source: The pick's source label.

    Returns:
        The picks, ranked from 1.
    """
    seen = policy.visible([key for _, key in keep]) if keep else None
    if seen is not None:
        for t, key in keep:
            if key not in seen:
                rows[t.tmdb_id]["result"] = "hidden"
        keep = [(t, key) for t, key in keep if key in seen]
    for t, _key in keep[k:]:
        rows[t.tmdb_id]["result"] = "over_size"
    keep = keep[:k]
    items, _missing = policy.ctx.plex.fetch_items([key for _, key in keep]) if keep else ([], [])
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
                reason=reason(t),
                media_type=kind,
                sources=[source],
                year=getattr(item, "year", None),
            )
        )
    return picks


def is_watched(policy: RowPolicy, media_type: MediaType, tmdb_id: int) -> bool:
    """Whether this person has watched the title: a movie once, a show to its last episode."""
    if media_type is MediaType.MOVIE:
        return tmdb_id in policy.watched_movies
    viewed, total = policy.watched_shows.get(tmdb_id, (0, None))
    # `total > 0`: a show Plex holds zero episodes of is not finished — `0 >= 0` would drop it as watched.
    return total is not None and total > 0 and viewed >= total


def _reason(t: RequestedTitle) -> str:
    return f"You asked for this on {t.requested_at:%-d %b}" if t.requested_at else "You asked for this"


def _stamp(d: datetime | None) -> str | None:
    return d.isoformat() if d else None
