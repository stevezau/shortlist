"""The HTTP behaviour under every PMS call: timeouts, the retrying session, slow calls and what a failure means."""

from __future__ import annotations

import re
import time
from collections.abc import Callable

import requests
from loguru import logger
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from shortlist.engine.clients import http_retry

# A PMS call slower than this is logged at WARNING (the rest are DEBUG-timed). Delivery reads on a
# busy single-writer PMS are the dominant run cost, so making every slow one visible is how we tell
# lock-wait from real work — see _TimingHTTPAdapter.
_SLOW_PMS_S = 5.0


class _TimingHTTPAdapter(HTTPAdapter):
    """Times every PMS HTTP call (including its urllib3 retries) so the delivery path is not a black hole.

    plexapi talks to the PMS through ``requests`` DIRECTLY, bypassing the logged ``http_retry`` wrapper
    that instruments Tautulli/TMDB — so a slow ``collection.items()``/``addItems``/``fetch`` was
    completely invisible in the logs (a large production server run 3: 465s per TV row with zero log lines, 2026-07-19).
    Logs method + path + status + duration; the query string is dropped so the ``X-Plex-Token`` never
    reaches the log (rule 9).
    """

    def send(self, request, **kwargs):
        start = time.monotonic()
        status: object = "ERR"
        try:
            response = super().send(request, **kwargs)
            status = response.status_code
            return response
        finally:
            duration = time.monotonic() - start
            path = request.path_url.split("?", 1)[0]  # drop the query string (carries X-Plex-Token)
            if duration >= _SLOW_PMS_S:
                # `timing` keeps it out of a run's activity log: it is for the container log only.
                logger.bind(timing=True).warning(
                    "PMS SLOW · {} {} -> {} in {:.1f}s", request.method, path, status, duration
                )
            else:
                logger.debug("PMS · {} {} -> {} in {:.2f}s", request.method, path, status, duration)


