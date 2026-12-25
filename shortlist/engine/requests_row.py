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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, NamedTuple

from loguru import logger

from shortlist.engine.clients.arr import ArrError, RadarrClient, SonarrClient, sanitize_tag
from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.seerr import SeerrClient, SeerrError, int_or_none
from shortlist.engine.ledger_rows import is_watched, ledger_picks, record_selection, section_lookup
from shortlist.engine.models import MediaType, Pick, RequestSources, RowSpec, TitleKey, UserProfile
from shortlist.engine.timestamps import parse_iso_utc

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
#: Seerr's ``movie`` / ``tv``, both ways.
SEERR_MEDIA_KIND = {MediaType.MOVIE: "movie", MediaType.SHOW: "tv"}
SEERR_MEDIA_TYPE = {kind: media_type for media_type, kind in SEERR_MEDIA_KIND.items()}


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
    listed: frozenset[int] | None = None  # the accounts Overseerr lists; None until its user list is read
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
            plex_ids = {uid: identity["plex_id"] for uid, identity in live.items()}
            # A Seerr with an admin has at least one user, so an empty list is a broken read.
            listed = frozenset(plex_ids) or None
            ledger.seerr_identity_seen = unverified_identities(people, live)
            people, mismatched = verify_chosen(people, live)
            by_plex = {p.plex_account_id: p for p in people}
            for p in mismatched:
                ledger.problems.append(
                    f"The Overseerr account chosen for {p.display_name} is no longer the same account, so it is "
                    "ignored. On their page, under Overseerr account, pick Automatic, then choose their account "
                    "again (click Change if the list is hidden)."
                )
            seerr_plex, chosen = seerr_identity(people, plex_ids)
            # Only accounts Overseerr still has: a chosen one since deleted keeps crediting its tags, but
            # "linked" would contradict the picker, which says the account is gone.
            ledger.seerr_plex_ids = {pid for uid, pid in seerr_plex.items() if pid is not None and uid in plex_ids}
            rows = seerr_client.requests()
            if not rows and not plex_ids:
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
            _note_failure(ledger, "Overseerr", e, SeerrError)
        else:
            # Only the setup screen reads the server list, so a failure here costs no request.
            try:
                ledger.seerr_servers = _seerr_servers(seerr_client)
            except Exception as e:
                _note_failure(ledger, "Overseerr's Radarr/Sonarr settings", e, SeerrError)

    # Overseerr's request list carries no title, so the names come from the libraries the Arrs just sent.
    names: dict[TitleKey, str] = {}
    for kind, client, pending in arr_reads:
        try:
            tags, items = pending.result()
            seerr_users = _SeerrUsers(seerr_client is not None, listed, seerr_plex, chosen)
            owners, problems = _tag_owners(tags, people, by_plex, seerr_users, sources, patterns)
            tagged, matches, unmatched = _tagged_titles(kind, items, tags, owners, sources)
        except Exception as e:
            # The walk is in here too: a record it cannot read is a source that was not read.
            ledger.complete = False
            ledger.unreadable.add(client.app_name)
            _note_failure(ledger, client.app_name, e, ArrError)
            continue
        names.update(
            (TitleKey(i["tmdbId"], kind), str(i["title"]))
            for i in items
            if isinstance(i.get("tmdbId"), int) and i.get("title")
        )
        ledger.problems.extend(problems + unmatched)
        ledger.tag_matches.extend(matches)
        for title in tagged:
            add(title)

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
            _note_failure(ledger, "Overseerr media dates", e, SeerrError)
        for by_pattern, pattern in tag_only:
            t = by_pattern[pattern]
            rec = media_dates.get((SEERR_MEDIA_KIND[t.media_type], t.tmdb_id))
            if not rec:
                continue
            landed = parse_iso_utc(rec.get("lastSeasonChange")) if t.media_type is MediaType.SHOW else None
            landed = landed or parse_iso_utc(rec.get("mediaAddedAt"))
            if landed:
                by_pattern[pattern] = replace(t, landed_at=landed)

    ledger.titles = sorted(
        (
            t if t.title else replace(t, title=names.get(TitleKey(t.tmdb_id, t.media_type), ""))
            for by_pattern in merged.values()
            for t in by_pattern.values()
        ),
        key=_arrival,
        reverse=True,
    )
    ledger.tag_matches = _merge_tag_matches(ledger.tag_matches)
    return ledger


