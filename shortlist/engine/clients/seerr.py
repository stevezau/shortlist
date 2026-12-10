"""Overseerr / Jellyseerr client: file a REQUEST for a missing title instead of adding it to an Arr.

The two products share one API (``/api/v1``, ``X-Api-Key``), so one client serves both. The point of
routing here rather than at Radarr/Sonarr is that the *seerr owns the download apps: quality profile,
root folder, 4K routing and approval are its rules, and Shortlist stops having an opinion about them.

Two consequences worth knowing before reading the code:

* **Shows are keyed by TMDB id**, not TheTVDB — so none of the Arr path's TVDB crossing exists here,
  and neither does its ``skipped_no_tvdb`` outcome.
* **A request carries no tags.** ``POST /request`` accepts only
  ``mediaType, mediaId, tvdbId, seasons, is4k, serverId, profileId, rootFolder, languageProfileId,
  userId`` — there is no tags field, so Shortlist's ``requests.tag`` and per-person ``auto_user_tag``
  cannot travel this route. ``request_as_user_id`` is the attribution that replaces them, and it is
  sent as ``X-API-User``, never as ``userId`` — see ``request_title``.
"""

from __future__ import annotations

from datetime import datetime

import httpx
from loguru import logger

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.arr import json_shape
from shortlist.engine.models import MediaType, SeerrTarget
from shortlist.engine.show_seasons import describe_seasons

#: ``MediaInfo.status``, mapped to the vocabulary the request inbox already speaks (the same four
#: words ``clients/arr.py`` produces).
#:
#: Only the codes that mean the same thing across the whole family are mapped, and that restraint is
#: load-bearing, because **the number 6 does not**. Overseerr's published spec calls it DELETED;
#: Seerr's own shipped `seerr-api.yml` says DELETED too — and its running code
#: (`/app/dist/constants/media.js`, read off a live 3.4.1) says:
#:
#:     UNKNOWN=1 PENDING=2 PROCESSING=3 PARTIALLY_AVAILABLE=4 AVAILABLE=5 BLOCKLISTED=6 DELETED=7
#:
#: So 6 is "the owner said never" on one product and "it was removed" on another — opposite meanings
#: for the same number, and the vendor's own spec is wrong about its own code. 7 is undocumented
#: everywhere yet accounted for 821 of 5,000 sampled rows on a real server.
#:
#: Everything unmapped therefore falls through to "not known", i.e. requestable, which is the safe
#: direction for a DELETED title. The blocklist is read from ``/blocklist`` instead of inferred from
#: a number that cannot be trusted — see ``blocklisted()``.
_STATUS_BY_CODE = {
    # Its own word, not "queued". The inbox renders "queued" as **Searching**, which is exactly right
    # for an Arr that is monitoring and hunting — and wrong here, where PENDING means the request is
    # sitting in the *seerr waiting for a person. That is the one state on this route the owner can
    # actually do something about, so it must not be dressed up as the machine working.
    2: "awaiting_approval",  # PENDING
    3: "queued",  # PROCESSING — approved and handed to the download app, which may not have it yet
    4: "queued",  # PARTIALLY_AVAILABLE — some of a show has landed; the rest is still wanted
    5: "downloaded",  # AVAILABLE
}

#: What "downloading" is actually decided by. ``PROCESSING`` is not it: on a real server 76 rows were
#: PROCESSING and exactly ONE was downloading — the rest are approved-but-unreleased films and airing
#: series, resting there indefinitely. ``downloadStatus`` is the download client's own live view
#: (it carries sizeLeft/timeLeft/estimatedCompletionTime), so a non-empty one is the only honest
#: "moving right now" signal the API offers.
_DOWNLOADING = "downloading"

#: ``mediaType`` as Overseerr spells it, per Shortlist ``MediaType``.
_MEDIA_TYPE = {MediaType.MOVIE: "movie", MediaType.SHOW: "tv"}

#: Overseerr's permission bits, read off a live Seerr 3.4.1 (`/app/dist/lib/permissions.js`) rather
#: than guessed — the same source that settled the status enum, and for the same reason: the
#: published spec documents `permissions` only as "a number".
#:
#: ADMIN is special. That file's own comment: "If the user has the admin permission, true will always
#: be returned from this check" — so an admin auto-approves everything without carrying any of the
#: AUTO_APPROVE bits, which is exactly the account most owners' API keys belong to.
#: `userType` on a Seerr account: 2 is a local account created in Overseerr itself; 1 is a Plex user,
#: and the live instance this was built against had nothing else. Only LOCAL is named, because the
#: classification defaults to "person" for anything it cannot read — see `is_plex_user`.
_USER_TYPE_LOCAL = 2

