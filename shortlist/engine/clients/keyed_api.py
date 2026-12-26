"""The transport the Radarr/Sonarr and Overseerr clients share.

Both kinds of app authenticate with an ``X-Api-Key`` header, answer JSON, and take writes that must be
spaced out and never blindly repeated. Paths, body shapes and what a refusal means stay with each client.
"""

from __future__ import annotations

import httpx

from shortlist.engine.clients import http_retry
from shortlist.engine.models import ArrTarget, SeerrTarget


class AppError(RuntimeError):
    """A call to one of these apps failed."""

    #: No reply came back, so the message names only the kind of network error.
    unreachable: bool = False


class NotSentError(RuntimeError):
    """A write that certainly never reached the app, or that it turned away unread: safe to send again."""


class RefusedError(RuntimeError):
    """The app answered a write with a 4xx: nothing was created, and the same request would be refused again."""


class KeyedApiClient[Target: (ArrTarget, SeerrTarget)]:
    """A client for one server. Subclasses name the app and the error types it raises.

    ``not_sent`` and ``refused`` are subclasses of ``error``, and of `NotSentError` and `RefusedError`.
    """

    app_name: str
    error: type[AppError]
    not_sent: type[AppError]
    refused: type[AppError]

    def __init__(
        self,
        target: Target,
        *,
        # These apps run on the same LAN as Plex, not across the internet, so the shared default is
        # already generous.
        timeout: float = http_retry.DEFAULT_TIMEOUT_S,
        min_write_interval: float = 1.0,
        write_clock: list[float] | None = None,
    ):
        self._target = target
        self._base = target.url.rstrip("/")
        self._timeout = timeout
        self._min_write_interval = min_write_interval
        # The write clock belongs to the SERVER, not to this client. Per-row request settings mean
        # several clients can point at one server with different root folders, and a clock each would
        # multiply the write rate to that server by the number of rows, which rule 6 exists to prevent.
        # Callers building more than one client for the same URL pass a shared list.
        self._write_clock = write_clock if write_clock is not None else [0.0]

    def _headers(self) -> dict[str, str]:
        return {"X-Api-Key": self._target.api_key}

    def _unreachable(self, failure: type[AppError], cause: httpx.HTTPError) -> AppError:
        # The type only: str(cause) can embed the request URL, and no target detail belongs in events.
        raised = failure(f"{self.app_name} unreachable ({type(cause).__name__})")
        raised.unreachable = True
        return raised

    def _send_get(self, path: str, params: dict[str, object]) -> httpx.Response:
        """GET ``path`` with the transient-failure retry. The caller judges the status and the body."""
        try:
            response = http_retry.get(
                f"{self._base}{path}", headers=self._headers(), params=params or None, timeout=self._timeout
            )
        except httpx.HTTPError as e:
            raise self._unreachable(self.error, e) from e
        return self._authenticated(response)

    def _send_post(self, path: str, body: dict, headers: dict[str, str]) -> httpx.Response:
        """One spaced-out write. The caller judges a 2xx, 3xx or 5xx reply and its body.

        The error says what is known about the write, because a request that may have landed is never repeated:

        Raises:
            self.not_sent: No connection, an address or key that cannot be sent, a rejected key or a rate limit.
            self.refused: Any other 4xx.
            self.error: The connection failed after the request may have gone, such as a read timeout.
        """
        self._throttle()
        try:
            # Retried only when it provably never landed (connect error) or was rate-limited (429),
            # never on a read timeout: a repeated write would add or request the title twice.
            response = http_retry.request(
                "POST", f"{self._base}{path}", headers=headers, json=body, timeout=self._timeout
            )
        except httpx.HTTPError as e:
            failure = self.not_sent if isinstance(e, http_retry.NEVER_SENT_ERRORS) else self.error
            raise self._unreachable(failure, e) from e
        if response.status_code == 401:
            raise self.not_sent(f"{self.app_name} rejected the API key")
        if response.status_code == 429:
            raise self.not_sent(f"{self.app_name} is limiting how fast it takes requests (HTTP 429)")
        if response.is_client_error:
            raise self.refused(
                f"{self.app_name} refused the request (HTTP {response.status_code}): {http_retry.error_text(response)}"
            )
        return response

    def _authenticated(self, response: httpx.Response) -> httpx.Response:
        if response.status_code == 401:
            raise self.error(f"{self.app_name} rejected the API key")
        return response

    def _throttle(self) -> None:
        """At most one write per ``min_write_interval`` seconds: be a polite client (rule 6 spirit)."""
        self._write_clock[0] = http_retry.throttle(self._write_clock[0], self._min_write_interval)