def _note_failure(ledger: RequestLedger, source: str, error: Exception, expected: type[Exception]) -> None:
    """Record a failed read in ``problems``, which the caller logs.

    Anything but the client's own ``expected`` error type is a bug rather than an outage, so it is also logged
    here with its traceback.
    """
    ledger.problems.append(f"{source} could not be read: {describe_error(error)}")
    if not isinstance(error, expected):
        logger.opt(exception=error).warning("requests row: reading {} failed unexpectedly", source)


def _seerr_servers(client: SeerrClient) -> list[dict]:
    """The Radarr and Sonarr servers Overseerr sends to, and whether each tags who asked."""
    return [
        {
            "kind": kind,
            "name": s.get("name", ""),
            "is4k": bool(s.get("is4k")),
            "tag_requests": bool(s.get("tagRequests")),
        }
        for kind, servers in client.arr_settings().items()
        for s in servers
    ]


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

    Between two Overseerr requests (two seasons of a show, or the standard and 4K copies) the one that is
    ready wins, then the later arrival: a newer request still waiting must not hide the one that landed.
    """
    if "overseerr" in prev.found_in and "overseerr" in t.found_in:
        keep_prev = _readiness(prev) >= _readiness(t)
    else:
        keep_prev = "overseerr" in prev.found_in or ("overseerr" not in t.found_in and not prev.pattern)
    kept, other = (prev, t) if keep_prev else (t, prev)
    return replace(kept, found_in=tuple(dict.fromkeys(kept.found_in + other.found_in)), title=kept.title or other.title)


def _readiness(t: RequestedTitle) -> tuple[bool, datetime]:
    return (t.on_disk and t.seasons_landed, _arrival(t))


def _arrival(t: RequestedTitle) -> datetime:
    """When it landed, for ordering; a title with no date sorts oldest."""
    return t.landed_at or datetime.min.replace(tzinfo=UTC)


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
    requested_by = r.get("requestedBy")
    who: dict = requested_by if isinstance(requested_by, dict) else {}
    uid = who.get("id")
    if uid is None or (exclude_uid and uid == exclude_uid):
        return None
    if r.get("status") not in (_REQ_APPROVED, _REQ_COMPLETED):
        return None
    # A chosen account is the owner's word and beats the account's own Plex link, even when it names nobody.
    plex_id = seerr_plex.get(uid) if uid in chosen else seerr_plex.get(uid) or int_or_none(who.get("plexId"))
    if plex_id not in by_plex:
        return None
    media = r.get("media") if isinstance(r.get("media"), dict) else {}
    tmdb_id = media.get("tmdbId")
    kind = SEERR_MEDIA_TYPE.get(str(r.get("type")))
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


class _TagOwner(NamedTuple):
    """Who one Arr tag stands for."""

    person: UserProfile | None
    source: str  # "overseerr" | "pattern" | "override"
    #: The row patterns it holds for; "" is every row.
    patterns: tuple[str, ...]
    ambiguous: bool = False


class _SeerrUsers(NamedTuple):
    """What is known about Overseerr's accounts when a tag starting with a number is read."""

    connected: bool
    listed: frozenset[int] | None  # None when the user list was not read
    plex: dict[int, int | None]  # ``seerr_identity``'s map: chosen accounts over Overseerr's own plexId
    chosen: dict[int, int | None]

    @property
    def unread(self) -> bool:
        return self.connected and self.listed is None


