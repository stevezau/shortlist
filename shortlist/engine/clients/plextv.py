"""plex.tv client (raw httpx) — the share-filter and Home-user surfaces plexapi doesn't cover.

plex.tv quirks encoded here (all live-verified in Phase 0, 2026-07-12):
- Share filters are attributes of ``<User>`` in ``GET /api/users``; ``PUT /api/users/{id}``
  persists them verbatim.
- Writes are ADAPTIVELY throttled (plex-safety rule 6): fire at a floor pace (default 0 = as fast
  as plex.tv accepts), and on a 429 grow the spacing (to >=1s, then x2, capped 30s), easing back
  toward the floor on each clean write.
- A Home-user switch token gets 401 on the PMS; it must be exchanged for the server-scoped
  ``accessToken`` via ``GET /api/v2/resources`` as the switched user.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field, replace

import httpx
from loguru import logger

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.guids import parse_tmdb_guid
from shortlist.engine.clients.http_retry import redact
from shortlist.engine.clients.plex_guard import ContentsOnlyRefused
from shortlist.engine.models import MediaType, UserType

PLEXTV = "https://plex.tv"
DISCOVER = "https://discover.provider.plex.tv"
#: Keys per Discover request, and the page size asked for. Discover answers 20 titles a page unless
#: `X-Plex-Container-Size` asks for more, and 100 is the most it allows: 101 answers HTTP 400 (measured 2026-12-14).
_DISCOVER_CHUNK = 100
CLIENT_ID = "shortlist"
#: A watch.plex.tv path segment.
_SLUG = re.compile(r"[a-z0-9-]+")


class FilterWriteRefused(RuntimeError):
    """plex.tv permanently refused a share-filter write (HTTP 422).

    Distinct from transient errors (429, 5xx, network): a 422 means plex.tv will NEVER accept this
    write for this account in its current state (e.g. accounts with parental restriction profiles).
    The pipeline catches this separately so it doesn't block promotion for every other user (#14).
    """


@dataclass(frozen=True)
class MailContact:
    """Where one account's mail goes. ``rated`` is True when their share is limited by age rating."""

    address: str
    rated: bool = False


@dataclass(frozen=True)
class PlexTvUser:
    """One row from plex.tv /api/users (shared or Home user)."""

    id: int
    username: str
    user_type: UserType
    home: bool
    restricted: bool
    protected: bool
    avatar_url: str = ""
    filters: dict[str, str] = field(default_factory=dict)
    # The parental preset applied to a MANAGED account: "little_kid" | "older_kid" | "teen", or "" for
    # none. Only `/api/home/users` reports it — `/api/users` says `restricted="1"` for every managed
    # account and cannot tell the two apart, which is the whole of issue #20.
    #
    # It decides whether a share-filter write is even possible. Plex's own documentation: "For Managed
    # users, the restriction profile must be set to None if you wish to edit Rating and Label
    # restrictions on the library types."
    # (support.plex.tv/articles/204232573-restricting-the-shares/). Live-confirmed on a real server
    # 2026-07-29: a `little_kid` account 422s the write AND sees 0 collections of any kind, so skipping
    # it is both necessary and harmless; a profile-less managed account is an ordinary user that has
    # simply never been given its excludes.
    restriction_profile: str = ""
    # Whether this server is shared with them. `/api/users` lists every friend of the account, including one who was
    # given another of the owner's servers, or none. An invite not accepted yet counts: the owner sent it.
    on_server: bool = False


def can_have_rows(user: PlexTvUser, *, profile_known: bool) -> bool:
    """Whether a row could reach this account: it is on the server, and Plex accepts a share filter for it.

    Args:
        user: The account as plex.tv lists it.
        profile_known: `PlexTvClient.home_profile_known` for it. A child's account whose profile could not be read
            counts as having one.
    """
    return user.on_server and not (user.restricted and (user.restriction_profile or not profile_known))


@dataclass(frozen=True)
class DiscoverState:
    """One title's entry from Plex Discover, with the account's own watch state.

    A film carries `viewCount` (0 when unwatched); a show carries `viewedLeafCount` and `leafCount` and no
    `viewCount` (`tests/fixtures/plex_discover_user_state.json`).
    """

    kind: str  # "movie" | "show"
    tmdb_ids: frozenset[int]
    view_count: int = 0
    viewed_leaf_count: int = 0
    leaf_count: int = 0