_PERM_ADMIN = 2
#: Not an auto-approve bit by name, but Overseerr's own approval rule treats it as one. Read from
#: where the rule lives (`/app/dist/entity/MediaRequest.js` on a live 3.4.1), not from the enum file:
#:
#:     status: user.hasPermission([AUTO_APPROVE, AUTO_APPROVE_MOVIE, MANAGE_REQUESTS], {type:'or'})
#:               ? MediaRequestStatus.APPROVED : PENDING
#:
#: Omitting it labelled such an account "requests wait for approval" on the settings screen while its
#: titles in fact went straight through to Radarr unreviewed — the exact inversion that screen exists
#: to prevent.
_PERM_MANAGE_REQUESTS = 16
_PERM_AUTO_APPROVE = 128
_PERM_AUTO_APPROVE_MOVIE = 256
_PERM_AUTO_APPROVE_TV = 512

#: 403 is a WORKING key whose account lacks a permission — not a bad key, which is what a shared
#: "rejected the API key" message said, sending owners off to regenerate a key that was fine.
#:
#: The permission is named PER CALL, because the reads a scoped key trips want different ones: the
#: media and blocklist reads need Manage Requests, while listing the accounts to choose from — the
#: "Request as" dropdown itself — needs Manage Users. One shared message sent the owner to grant the
#: wrong permission on the very screen meant to diagnose it. Filing is different again: see `_post`.
_FORBIDDEN = "{app} accepted the API key but refused this. Its account needs the {permission} permission"
_MANAGE_REQUESTS = "Manage Requests"
_MANAGE_USERS = "Manage Users"
_VIEW_BLOCKLIST = "View Blocklist"


class SeerrError(RuntimeError):
    """An Overseerr/Jellyseerr call failed — connection, auth, or a rejected request.

    Never carries the URL or api key: the message is surfaced in the UI and written to events, and a
    *seerr api key is a secret like any other (plex-safety rule 9).
    """


class PartialRead(SeerrError):
    """A paged walk ended short of what the server said it held.

    Raised only by the reads that can take a row DOWN (`requests`, `user_identities`): a title the walk
    dropped reads as "nothing requested", and a person missing from the user list reads as "linked to
    nobody" — either would remove rows on the strength of a read that did not happen.
    """