def _pattern_claimants(
    label: str, patterns: frozenset[str], people: list[UserProfile]
) -> tuple[dict[int, UserProfile], tuple[str, ...]]:
    """Who the rows' own tag patterns render this label for, and which patterns did.

    Every pattern, not the first that fits: ``req-{username}`` and ``req-{name}`` can render one tag for two
    different people, and whichever sorted first would take the other's request.
    """
    claimants: dict[int, UserProfile] = {}
    matched: list[str] = []
    for pattern in sorted(patterns):
        hits = pattern_matches(label, pattern, people)
        if hits:
            matched.append(pattern)
            claimants.update((p.plex_account_id, p) for p in hits)
    return claimants, tuple(matched)


def _tag_owners(
    tags: dict[int, str],
    people: list[UserProfile],
    by_plex: dict[int, UserProfile],
    seerr: _SeerrUsers,
    sources: RequestSources,
    patterns: frozenset[str],
) -> tuple[dict[int, _TagOwner], list[str]]:
    """Resolve each tag of one Arr to a person: ``(tag id -> owner, problems)``; other tags are absent."""
    problems: list[str] = []
    override: dict[str, list[UserProfile]] = {}
    for p in people:
        if p.requested_by_tag:
            override.setdefault(_norm(p.requested_by_tag), []).append(p)
    owner_of: dict[int, _TagOwner] = {}
    warned_seerr = False
    for tag_id, label in tags.items():
        uid = parse_requester_tag(label)
        if (
            seerr.connected
            and uid is not None
            and sources.exclude_seerr_user_id
            and uid == sources.exclude_seerr_user_id
        ):
            # The account Shortlist files its own requests as: its tag rides on every title we added, and
            # its requests are left out of the Overseerr read for the same reason. Before the override
            # check, so a person's `requested_by_tag` naming it can't hand them the owner's titles.
            owner_of[tag_id] = _TagOwner(None, "overseerr", ("",))
            continue
        if _norm(label) in override:
            # Before the Overseerr-format branch: an owner who typed `12-sarah` on a person meant that
            # person, whether or not Overseerr is connected to say who user 12 is, except the Request-as
            # account while Overseerr is connected (above).
            # Two people who typed the same tag: nobody's, the same as an ambiguous pattern match. So is a
            # tag whose number the owner chose on the Users page for someone else: that account's live
            # requests already go to that person, and the tag would split them across two rows.
            holders = override[_norm(label)]
            chosen_for = {p.plex_account_id for p in people if uid and p.seerr_user_id == uid}
            # The same holds for an account Overseerr matched to someone else by plexId.
            matched_plex_id = seerr.plex.get(uid) if uid is not None else None
            auto_matched = by_plex.get(matched_plex_id) if matched_plex_id is not None else None
            ambiguous = (
                len(holders) > 1
                or bool(chosen_for - {holders[0].plex_account_id})
                or (auto_matched is not None and auto_matched.plex_account_id != holders[0].plex_account_id)
            )
            # With the user list unread, the number may be someone else's account and nothing can say so.
            # Only the holder's own chosen account settles it.
            unchecked = uid is not None and seerr.unread and holders[0].seerr_user_id != uid
            person = None if ambiguous or unchecked else holders[0]
            owner_of[tag_id] = _TagOwner(person, "override", ("",), ambiguous)
            continue
        claimants, matched = _pattern_claimants(label, patterns, people)
        only = next(iter(claimants.values())) if len(claimants) == 1 else None
        by_pattern = _TagOwner(only, "pattern", matched, len(claimants) > 1)
        if uid is None:
            if claimants:
                owner_of[tag_id] = by_pattern
            continue
        # The number is a Seerr user id, meaningful only through Seerr's user list — the name after it is
        # whatever the person was called when the tag was made, never a key. A pattern can render the same
        # shape (``{name}`` for "2 Dads"), so both readings are weighed.
        has_account = uid in seerr.chosen or uid in (seerr.listed or ())
        plex_id = seerr.plex.get(uid)
        person = by_plex.get(plex_id) if plex_id is not None else None
        agrees = person is not None and set(claimants) == {person.plex_account_id}
        if claimants and has_account and not agrees:
            owner_of[tag_id] = _TagOwner(None, "overseerr", ("",), True)
        elif claimants and (not seerr.connected or not (has_account or seerr.unread)):
            owner_of[tag_id] = by_pattern
        elif seerr.connected:
            owner_of[tag_id] = _TagOwner(person, "overseerr", ("",))
        elif not warned_seerr:
            problems.append(
                "Overseerr requester tags were found in Radarr/Sonarr, but Overseerr isn't connected, "
                "so they can't be traced to a person"
            )
            warned_seerr = True
    return owner_of, problems