# plex.tv statuses worth a second attempt on an idempotent write. 429 is handled separately above,
# because it also has to slow the pace down rather than just wait.
_RETRYABLE_SERVER_STATUS = frozenset({500, 502, 503, 504})
#: How many 5xx retries one filter write gets. Deliberately far shorter than the connect-error
#: ladder: the privacy phase writes a filter for EVERY account, so any per-account wait is paid ~46
#: times over on a bad night, and after the first hard failure the run cannot promote regardless.
_SERVER_5XX_TRIES = 2

#: Attempts one filter write gets in all, whatever failed on each.
_PUT_ATTEMPTS = 6
#: Seconds `current_user` reuses the last list read. plex.tv returns every account each time, and a new
#: person's first row writes to all of them while it holds the Plex write lock.
CURRENT_USERS_REUSE_S = 5.0


class PlexTvClient:
    """Thin plex.tv API client for the surfaces plexapi doesn't cover well."""

    # Adaptive write throttle (rule 6): plex.tv is shared infra, but a fixed 1/s is needlessly slow on
    # a healthy server. Instead fire at the FLOOR pace, and only slow down when plex.tv actually pushes
    # back — a 429 grows the spacing (to at least _SLOW_TO, then exponentially, capped at _MAX_PACE),
    # and clean writes decay it back toward the floor. Fast in the common case, self-limiting under load.
    _SLOW_TO = 1.0  # the first 429 jumps the pace to at least this (the old conservative rate)
    _MAX_PACE = 30.0  # never space writes further apart than this, even after repeated 429s

    # `list_users()` gets a longer ladder than every other read (DEFAULT_ATTEMPTS = 3, ~3s of waiting).
    # It is the one read whose failure aborts the WHOLE run — the pipeline cannot promise a filter
    # covers a row it can't enumerate the audience for, so it writes nothing and promotes nothing,
    # server-wide. Three seconds is not enough to survive a container that starts before its network
    # does: a user's first run died on `ConnectError: [Errno -3] Temporary failure in name resolution`
    # and the identical manual re-run seconds later succeeded. Six attempts spans ~30s of backoff,
    # which covers a DNS/link that is merely late rather than absent.
    _ROSTER_ATTEMPTS = 6
    # `current_user()`: about 7s of backoff. One failure blocks promotion for the whole server, so it rides out a
    # blip; an outage costs it again for every account the pass still has to write, so no longer than that.
    _CURRENT_USER_ATTEMPTS = 4
    # Its own timeout for the same reason: the read takes 1 to 2s with 51 accounts, and a plex.tv that hangs would
    # otherwise cost two minutes per account.
    _CURRENT_USER_TIMEOUT_S = 10.0

    def __init__(
        self,
        token: str,
        machine_id: str,
        *,
        min_write_interval: float = 0.0,
        # plex.tv is shared infra outside our control, no closer than the other read APIs — the
        # shared ceiling gives it the same tolerance.
        timeout: float = http_retry.DEFAULT_TIMEOUT_S,
    ):
        self._token = token
        self._machine_id = machine_id
        self._floor = max(0.0, min_write_interval)  # fastest allowed spacing between writes
        self._pace = self._floor  # current adaptive spacing; grows on 429, decays on success
        # Cleared for the client's life once a re-sent filter write also timed out: each costs a whole timeout.
        self._resend_timeouts = True
        self._timeout = timeout
        self._last_write = 0.0
        # Cached `/api/home/users` lookup — profiles do not change during a run, and `list_users()` is
        # called several times (privacy sync, the read-back verification, uninstall's per-user restore).
        # Without this, every one of those paid a second plex.tv GET for a value most never read.
        self._home_profiles: dict[int, str] | None = None
        # The last list read by anyone: when, and each account not written since.
        self._last_read: tuple[float, dict[int, PlexTvUser]] = (0.0, {})
        # Run before every share-filter write; `EngineContext` wires it to record that a flush is now owed.
        self.before_filter_write: Callable[[], None] = lambda: None
        self._filter_writes_refused = False

    def _slow_down(self) -> None:
        """A 429 means we're going too fast — widen the spacing for the writes that follow."""
        self._pace = min(self._MAX_PACE, max(self._SLOW_TO, self._pace * 2))

    def _speed_up(self) -> None:
        """A clean write means there's headroom — ease the spacing back toward the floor."""
        if self._pace > self._floor:
            self._pace = max(self._floor, self._pace / 2)

    def _headers(self, token: str | None = None, json: bool = False) -> dict[str, str]:
        h = {"X-Plex-Token": token or self._token, "X-Plex-Client-Identifier": CLIENT_ID}
        if json:
            h["Accept"] = "application/json"
        return h

    def _throttle(self) -> None:
        # Space writes by the CURRENT adaptive pace (0 when healthy). Surfacing the wait makes
        # "why did the sync take W seconds" answerable from the log.
        self._last_write = http_retry.throttle(
            self._last_write,
            self._pace,
            on_wait=lambda w: logger.debug("plex.tv throttle: waiting {:.2f}s before next write", w),
        )

    def list_users(self) -> list[PlexTvUser]:
        """All shared + Home users with their share filters (the owner is not in this list).

        A rate-limited or timed-out READ that raised would abort the privacy sync, and the accounts
        we hadn't reached yet would keep seeing rows that aren't theirs until some later run got
        luckier (rule 6) — so it retries transient failures (429, 5xx, timeouts) on the extended
        `_ROSTER_ATTEMPTS` ladder rather than the default three.
        """
        read_at = time.monotonic()
        users = self._read_users(self._ROSTER_ATTEMPTS, self._timeout)
        # Fold in the one field `/api/users` does not carry. Best-effort: a failure here leaves every
        # profile blank, which reads as "no preset" — so the caller ATTEMPTS the write and plex.tv gets
        # the final say (a 422 is already handled). Failing the whole roster read over an enrichment
        # would be far worse than trying a write that might be refused.
        users = self._with_profiles(users, self.home_restriction_profiles())
        # Every read replaces the last one, so `current_user` can never answer from a list older than the roster
        # its caller planned from.
        self._last_read = (read_at, {user.id: user for user in users})
        return users

    def current_user(self, plex_account_id: int) -> PlexTvUser | None:
        """One account as plex.tv holds it now, or None when plex.tv does not list it.

        Read just before a filter write, so the write starts from the owner's latest edit and not from a
        roster read minutes earlier. No single-account read is known, so this fetches the whole list, unless
        the last list read is under `CURRENT_USERS_REUSE_S` old. An account written since that read, or
        missing from it, is always read again. It reuses the restriction profiles the run already read.
        Raises when plex.tv cannot be read.

        Callers hold the run's write lock, or are the only thread using this client: a read that started before
        another thread's write would put that account's old filter back into the list.
        """
        read_at, unwritten = self._last_read
        if plex_account_id not in unwritten or time.monotonic() - read_at > CURRENT_USERS_REUSE_S:
            read_at = time.monotonic()
            users = self._read_users(self._CURRENT_USER_ATTEMPTS, min(self._timeout, self._CURRENT_USER_TIMEOUT_S))
            users = self._with_profiles(users, self._home_profiles or {})
            unwritten = {user.id: user for user in users}
            self._last_read = (read_at, unwritten)
        return unwritten.get(plex_account_id)

    @staticmethod
    def _with_profiles(users: list[PlexTvUser], profiles: dict[int, str]) -> list[PlexTvUser]:
        return [replace(u, restriction_profile=profiles.get(u.id, "")) for u in users] if profiles else users

    def _read_users(self, attempts: int, timeout: float) -> list[PlexTvUser]:
        r = http_retry.get(
            f"{PLEXTV}/api/users",
            attempts=attempts,
            headers=self._headers(),
            timeout=timeout,
        )
        r.raise_for_status()
        users = []
        for el in ET.fromstring(r.text):
            if el.tag != "User":
                # Only `<User>` children are accounts. Without this, any other element plex.tv adds to
                # the container (a `<Server>` block, an error node) becomes a user with `id=0` and no
                # filters — and callers that compare their own roster against this list would read that
                # as "everybody left the share" (rule 11: assume nothing about the response shape).
                continue
            home = el.get("home") == "1"
            restricted = el.get("restricted") == "1"
            users.append(
                PlexTvUser(
                    id=int(el.get("id", "0")),
                    username=el.get("username") or el.get("title") or "",
                    user_type=UserType.MANAGED if restricted else UserType.SHARED,
                    home=home,
                    restricted=restricted,
                    protected=el.get("protected") == "1",
                    avatar_url=el.get("thumb") or "",
                    filters={
                        f: el.get(f) or ""
                        for f in ("filterAll", "filterMovies", "filterTelevision", "filterMusic", "filterPhotos")
                    },
                    on_server=any(share.get("machineIdentifier") == self._machine_id for share in el.iter("Server")),
                )
            )
        return users

    def mail_contacts(self, *, attempts: int = _ROSTER_ATTEMPTS) -> dict[int, MailContact]:
        """Every account plex.tv lists, by account id (the owner is not among them), with "" for one with no
        address, so its age limit is still known. A managed account counts as limited when its Home profile is set
        or could not be read. Read when a message is about to go and never kept: callers must not store or log these.

        Args:
            attempts: How often to ask when plex.tv is failing. A page someone is waiting on asks once.

        Raises:
            httpx.HTTPStatusError: On a non-2xx answer, after the shared retry ladder.
        """
        r = http_retry.get(f"{PLEXTV}/api/users", attempts=attempts, headers=self._headers(), timeout=self._timeout)
        r.raise_for_status()
        accounts = {int(el.get("id", "0")): el for el in ET.fromstring(r.text) if el.tag == "User"}
        managed = {account for account, el in accounts.items() if el.get("restricted") == "1"}
        few = min(attempts, http_retry.DEFAULT_ATTEMPTS)
        profiles = self.home_restriction_profiles(attempts=few) if managed else {}
        limited = {account for account in managed if profiles.get(account, "unknown")}
        return {
            account: MailContact(
                (el.get("email") or "").strip(),
                rated=account in limited
                or any("contentRating" in (el.get(f) or "") for f in ("filterMovies", "filterTelevision")),
            )
            for account, el in accounts.items()
        }

    def discover_slug(self, tmdb_id: int, media_type: MediaType) -> str | None:
        """The watch.plex.tv slug of a title no library need hold, or None when Discover does not know it.

        Raises:
            httpx.HTTPStatusError: On a non-2xx answer, after the shared retry ladder.
        """
        r = http_retry.get(
            f"{DISCOVER}/library/metadata/matches",
            params={"type": "1" if media_type is MediaType.MOVIE else "2", "guid": f"tmdb://{tmdb_id}"},
            headers=self._headers(json=True),
            timeout=self._timeout,
        )
        if r.status_code == 404:
            return None
        r.raise_for_status()
        found = r.json().get("MediaContainer", {}).get("Metadata") or []
        slug = str(found[0].get("slug") or "") if found else ""
        return slug if _SLUG.fullmatch(slug) else None

    def home_restriction_profiles(self, *, attempts: int = http_retry.DEFAULT_ATTEMPTS) -> dict[int, str]:
        """``{plex_account_id: restrictionProfile}`` for every Plex Home account, "" when none is set.

        `/api/users` reports `restricted="1"` for EVERY managed account and offers nothing to tell a
        parental-controlled one from a plain one — so Shortlist skipped both, and a managed user with no
        age restriction never got the `label!=` excludes that hide other people's rows (issue #20).

        `/api/home/users` carries `restrictionProfile` ("little_kid" | "older_kid" | "teen", empty or absent
        for none), which is exactly that distinction. It matters because Plex will not accept label
        restrictions at all while a preset is applied — "For Managed users, the restriction profile must
        be set to None if you wish to edit Rating and Label restrictions on the library types"
        (support.plex.tv/articles/204232573-restricting-the-shares/).

        Returns {} on any failure, which the caller treats as "no presets known".
        """
        if self._home_profiles is not None:
            return self._home_profiles  # profiles do not change mid-run; one read per client
        profiles: dict[int, str] = {}
        try:
            r = http_retry.get(
                f"{PLEXTV}/api/home/users", attempts=attempts, headers=self._headers(), timeout=self._timeout
            )
            r.raise_for_status()
            # Parsing is INSIDE the try: outside it, a single non-numeric id raises out
            # of `list_users()` — which the pipeline reads as "could not read the plex.tv user list" and
            # writes no filters for anyone, promoting nothing, for the whole server. The exact opposite
            # of the best-effort behaviour this method promises (rule 11: assume nothing about a shape).
            for el in ET.fromstring(r.text):
                if el.tag != "User" or not el.get("id"):
                    continue
                try:
                    profiles[int(el.get("id", "0"))] = el.get("restrictionProfile") or ""
                except (TypeError, ValueError):
                    logger.debug("skipping a Home user with a non-numeric id: {!r}", el.get("id"))
        except Exception as e:
            logger.warning("could not read Plex Home restriction profiles ({}) — assuming none", type(e).__name__)
            return {}
        self._home_profiles = profiles
        return profiles

    def home_profile_known(self, plex_account_id: int) -> bool:
        """Do we actually know THIS account's parental profile?

        Without this, "this account has no parental profile" and "we could not find out" are the same
        value — an empty string — and a caller deciding whether a 422 is expected cannot tell them
        apart. That matters for a PERMANENT failure: this is the v1 XML surface, and if it ever goes
        away every profiled account would 422, be treated as an unknown failure, and block promotion
        for the whole server every night. Which is exactly the shape of #14.

        Answered PER ACCOUNT, not once for the whole read, because a 200 is not the same as a
        complete answer. `/api/home/users` can return an empty `<MediaContainer>` or a roster that omits
        somebody, and a global "the read succeeded" flag would then read a profiled child as having NO
        profile: their 422 would look unexpected and block promotion for every user on the server. An
        account the roster never mentioned is unknown, whatever the HTTP status was.

        False until a read succeeds, and failures are deliberately not cached, so a blip recovers
        within the same run.
        """
        return self._home_profiles is not None and plex_account_id in self._home_profiles

    def get_user(self, plex_account_id: int) -> PlexTvUser:
        for user in self.list_users():
            if user.id == plex_account_id:
                return user
        raise LookupError(f"plex.tv account {plex_account_id} not found in users list")

    def shared_server_tokens(self) -> dict[int, str]:
        """``{plex_account_id: server-scoped accessToken}`` for every user this server is shared with.

        plex.tv mints a per-user ``accessToken`` for each shared invite (``GET
        /api/servers/{machine_id}/shared_servers``). Passed to the PMS as that user's ``X-Plex-Token``
        it reads the library AS them — including their ``viewCount``/``viewedLeafCount`` and their
        MARKS, which the playback-history API never returns (live-verified 2026-07-24: a Guest
        mark-as-watched absent from 11,476 history rows was present via this token). This is how
        Shortlist sees "already watched" for shared users without mounting the PMS database.

        The owner is NOT in this list (they own the server, not shared to it) — read the owner's own
        state with the admin token. Home users ARE included, so this one call covers the whole shared
        roster; only a non-shared managed sub-account needs the switch path (`home_user_server_token`).

        The returned tokens are live per-user credentials (plex-safety rule 9): kept in memory for the
        run, never logged, never persisted.
        """
        r = http_retry.get(
            f"{PLEXTV}/api/servers/{self._machine_id}/shared_servers", headers=self._headers(), timeout=self._timeout
        )
        r.raise_for_status()
        tokens: dict[int, str] = {}
        for ss in ET.fromstring(r.text).iter("SharedServer"):
            account_id, access_token = ss.get("userID"), ss.get("accessToken")
            if account_id and access_token:
                tokens[int(account_id)] = access_token
        return tokens

    def discover_user_state(self, hex_keys: list[str]) -> dict[str, DiscoverState]:
        """The token holder's watch state for titles, keyed by their Plex Discover ratingKey.

        Discover holds an account-wide watch state that a server's own items lack when they are an Agregarr
        trailer. Only the server owner's token works: a share's server token gets HTTP 401 (measured
        2026-12-12, see `tests/fixtures/README.md`), so this is asked of the owner alone.

        The URL carries the keys and the token rides in a header, so neither is ever logged here.

        Args:
            hex_keys: Discover ratingKeys, the last segment of an item's `plex://movie/<hex>` guid.

        Returns:
            One entry per key Discover answered; a key it does not know is absent.

        Raises:
            httpx.HTTPStatusError: On a non-2xx answer, after the shared retry ladder.
        """
        states: dict[str, DiscoverState] = {}
        for start in range(0, len(hex_keys), _DISCOVER_CHUNK):
            for item in self._discover_pages(hex_keys[start : start + _DISCOVER_CHUNK]):
                parsed = (parse_tmdb_guid(guid.get("id", "")) for guid in item.get("Guid", []))
                tmdb_ids = frozenset(tmdb_id for tmdb_id in parsed if tmdb_id is not None)
                states[item["ratingKey"]] = DiscoverState(
                    kind=item.get("type", ""),
                    tmdb_ids=tmdb_ids,
                    view_count=item.get("viewCount", 0),
                    viewed_leaf_count=item.get("viewedLeafCount", 0),
                    leaf_count=item.get("leafCount", 0),
                )
        return states

    def _discover_pages(self, keys: list[str]) -> list[dict]:
        """Every Metadata item Discover returns for `keys`, following its pages until `totalSize` is read."""
        items: list[dict] = []
        while True:
            r = http_retry.get(
                f"{DISCOVER}/library/metadata/{','.join(keys)}",
                params={"includeUserState": "1"},
                headers={
                    **self._headers(json=True),
                    "X-Plex-Container-Start": str(len(items)),
                    "X-Plex-Container-Size": str(_DISCOVER_CHUNK),
                },
                timeout=self._timeout,
            )
            r.raise_for_status()
            container = r.json().get("MediaContainer", {})
            page = container.get("Metadata", [])
            items.extend(page)
            if not page or len(items) >= min(container.get("totalSize", 0), len(keys)):
                return items

    def refuse_filter_writes(self) -> None:
        """For a contents-only refresh, which may never change who sees what."""
        self._filter_writes_refused = True

    def update_user_filters(self, plex_account_id: int, fields: dict[str, str]) -> None:
        """PUT only the given filter fields (never rebuilds), adaptively throttled with 429 backoff.

        Fires at the current pace (0 when healthy). A 429 widens the pace via ``_slow_down`` and
        retries — the next ``_throttle`` at the loop top enforces the new, larger spacing, so repeated
        429s back off exponentially. A clean write eases the pace back toward the floor.

        A timeout is re-sent once: ``fields`` is the whole merged value, so a second PUT converges whether or
        not the first was stored. Once a re-send has timed out too, this client stops re-sending.

        Raises:
            FilterWriteRefused: plex.tv answered 422.
            RuntimeError: Any other refusal, or every attempt failed.
            httpx.TimeoutException: No answer in time. The write may or may not have been stored.
        """
        if self._filter_writes_refused:
            logger.error("contents-only refresh: refused a share-filter write for account {}", plex_account_id)
            raise ContentsOnlyRefused("a contents-only refresh may not write a share filter")
        # Before the first attempt, not after a clean one: a write that raised may still have been stored.
        self.before_filter_write()
        self._last_read[1].pop(plex_account_id, None)
        url = f"{PLEXTV}/api/users/{plex_account_id}"
        net_backoff = 2.0
        # What the LAST attempt actually failed with — reported if every attempt is exhausted, so the
        # final error names its real cause instead of always blaming throttling (a repeated connect
        # failure reported as "still throttling" sends the operator to the wrong diagnosis on
        # the most privacy-sensitive write path).
        last_failure = "no attempt was made"
        server_tries = 0
        resent = False
        for attempt in range(_PUT_ATTEMPTS):
            last = attempt == _PUT_ATTEMPTS - 1
            self._throttle()
            try:
                r = httpx.put(url, params=fields, headers=self._headers(), timeout=self._timeout)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as e:
                # The request provably never reached plex.tv, so re-sending the SAME pre-merged filter
                # is safe (it's a full-value PUT, not a delta — rule 3's merge already happened).
                logger.warning("plex.tv unreachable on filter write (attempt {}): {}", attempt + 1, type(e).__name__)
                last_failure = f"plex.tv was unreachable ({type(e).__name__})"
                if last:
                    break
                time.sleep(net_backoff)
                net_backoff = http_retry.jittered(min(net_backoff * 2, 30.0))
                continue
            except httpx.TimeoutException:
                # Sent, not answered: it may have been stored. No sleep, the timeout was the wait.
                if resent:
                    self._resend_timeouts = False
                if resent or last or not self._resend_timeouts:
                    raise
                resent = True
                logger.warning(
                    "plex.tv did not answer the filter write for account {} in time; sending it once more",
                    plex_account_id,
                )
                continue
            if r.status_code in (200, 201):
                logger.debug("PUT {} {} -> {}", url, sorted(fields), r.status_code)
                self._speed_up()
                return
            if r.status_code == 429:
                self._slow_down()
                logger.warning(
                    "plex.tv 429 on filter write (attempt {}); slowing to {:.1f}s/write", attempt + 1, self._pace
                )
                last_failure = "plex.tv is rate-limiting filter writes (HTTP 429)"
                continue  # the loop-top _throttle now waits the new, larger pace before retrying
            if r.status_code in _RETRYABLE_SERVER_STATUS and server_tries < _SERVER_5XX_TRIES:
                # A 5xx is plex.tv having a moment, not a verdict on the request — and this PUT is
                # SAFE to repeat: it carries the full pre-merged filter value, not a delta (rule 3's
                # merge already happened upstream), so re-sending it either applies the same value or
                # re-applies it as a no-op. Losing the write instead is a privacy problem, not just a
                # missing feature: the `label!=shortlist_*` exclusion is what hides one person's row
                # from everyone else (rule 1), so a dropped filter write leaves a row unhidden until
                # the next run.
                #
                # Its OWN short ladder, not the connect-error one. Sharing that gave 5xx six attempts
                # and ~90s per account — and the privacy phase walks every account in the audience, so
                # one plex.tv outage cost ~69 minutes of uninterruptible waiting on a run that could
                # no longer promote anything anyway. Two waits (2s, 4s) cover a blip; a real outage is
                # not going to clear inside a minute.
                server_tries += 1
                detail = redact(" ".join((r.text or "").split()))[:300]
                last_failure = f"plex.tv returned HTTP {r.status_code}{f': {detail}' if detail else ''}"
                if last:
                    break
                logger.warning(
                    "plex.tv HTTP {} on filter write (try {} of {}); retrying in {:.0f}s",
                    r.status_code,
                    server_tries,
                    _SERVER_5XX_TRIES,
                    net_backoff,
                )
                time.sleep(net_backoff)
                net_backoff = http_retry.jittered(min(net_backoff * 2, 30.0))
                continue
            # Carry plex.tv's own words. "HTTP 400" alone leaves the operator guessing which of
            # their accounts plex.tv won't accept a filter for, and why (issue #1). The body is
            # short XML/JSON; truncate it and redact in case it ever echoes the token back.
            detail = redact(" ".join((r.text or "").split()))[:300]
            msg = (
                f"plex.tv rejected the share-filter update for account {plex_account_id}: "
                f"HTTP {r.status_code}{f': {detail}' if detail else ''}"
            )
            if r.status_code == 422:
                raise FilterWriteRefused(msg)
            raise RuntimeError(msg)
        raise RuntimeError(
            f"plex.tv filter update for {plex_account_id} failed after {attempt + 1} attempts: {last_failure}"
        )

    def home_users(self) -> list[dict]:
        r = http_retry.get(f"{PLEXTV}/api/v2/home/users", headers=self._headers(json=True), timeout=self._timeout)
        r.raise_for_status()
        data = r.json()
        return data["users"]

    def home_user_server_token(self, plex_account_id: int) -> str:
        """Mint a server-scoped access token for a (non-PIN) Home user — lets us read the server
        as that user (their Home, their watch history) when they have no shared-server token of their own.

        Switch to the Home user, then exchange the plex.tv token for this server's
        ``accessToken`` via the resources listing (the switch token alone 401s on the PMS).
        """
        me = next((u for u in self.home_users() if int(u.get("id", 0)) == plex_account_id), None)
        if me is None:
            raise LookupError(
                f"account {plex_account_id} is not a Home user, so Shortlist cannot borrow their server token"
            )
        if me.get("protected"):
            raise PermissionError(
                f"Home user {me.get('title')} is PIN-protected, so Shortlist cannot switch to them automatically"
            )
        r = http_retry.request(
            "POST",
            f"{PLEXTV}/api/v2/home/users/{me['uuid']}/switch",
            headers=self._headers(json=True),
            timeout=self._timeout,
        )
        r.raise_for_status()
        switch_token = r.json()["authToken"]
        r = http_retry.get(
            f"{PLEXTV}/api/v2/resources?includeHttps=1",
            headers=self._headers(token=switch_token, json=True),
            timeout=self._timeout,
        )
        r.raise_for_status()
        resource = next((x for x in r.json() if x.get("clientIdentifier") == self._machine_id), None)
        if resource is None or not resource.get("accessToken"):
            raise LookupError(f"no server access token for account {plex_account_id} on {self._machine_id}")
        return resource["accessToken"]