class SeerrClient:
    """Talks to one Overseerr/Jellyseerr instance. Mirrors the shape of ``_ArrClient``."""

    app_name = "Overseerr"

    #: ``/media``, ``/user`` and ``/blocklist`` are paged. Sized from a measurement, not a guess: a
    #: real server holds 26,941 media rows, and walking it at Overseerr's own UI page size of 100 took
    #: 270 requests and 5.0s against 27 requests and 1.5s at 1000. The endpoint honours far larger
    #: values still (5,000 in 0.19s), but 1000 is where the request count stops being the cost.
    #:
    #: The cap is a hard stop for a server that ignores ``skip`` and answers with a full page for
    #: ever — 500k rows is far past any real library, so reaching it means paging is broken.
    _PAGE_SIZE = 1000
    _MAX_PAGES = 500
    _RECENT_MAX_PAGES = 10
    #: A watchlist is served 20 to a page and ``take`` is not honoured, so this is a count of pages, not rows.
    #: 25 pages is 500 titles, far past anyone's real watchlist.
    _WATCHLIST_MAX_PAGES = 25

    def __init__(
        self,
        target: SeerrTarget,
        *,
        timeout: float = http_retry.DEFAULT_TIMEOUT_S,
        min_write_interval: float = 1.0,
        write_clock: list[float] | None = None,
    ):
        self._target = target
        self._base = target.url.rstrip("/")
        self._timeout = timeout
        self._min_write_interval = min_write_interval
        # Shared per SERVER by the caller, for the same reason the Arr clients share one: several
        # clients pointing at one instance must not multiply the write rate (plex-safety rule 6).
        self._write_clock = write_clock if write_clock is not None else [0.0]
        # Both memoised per client, and the error deliberately as well: without it a run with an
        # unreachable Overseerr re-walks /media (three HTTP retries deep) once per title it is about
        # to send, and every one of those walks fails for the same reason.
        self._media_state: dict[tuple[str, int], str] | None = None
        self._media_error: SeerrError | None = None
        self._blocklist: set[tuple[str, int]] | None = None

    @property
    def target(self) -> SeerrTarget:
        """Which instance this client talks to — so a caller can key a client cache by it."""
        return self._target

    def _headers(self, *, as_user: int = 0) -> dict[str, str]:
        headers = {"X-Api-Key": self._target.api_key}
        if as_user:
            # The API key acts AS this account: its permissions, quota and approval, not the key's own
            # (Overseerr, Seerr and Jellyseerr `server/middleware/auth.ts`).
            headers["X-API-User"] = str(as_user)
        return headers

    def _get(self, path: str, *, permission: str = _MANAGE_REQUESTS, **params: object) -> object:
        try:
            r = http_retry.get(
                f"{self._base}/api/v1{path}", headers=self._headers(), params=params or None, timeout=self._timeout
            )
        except httpx.HTTPError as e:
            raise SeerrError(f"{self.app_name} unreachable ({type(e).__name__})") from e
        if r.status_code == 401:
            raise SeerrError(f"{self.app_name} rejected the API key")
        if r.status_code == 403:
            raise SeerrError(_FORBIDDEN.format(app=self.app_name, permission=permission))
        if r.status_code != 200:
            raise SeerrError(f"{self.app_name} GET {path} returned HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError as e:
            # A 200 carrying HTML is a reverse proxy or SSO interstitial, not the app. Say which,
            # because "expecting value: line 1" sends people to the wrong place entirely.
            raise SeerrError(f"{self.app_name} returned a non-JSON body. Check the URL and any proxy") from e

    def _post(self, path: str, body: dict, *, as_user: int = 0) -> dict:
        self._throttle()
        try:
            # Retried only where it provably never landed (connect error) or was rate-limited, never
            # on a read timeout — a retried request would file the title twice.
            r = http_retry.request(
                "POST",
                f"{self._base}/api/v1{path}",
                headers=self._headers(as_user=as_user),
                json=body,
                timeout=self._timeout,
            )
        except httpx.HTTPError as e:
            raise SeerrError(f"{self.app_name} unreachable ({type(e).__name__})") from e
        if r.status_code == 401:
            raise SeerrError(f"{self.app_name} rejected the API key")
        if r.status_code == 403:
            # Filing a request is refused for the ACCOUNT it is filed as: no Request permission, a
            # spent quota, or a blocklisted title (`routes/request.ts`), and the instance says which.
            raise SeerrError(f"{self.app_name} refused the request: {_first_error(r)}")
        if r.status_code >= 300:
            raise SeerrError(f"{self.app_name} refused the request (HTTP {r.status_code}): {_first_error(r)}")
        try:
            return r.json()
        except ValueError:
            return {}

    def _throttle(self) -> None:
        """At most one write per ``min_write_interval`` seconds — be a polite client (rule 6 spirit)."""
        self._write_clock[0] = http_retry.throttle(self._write_clock[0], self._min_write_interval)

    def whoami(self) -> int | None:
        """The id of the account this API key acts as, or None if it cannot be read.

        Needed because "Server default" in the UI means *this* account, and what it does — approve
        instantly or file for review — is the single most consequential thing on that screen. Without
        the id there is no way to look it up in the user list and say so.
        """
        try:
            me = self._get("/auth/me")
        except SeerrError as e:
            logger.debug("{}: could not identify the API key's own account ({})", self.app_name, e)
            return None
        return int_or_none(me.get("id")) if isinstance(me, dict) else None

    def ping(self) -> str:
        """A tiny AUTHENTICATED call for the settings 'Test' button; returns a friendly line.

        Deliberately not ``/status``, which the API declares ``security: []`` — it answers 200 to an
        empty or wrong key, so testing against it would call a broken connection healthy.
        """
        me = self._get("/auth/me")
        who = _name_of(me) if isinstance(me, dict) else ""
        return f"Connected to {self.app_name} as {who or '?'}"

    def users(self) -> list[dict]:
        """``[{id, name}]`` for the 'request as' dropdown — every account the instance knows."""
        out: list[dict] = []
        for row in self._paged("/user", permission=_MANAGE_USERS):
            if not isinstance(row, dict) or row.get("id") is None:
                continue
            perms = int_or_none(row.get("permissions")) or 0
            out.append(
                {
                    "id": int(row["id"]),
                    "name": _name_of(row) or f"User {row['id']}",
                    # Whether THIS account's requests skip Overseerr's approval queue. Surfaced so the
                    # owner can see it when picking, instead of discovering it from where their
                    # titles ended up — the difference between "filed" and "already downloading".
                    "auto_approve_movies": _approves(perms, _PERM_AUTO_APPROVE_MOVIE),
                    "auto_approve_tv": _approves(perms, _PERM_AUTO_APPROVE_TV),
                    # A real person who uses the server, rather than a local account the owner made.
                    # The screen keeps the two apart because filing Shortlist's requests under a
                    # PERSON spends their request quota and notifies them about titles they never
                    # asked for — a consequence worth seeing before the choice, not after.
                    # `!= LOCAL`, not `== PLEX`: an absent or unrecognised userType must land on
                    # "person", because that is the cautious side. The picker offers only NON-people,
                    # so defaulting the unknown to "not a person" would put every real account on the
                    # server back in the dropdown and take the explanation away with them.
                    "is_plex_user": int_or_none(row.get("userType")) != _USER_TYPE_LOCAL,
                    # The Plex account this one signs in as; the people picker names who that is (#181).
                    "plex_id": int_or_none(row.get("plexId")),
                }
            )
        return out

    def requests(self) -> list[dict]:
        """Every request on the instance, newest first, as Seerr serialises them.

        ``filter=all`` is explicit: the endpoint's default filter also says "all", but this read
        exists to see DELETED-media and COMPLETED requests alike, so the intent is written down.
        """
        rows = self._paged("/request", filter="all", sort="added", strict=True)
        return [r for r in rows if isinstance(r, dict)]

    def user_watchlist(self, seerr_user_id: int) -> list[dict]:
        """One account's Plex watchlist, in the order Seerr serves it.

        Pages ``GET /user/{id}/watchlist?page=N`` up to ``totalPages``. Each row carries ``mediaType``
        (``movie`` or ``tv``), ``tmdbId`` and ``title``.

        Seerr answers 200 with an empty list, never an error, when the account has no stored Plex token
        (it never signed in to Seerr with Plex) and when its plex.tv read fails: ``PlexTvAPI.getWatchlist``
        catches the error (seerr-team/seerr ``server/api/plextv.ts``). And when the account has entries on
        Seerr's own watchlist, the route serves those instead of the Plex watchlist
        (``server/routes/user/index.ts``).

        Args:
            seerr_user_id: The Seerr account's id.

        Returns:
            The watchlist rows. A list longer than the page cap is cut there and a warning logged.

        Raises:
            SeerrError: The instance is unreachable, refuses the key, or a page has the wrong shape.
        """
        path = f"/user/{seerr_user_id}/watchlist"
        out: list[dict] = []
        for page in range(1, self._WATCHLIST_MAX_PAGES + 1):
            payload = self._get(path, page=page)
            self._require_page(path, payload)
            if not isinstance(payload, dict):  # _require_page has refused anything else; this tells the checker
                raise SeerrError(f"{self.app_name}: {path} is not a page")
            out.extend(payload["results"])
            total = int_or_none(payload.get("totalPages")) or 1
            if page >= total:
                return out
        logger.warning("{}: a watchlist hit the {}-page cap", self.app_name, self._WATCHLIST_MAX_PAGES)
        return out

    def recently_completed(self, since: datetime) -> list[dict]:
        """Completed requests modified at or after ``since``, newest first, as Seerr serialises them.

        ``filter=completed`` is request status COMPLETED (Seerr also counts DELETED media), and
        ``sort=modified`` orders by ``updatedAt`` descending (seerr ``server/routes/request.ts``), so the
        walk stops at the first row older than ``since`` instead of reading the whole history.

        Args:
            since: Timezone-aware lower bound on ``updatedAt``.

        Raises:
            SeerrError: The instance is unreachable or a page has the wrong shape.
        """
        # Imported here: requests_row imports this module, so a top-level import would close the cycle.
        from shortlist.engine.requests_row import parse_iso_utc

        out: list[dict] = []
        for _page in range(self._RECENT_MAX_PAGES):
            payload = self._get(
                "/request", take=self._PAGE_SIZE, skip=_page * self._PAGE_SIZE, filter="completed", sort="modified"
            )
            self._require_page("/request", payload)
            batch = payload["results"]
            for row in batch:
                updated = parse_iso_utc(row.get("updatedAt"))
                if updated is None:
                    continue  # no usable date to place it by; it cannot be shown to be recent
                if updated < since:
                    return out
                out.append(row)
            if len(batch) < self._PAGE_SIZE:
                return out
        logger.warning("{}: recent completions hit the {}-page cap", self.app_name, self._RECENT_MAX_PAGES)
        return out

    def user_identities(self) -> dict[int, dict]:
        """Seerr user id -> ``{"created_at", "plex_id"}``, what tells one account from another with the same id.

        ``plex_id`` is None for a local account never linked to Plex. A reset or reinstalled Overseerr can
        hand an id out again, but not with the same ``createdAt``. A stored choice is verified by comparing
        ``createdAt`` plus ``plexId`` (see ``requests_row.verify_chosen``).
        """
        out: dict[int, dict] = {}
        for row in self._paged("/user", permission=_MANAGE_USERS, strict=True):
            if not isinstance(row, dict) or int_or_none(row.get("id")) is None:
                continue
            created = row.get("createdAt")
            out[int(row["id"])] = {
                "created_at": created if isinstance(created, str) else None,
                "plex_id": int_or_none(row.get("plexId")),
            }
        return out

    def user_plex_ids(self) -> dict[int, int | None]:
        """Seerr user id -> ``plexId`` (None for a local account never linked to Plex).

        Built from ``user_identities``. The only identity Shortlist trusts for matching a request to a
        person: ``plexId`` is the same number as ``users.plex_account_id`` (fixture
        ``overseerr_requests_page.json``), so a request maps to a person with no name match.
        """
        return {uid: identity["plex_id"] for uid, identity in self.user_identities().items()}

    def arr_settings(self) -> dict[str, list[dict]]:
        """The Radarr and Sonarr servers Seerr sends to, with each one's ``tagRequests`` switch.

        ``tagRequests`` is absent from the published schema but real (fixture
        ``overseerr_arr_settings.json``); it is what stamps ``<userId>-<name>`` on each item sent.
        """
        out: dict[str, list[dict]] = {}
        for kind in ("radarr", "sonarr"):
            payload = self._get(f"/settings/{kind}")
            out[kind] = [s for s in payload if isinstance(s, dict)] if isinstance(payload, list) else []
        return out

    def media_dates(self) -> dict[tuple[str, int], dict]:
        """``(mediaType, tmdbId)`` -> the dates a requests row orders by, for every media row Seerr holds.

        Read when a tagged title's request is gone: Seerr keeps the media row (and ``mediaAddedAt``)
        after a request is deleted, which is what lets an owner who tidies their queue still get
        arrival order.

        Keyed on Seerr's OWN ``mediaType`` (``movie`` / ``tv``), not Shortlist's, so the key is the
        same literal string a request row's ``type`` carries and the two join without translation.
        """
        out: dict[tuple[str, int], dict] = {}
        rows = self._paged("/media")
        dropped = 0
        for row in rows:
            if not isinstance(row, dict):
                dropped += 1
                continue
            kind = row.get("mediaType")
            tmdb_id = int_or_none(row.get("tmdbId"))
            if kind not in ("movie", "tv") or tmdb_id is None:
                dropped += 1
                continue
            out[(kind, tmdb_id)] = {
                "mediaAddedAt": row.get("mediaAddedAt"),
                "lastSeasonChange": row.get("lastSeasonChange"),
                "tvdbId": int_or_none(row.get("tvdbId")),
                "status": int_or_none(row.get("status")),
                "status4k": int_or_none(row.get("status4k")),
            }
        if dropped:
            logger.debug(
                "{}: {} of {} media rows carried no usable mediaType + tmdbId — no arrival date for those titles",
                self.app_name,
                dropped,
                len(rows),
            )
        return out

    def media_state(self) -> dict[tuple[str, int], str]:
        """Everything this instance knows about, as ``{(media_type, tmdb_id): status}``.

        One paged walk answers both questions the Arr path needs four calls for — "does it already
        have this?" and "what is this title's state?" — because Overseerr's media table already IS
        the union of the Plex library and everything requested.

        ``media_type`` is Shortlist's own vocabulary (``movie`` / ``show``), not Overseerr's
        (``movie`` / ``tv``), so callers can key it against ``MediaType.value`` directly.

        Memoised: the run asks once for the presence check and the inbox asks once for the status
        column, and one client should not walk the library twice.
        """
        if self._media_error is not None:
            raise self._media_error
        if self._media_state is None:
            try:
                self._media_state = self._fetch_media_state()
            except SeerrError as e:
                self._media_error = e
                raise
        return self._media_state

    def _fetch_media_state(self) -> dict[tuple[str, int], str]:
        state: dict[tuple[str, int], str] = {}
        rows = 0
        typed = 0
        for row in self._paged("/media"):
            if not isinstance(row, dict):
                continue
            rows += 1
            kind = _media_type_of(row)
            tmdb_id = int_or_none(row.get("tmdbId"))
            if kind is None or tmdb_id is None:
                continue
            typed += 1
            if row.get("downloadStatus"):
                state[(kind, tmdb_id)] = _DOWNLOADING
                continue
            status = _STATUS_BY_CODE.get(int_or_none(row.get("status")) or 0)
            if status is not None:
                state[(kind, tmdb_id)] = status
        if typed < rows:
            # `mediaType` is on the live response but NOT in the published `MediaInfo` schema, so a
            # fork or a future version dropping it lands exactly here — and an unusable row is
            # indistinguishable from a library that simply does not hold the title. The run still
            # fails open (a redundant request, never a wrong one), but it must not do so silently.
            #
            # Graded, not all-or-nothing: a guard that fires only when NOT ONE row is usable lets a
            # version that drops the field on half its rows pass silently — and half a
            # library quietly becoming re-requestable is the case worth hearing about. A handful of
            # odd rows on a healthy server is normal, so that stays at debug.
            level = "WARNING" if typed * 2 < rows else "DEBUG"
            logger.log(
                level,
                "{}: {} of {} media rows carried no usable mediaType + tmdbId — those titles are "
                "invisible to the already-have check, so Overseerr may be asked for them again",
                self.app_name,
                rows - typed,
                rows,
            )
        return state

    def _paged(
        self, path: str, *, permission: str = _MANAGE_REQUESTS, strict: bool = False, **params: object
    ) -> list[object]:
        """Walk a ``{pageInfo, results}`` endpoint to the end.

        ``pageInfo`` is believed over the size of the batch, because a server or proxy that CAPS
        ``take`` answers the whole question with page one: a short batch then looks exactly like the
        end of the list, and the walk returns 100 of 26,941 rows with every row perfectly usable, so
        nothing downstream can tell. `pageInfo` is in the same payload saying otherwise.

        A short walk is WARNED about and returned by default — the lenient readers only ever hold a
        request back or leave a date blank. ``strict=True`` raises :class:`PartialRead` instead, for
        the readers whose answer can remove a row, and refuses a page of the wrong shape (`_require_page`).
        """
        out: list[object] = []
        expected: int | None = None
        for _page in range(self._MAX_PAGES):
            payload = self._get(path, permission=permission, take=self._PAGE_SIZE, skip=len(out), **params)
            if strict:
                self._require_page(path, payload)
            results = payload.get("results") if isinstance(payload, dict) else None
            batch = results if isinstance(results, list) else []
            info = payload.get("pageInfo") if isinstance(payload, dict) else None
            if isinstance(info, dict) and expected is None:
                expected = int_or_none(info.get("results"))
            out.extend(batch)
            if not batch:
                break
            if expected is not None:
                if len(out) >= expected:
                    return out
                continue  # more to come, whatever the batch size said
            if len(batch) < self._PAGE_SIZE:
                return out
        else:
            capped = f"{path} paging hit the {self._MAX_PAGES}-page safety cap"
            if strict:
                raise PartialRead(f"{self.app_name}: {capped}. The list is incomplete")
            logger.warning("{}: {} — reporting a partial list", self.app_name, capped)
        if expected is not None and len(out) < expected:
            # The server said how many there were and we did not get them. Silence here is what a
            # take-capping proxy looks like, and it is indistinguishable from a small library.
            short = f"read {len(out)} of the {expected} rows {path} says it has"
            if strict:
                raise PartialRead(f"{self.app_name}: {short}")
            logger.warning("{}: {} — the rest are invisible to this run", self.app_name, short)
        return out

    def _require_page(self, path: str, payload: object) -> None:
        """Refuse a 200 that is not a ``{results: [objects]}`` page, for the reads that can remove a row.

        Read as an empty batch, ``{}``, ``null`` or a proxy's bare string says "nobody asked for
        anything" (or "nobody is linked") on a COMPLETE ledger, and that removes requests rows.

        Raises:
            SeerrError: The page has the wrong shape; names the endpoint and the JSON type only.
        """
        results = payload.get("results") if isinstance(payload, dict) else None
        if isinstance(results, list) and all(isinstance(r, dict) for r in results):
            return
        got = f"an object whose results are {json_shape(results)}" if isinstance(payload, dict) else json_shape(payload)
        raise SeerrError(f"{self.app_name} GET {path} answered with {got} where a page of results was expected")

    def blocklisted(self) -> set[tuple[str, int]]:
        """Titles the owner has told this instance never to fetch, as ``{(media_type, tmdb_id)}``.

        The *seerr equivalent of an Arr import-exclusion list, which this route was documented as
        lacking — it does not lack it, it spells it differently. Read from the endpoint rather than
        inferred from ``MediaInfo.status``: BLOCKLISTED is 6 on Seerr/Jellyseerr and 6 is DELETED on
        Overseerr, so the number cannot tell the two apart while the endpoint always can.

        ``/blocklist`` is the current name and ``/blacklist`` the deprecated alias; older builds and
        classic Overseerr serve neither. Any failure yields an empty set — no exclusions, which is
        this whole module's fail-open direction: a redundant request, never a suppressed title.
        """
        if self._blocklist is not None:
            return self._blocklist
        self._blocklist = self._fetch_blocklist()
        return self._blocklist

    def _fetch_blocklist(self) -> set[tuple[str, int]]:
        for path in ("/blocklist", "/blacklist"):
            try:
                rows = self._paged(path, permission=_VIEW_BLOCKLIST)
            except SeerrError as e:
                logger.debug("{}: {} unavailable ({}) — no blocklist applied", self.app_name, path, e)
                continue
            out: set[tuple[str, int]] = set()
            for row in rows:
                if not isinstance(row, dict):
                    continue
                tmdb_id = int_or_none(row.get("tmdbId"))
                if tmdb_id is None:
                    continue
                # The row names its own type; the nested MediaInfo is the fallback. Reading ONLY the
                # nested object meant a row shaped {tmdbId, mediaType, title} fell through to the
                # both-types branch — so blocklisting a FILM also held back the unrelated series
                # sharing that TMDB id, flagged "on the blocklist". TMDB's two id spaces overlap,
                # which is the whole reason `_media_type_of` exists.
                media = row.get("media")
                kind = _media_type_of(row)
                if kind is None and isinstance(media, dict):
                    kind = _media_type_of(media)
                if kind is None:
                    out.update({(MediaType.MOVIE.value, tmdb_id), (MediaType.SHOW.value, tmdb_id)})
                else:
                    out.add((kind, tmdb_id))
            return out
        return set()

    def request_title(
        self, tmdb_id: int, media_type: MediaType, *, dry_run: bool, seasons: list[int] | None = None
    ) -> tuple[str, str, str | None]:
        """File one request. Returns ``(status, detail, slug)``; never raises for a normal skip.

        ``slug`` is None on this target — Overseerr's own URL for a title is
        ``/movie/<tmdbId>`` or ``/tv/<tmdbId>``, which the caller can build from what it already has,
        so there is no app-side slug to carry.

        status is one of: would_request (dry-run), requested, skipped_present, error — the same
        vocabulary the Arr path returns, so the inbox and the run report need no new cases.

        ``seasons`` names the seasons of a show to request; None asks for all of them. Movies ignore it.
        """
        kind = _MEDIA_TYPE.get(media_type)
        if kind is None:
            return "error", f"unsupported media type {media_type!r}", None
        try:
            known = self.media_state().get((media_type.value, tmdb_id))
        except SeerrError as e:
            # Fails OPEN, matching `_apply_seerr_state`. This check only saves a duplicate, and a
            # duplicate is far cheaper than turning every title in the run into an error — which is
            # what raising here did, silently undoing the reconcile's own fail-open a few lines
            # earlier. Overseerr refuses a genuine duplicate itself, and that lands as this one
            # title's outcome.
            logger.warning("{}: could not check what it already has ({}) — requesting anyway", self.app_name, e)
            known = None
        if known is not None:
            return "skipped_present", f"already in {self.app_name} ({known})", None
        scope = f" {describe_seasons(seasons)}" if kind == "tv" and seasons else ""
        if dry_run:
            logger.info("[dry-run] {}: would request {} tmdb {}", self.app_name, kind, tmdb_id)
            return "would_request", f"would request{scope} from {self.app_name}", None
        body: dict[str, object] = {"mediaType": kind, "mediaId": tmdb_id}
        if kind == "tv":
            # Without this Overseerr files a show request with no seasons, which it accepts and then
            # never sends to Sonarr — the request sits "approved" forever with nothing behind it.
            body["seasons"] = seasons if seasons is not None else "all"
        # "Request as" rides in `X-API-User`, not the body's `userId`. `MediaRequest.request` checks a
        # `userId` account's permission and quota but sets APPROVED or PENDING from the CALLER's
        # permissions, and filing for another account needs Manage Requests, itself an auto-approve
        # permission. So every request filed "as" an account with auto-approve off was approved
        # anyway, straight to the download app, which is the one thing that choice exists to stop.
        # Nothing at all is sent for "Server default", so the key's own account files it.
        self._post("/request", body, as_user=self._target.request_as_user_id)
        # Whether it lands as pending or auto-approved is the chosen account's permission, not ours —
        # so the detail says what happened here and lets the *seerr own the rest.
        return "requested", f"requested{scope} from {self.app_name}", None


def _approves(permissions: int, specific: int) -> bool:
    """Does this permission value auto-approve that media type?

    Four ways to hold it, and missing any one mislabels a real account: ADMIN (which Overseerr
    treats as holding every permission), MANAGE_REQUESTS (see `_PERM_MANAGE_REQUESTS` — it is in the
    approval rule despite not being named for it), the blanket AUTO_APPROVE, or the per-type bit.
    """
    return bool(permissions & (_PERM_ADMIN | _PERM_MANAGE_REQUESTS | _PERM_AUTO_APPROVE | specific))


def _name_of(row: dict) -> str:
    """What to call one account, most human first; "" when the row names it in no way at all.

    ``displayName`` is what the live API and the Overseerr UI use, and it is NOT in the published
    ``User`` schema — though `GET /user`'s own `sort` enum offers `displayname`, so the field is
    real. The rest of the chain is what that schema does document, so a fork serving only the
    documented fields still names every account.
    """
    for key in ("displayName", "username", "plexUsername", "email"):
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _media_type_of(row: dict) -> str | None:
    """Overseerr's ``mediaType`` → Shortlist's ``MediaType.value``; None when absent or unrecognised.

    Undocumented in the published ``MediaInfo`` schema but present on every live response. Treated as
    optional rather than assumed, because getting it wrong would cross a movie's tmdb id with a
    show's — TMDB's two id spaces overlap, so id 550 is both a film and a series.
    """
    raw = row.get("mediaType")
    if raw == "movie":
        return MediaType.MOVIE.value
    if raw == "tv":
        return MediaType.SHOW.value
    return None


def int_or_none(value: object) -> int | None:
    """``value`` as an int, or None when it is missing or not a number (Seerr serialises ids loosely)."""
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _first_error(response: httpx.Response) -> str:
    """Pull the app's own human message out of an error body, if there is one.

    Redacted on every path: this text lands in a ``SeerrError`` message, whose docstring promises no
    URL or api key appears in it.
    """
    try:
        payload = response.json()
    except ValueError:
        return http_retry.redact(response.text)[:200]
    # Redacted BEFORE truncating, never after: slicing can cut a secret pattern in half, and half a
    # pattern matches nothing — so `redact(text[:200])` is exactly how a key survives redaction.
    if isinstance(payload, dict):
        return http_retry.redact(str(payload.get("message") or payload))[:200]
    return http_retry.redact(str(payload))[:200]