def _tagged_titles(
    kind: MediaType,
    items: list[dict],
    tags: dict[int, str],
    owner_of: dict[int, _TagOwner],
    sources: RequestSources,
) -> tuple[list[RequestedTitle], list[TagMatch], list[str]]:
    """Walk one Arr's library: ``(titles its owned tags prove, items per tag, problems)``."""
    # Compared as the Arr client writes it (`Shortlist.Auto` is stored `shortlist-auto`), not as `_norm` reads
    # the owner's own tags. A setting that sanitises to nothing is never written.
    ours_label = sanitize_tag(sources.shortlist_tag)
    shortlist_tag_ids = {i for i, label in tags.items() if ours_label and sanitize_tag(label) == ours_label}
    titles: list[RequestedTitle] = []
    problems: list[str] = []
    counts: dict[tuple[str, str], int] = {}
    for item in items:
        tmdb_id = item.get("tmdbId")
        tags_on_item = item.get("tags") or []
        # 0 is how an Arr writes "no id".
        if not isinstance(tmdb_id, int) or not tmdb_id:
            if any(t in owner_of for t in tags_on_item):
                problems.append(
                    f"{item.get('title', '?')} carries a requester tag but has no TMDB id, "
                    "so it can't be matched to Plex"
                )
            continue
        item_tags = [t for t in tags_on_item if t in owner_of]
        # Shortlist's own additions carry its tag and usually the owner's requester tag too; only an
        # Overseerr tag proves the person asked, an own-pattern match on such an item is the owner's.
        ours = bool(shortlist_tag_ids & set(tags_on_item))
        for tag_id in item_tags:
            person, source, row_patterns, _ = owner_of[tag_id]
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
                titles.append(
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
    matches = [
        TagMatch(
            label=tags[tag_id],
            source=owner.source,
            plex_account_id=owner.person.plex_account_id if owner.person else None,
            titles=counts.get((tags[tag_id], owner.source), 0),
            ambiguous=owner.ambiguous,
        )
        for tag_id, owner in owner_of.items()
    ]
    return titles, matches, problems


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
        keep.sort(key=lambda tk: _arrival(tk[0]), reverse=True)
        picks = ledger_picks(policy, kind, keep, rows, k, reason=lambda t: _reason(t, now), source="requests")
        out[section.key] = picks
        _name_from_tmdb(policy, kind, rows)
        record_selection(
            policy,
            spec,
            section,
            decision="requests",
            size=k,
            delivered=len(picks),
            candidates=len(rows),
            pick_order="newest",
            # The setting behind a `too_old` verdict, as it was on the night — the row may be edited later.
            requests_window_days=spec.requests_window_days,
            requests=list(rows.values()),
        )
    return out


def _name_from_tmdb(policy: RowPolicy, kind: MediaType, rows: dict[int, dict]) -> None:
    """Name the trace rows that neither an Arr nor Plex could. A failed lookup leaves the name empty."""
    for tmdb_id, row in rows.items():
        if row["title"]:
            continue
        try:
            data = policy.ctx.tmdb.details(tmdb_id, kind)
        except Exception as e:
            logger.warning("requests row: no name for TMDB id {} ({})", tmdb_id, type(e).__name__)
            continue
        row["title"] = str(data.get("title") or data.get("name") or "")


def _reason(t: RequestedTitle, now: datetime) -> str:
    """The line under a pick, dated in the server's timezone (the container's ``TZ``)."""
    if t.requested_at is None:
        return "You asked for this"
    asked = t.requested_at.astimezone()
    year = f" {asked.year}" if asked.year != now.astimezone().year else ""
    return f"You asked for this on {asked:%-d %b}{year}"


def _stamp(d: datetime | None) -> str | None:
    return d.isoformat() if d else None