def retrying_session() -> requests.Session:
    """A requests session that retries transient PMS failures (read/connect timeouts, 429, 5xx).

    plexapi talks to the PMS over ``requests``; without this a single slow response fails the whole
    run (a large production server run 3 died on one 30s read timeout). Only idempotent methods are retried, so a
    collection create/label (POST/PUT) is never repeated — just the reads that dominate a run.
    """
    retry = Retry(
        total=3,
        connect=3,
        read=3,
        status=3,
        backoff_factor=1.5,  # waits 0s, ~3s, ~6s between tries
        # urllib3 defaults this to 0.0 — no jitter at all. Every parallel user shares one PMS, so a
        # 429 or a slow read hits them together and they would otherwise retry in step.
        backoff_jitter=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET", "HEAD", "OPTIONS"}),
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    session = requests.Session()
    adapter = _TimingHTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


_PMS_TIMEOUTS = (
    requests.exceptions.ReadTimeout,
    requests.exceptions.ConnectTimeout,
    requests.exceptions.ConnectionError,
)


#: Plex answering with a server error rather than dropping the connection. Same transient overload
#: as a read timeout — a large production server 2026-09-06: `PUT /library/collections/687180/items` returned 500 after
#: exactly 10.0s while that very collection served eight GETs and a children read as 200 either
#: side of it — but it arrives as a `BadRequest`, not a timeout, so the retry ladder never saw it
#: and one wobble failed a whole user for the run.
_PMS_SERVER_ERROR_STATUSES = frozenset({500, 502, 503, 504})


def plex_status(error: BaseException) -> int | None:
    """The HTTP status a plexapi exception carries, or None.

    Anchored on the LEADING token, never ``"500" in``: plexapi formats the message as
    ``f'({status}) {codename}; {url} {errtext}'`` and that url carries the collection's own
    ratingKey, so a substring test matches keys like 1500 or 45002, and would swallow a 500 or 401.
    """
    match = re.match(r"\((\d{3})\)", str(error))
    return int(match.group(1)) if match else None


def failure_summary(error: BaseException) -> str:
    """An exception for a log line: its type and HTTP status, never its message.

    plexapi builds its error text from the request URL and the response body, and a URL can carry
    `X-Plex-Token` (rule 9).
    """
    status = getattr(getattr(error, "response", None), "status_code", None) or plex_status(error)
    return f"{type(error).__name__}, HTTP {status}" if status else type(error).__name__


def is_pms_overload(error: BaseException) -> bool:
    """Whether a PMS call failed on a timeout or a 5xx: a server-side wobble worth repeating."""
    return isinstance(error, _PMS_TIMEOUTS) or plex_status(error) in _PMS_SERVER_ERROR_STATUSES


def retry_idempotent(
    operation: Callable[[], object],
    *,
    label: str,
    attempts: int = 4,
    already_done: type[BaseException] | tuple[type[BaseException], ...] | None = None,
    retrying: bool = False,
) -> None:
    """Retry an IDEMPOTENT PMS mutation (promotion, or a delivery collection upsert) on a read/connect
    timeout OR a 5xx, backing off between tries.

    A busy PMS expresses the same overload two ways: it drops the connection, or it answers 500. Both
    mean "try again", and neither says the request was wrong; a 4xx still raises on the first attempt so a
    genuine rejection is never repeated.

    The requests-level ``Retry`` only covers GETs, so every caller here has to carry its own reason
    to be safe to repeat, and they are not all the same reason:

    * promotion and demotion — hide + hub visibility is the same state re-applied, so a repeat is a no-op;
    * a collection delete — the retry of one that had landed answers NotFound, covered by ``already_done``;
    * ``addItems`` — one PUT with SET semantics, so re-adding a member changes nothing;
    * a per-item removal — see ``_remove_items``; the repeat is bounded to the one item that failed,
      and ``already_done`` covers the item the failed attempt had in fact removed;
    * a label write — an ABSOLUTE tag set rebuilt from the same in-memory list, so re-sending it
      writes the identical set;
    * poster upload/reset — last write wins.

    At scale a busy PMS pushes these into read timeouts, and without a retry one timeout fails the whole
    user (seen on a large production server, 48 users, 2026-07-18). The backoff also gives the server air.

    ``already_done`` is the exception type meaning "the thing you asked for is already true" on a
    RETRY — never on the first attempt, where it is a genuine surprise worth raising. ``retrying``
    says the caller already made one attempt that failed as an overload, so the first attempt here
    is itself a retry.
    """
    for attempt in range(attempts):
        try:
            operation()
            return
        except Exception as error:
            if already_done is not None and (attempt > 0 or retrying) and isinstance(error, already_done):
                # The first attempt applied it and then failed to say so — a 500 after Plex had
                # already done the work. Asking again for a state that now holds is success.
                logger.debug("{}: already applied on retry ({})", label, type(error).__name__)
                return
            if not is_pms_overload(error):
                raise
            if attempt == attempts - 1:
                raise
            # Jittered: eight users deliver in parallel, so a PMS wobble times out all of them within
            # the same second and an unjittered ladder marches them back in lockstep.
            delay = http_retry.jittered(2.0 * (2**attempt))  # ~2s, ~4s, ~8s
            logger.warning(
                "{}: PMS {} — retry {}/{} in {:.0f}s",
                label,
                type(error).__name__,
                attempt + 1,
                attempts - 1,
                delay,
            )
            time.sleep(delay)


def forbid_redirects(session) -> None:
    """Make every request on this session refuse to follow redirects.

    Wraps `request` rather than setting an attribute: `requests` decides per call, so a library that
    issues its own requests (plexapi does) would otherwise silently follow them.
    """
    original = session.request

    def request(method, url, **kwargs):
        kwargs["allow_redirects"] = False
        return original(method, url, **kwargs)

    session.request = request
