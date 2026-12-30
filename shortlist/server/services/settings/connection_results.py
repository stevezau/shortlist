"""Running a connection test and wording its failure: what the Test buttons and the OpenRouter sign-in answer."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from urllib.parse import urlsplit

import httpx
import requests
from fastapi import HTTPException
from loguru import logger
from plexapi.exceptions import Unauthorized as PlexUnauthorized
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.curator.base import KEY_REFUSED, LIMIT_REACHED, NO_CREDIT, NO_SUCH_MODEL, advice_for, status_of
from shortlist.engine.curator.openai_compatible import is_openrouter
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.settings.connection_checks import AI_PROVIDER_NAMES
from shortlist.server.services.settings.connection_trial import TrialSettings
from shortlist.server.services.setup.plex_reachability import PlexUnreachable, error_text
from shortlist.server.settings_store import DetachedSettings, SettingsStore


class ConnectionTestOut(PassthroughModel):
    """`message` is plain English either way: the success line, or a redacted failure the screens show as sent."""

    ok: bool
    message: str


def _origin_of(url: str) -> str:
    """``scheme://host[:port]`` of a configured address: no credentials, path or query string."""
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
    except ValueError:  # a stored port can be out of range or not a number
        host = ""
    return f"{parsed.scheme}://{host}{port}" if host and parsed.scheme else "the address you entered"


def unanswered(app: str, url: str) -> str:
    """The sentence for an app nothing came back from, naming the address's scheme and host only."""
    return f"{app} didn't answer at {_origin_of(url)}. Check the address and that it's running."


#: What each testable service is called in a failure, and the setting holding its address. No setting means a
#: hosted service with nothing for the owner to check.
TESTED_SERVICE = {
    "plex": ("Plex", "plex.url"),
    "tautulli": ("Tautulli", "tautulli.url"),
    "tmdb": ("TMDB", None),
    "radarr": ("Radarr", "requests.radarr.url"),
    "sonarr": ("Sonarr", "requests.sonarr.url"),
    "overseerr": ("Overseerr", "requests.overseerr.url"),
    "mdblist": ("MDBList", None),
    "trakt": ("Trakt", None),
    "exa": ("Exa", None),
    "searxng": ("SearXNG", "searxng.url"),
    "keenable": ("Keenable", None),
    "llm": ("The AI provider", None),
    "native_search": ("The AI provider", None),
    "notify": ("The notification address", None),
}

#: The tested services that are the owner's AI provider.
_AI_SERVICES = frozenset({"llm", "native_search"})
#: The AI SDKs' own names for "nothing came back". Matched by name so no SDK has to be imported to test Radarr.
_SDK_NO_ANSWER = frozenset({"APIConnectionError", "APITimeoutError"})


def _no_answer(error: Exception) -> bool:
    return (
        isinstance(
            error, httpx.TransportError | requests.ConnectionError | requests.Timeout | ConnectionError | TimeoutError
        )
        or type(error).__name__ in _SDK_NO_ANSWER
        # Our clients' bare report of a network failure: "Radarr unreachable (ConnectError)".
        or (isinstance(error, RuntimeError) and "unreachable (" in str(error))
    )


def _key_refused(error: Exception) -> bool:
    """Whether a service other than an AI provider refused the key; `advice_for` says it of those."""
    return (
        status_of(error) in (401, 403)
        or isinstance(error, PlexUnauthorized)
        or re.search(r"API error HTTP 40[13]", str(error)) is not None
    )


#: Where a JSON body starts: an object, or a list of them, with a quoted first key.
_BODY_START = re.compile(r"""(?:\[\s*)?\{\s*['"][^'"]{1,60}['"]\s*:""")
#: The sentence inside a body. A backslash matches only as an escape, or a cut-off body takes exponential time.
_BODY_MESSAGE = re.compile(r"""['"](?:message|errorMessage|error)['"]\s*:\s*(['"])((?:\\.|(?!\1)[^\\])*)\1""")


def without_body(text: str) -> str:
    """``text`` with any JSON body replaced by the message inside it, so no screen shows raw JSON."""
    body = _BODY_START.search(text)
    if body is None:
        return text
    start, end = body.start(), max(text.rfind("}"), text.rfind("]")) + 1
    if end <= start:
        end = len(text)
    said = _BODY_MESSAGE.search(text, start, end)
    message = re.sub(r"\\(.)", r"\1", said.group(2).replace("\\n", " ")) if said else ""
    return f"{text[:start]}{message}{text[end:]}".strip(" -:")


def failure_sentence(service: str, url: str, error: Exception, provider: str = "", hosted_name: str = "") -> str:
    """A failed connection test as a finished sentence, safe to show: no class names, no credentials.

    Messages our own clients wrote are kept as they are, because they often carry the fix.

    ``hosted_name`` names a hosted AI service reached as an ``openai_compatible`` server, such as OpenRouter.
    """
    name, _ = TESTED_SERVICE[service]
    if isinstance(error, PlexUnreachable):
        return str(error)
    if service not in _AI_SERVICES:
        hosted_name = ""
    name = hosted_name or name
    if _no_answer(error):
        return unanswered(name, url) if url else f"{name} didn't answer. Check the connection, then test it again."
    if service in _AI_SERVICES:
        advice = advice_for(error)
        if advice == KEY_REFUSED:
            refused_by = hosted_name or AI_PROVIDER_NAMES.get(provider, name)
            return f"{refused_by} refused the key. Check it, then test it again."
        if advice in (NO_CREDIT, LIMIT_REACHED, NO_SUCH_MODEL):
            return advice
        if provider == "openai_compatible" and not hosted_name and status_of(error) == 404:
            return "Nothing found at that address. Check the server URL."
    text = without_body(redact(str(error)))
    if service not in _AI_SERVICES and _key_refused(error):
        return f"{name} refused the key. Check it, then test it again." + (f" It said: {text}" if text else "")
    if not text and str(error).strip():
        return f"{name} returned an error. Check it, then test it again."
    return text or error_text(error)


async def run_connection_test(
    state: State,
    service: str,
    probe: Callable[[str, DetachedSettings], str],
    *,
    trial: TrialSettings | None = None,
) -> dict:
    """Run ``probe`` for one testable service.

    Args:
        state: The app state.
        service: One of ``TESTABLE_SERVICES``.
        probe: ``connection_checks.probe_connection``, passed in by the router.

        trial: Unsaved settings to test in place of the saved ones. Nothing of theirs is logged.

    Returns:
        ``{"ok": bool, "message": str}``, the message plain English either way.
    """

    def run() -> str:
        # Reads one setting at a time: only the tested service's secret is decrypted, and no database
        # connection is held while the service answers.
        return probe(service, trial or DetachedSettings(state.sessions, state.secrets, state=state))

    try:
        message = await asyncio.get_running_loop().run_in_executor(None, run)
        return {"ok": True, "message": message}
    except HTTPException:
        raise
    except Exception as e:
        said = "not logged for unsaved settings" if trial else redact(str(e))
        logger.warning("{} connection test failed ({}): {}", service, type(e).__name__, said)
        address_key = TESTED_SERVICE[service][1]
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            read = trial.get if trial else store.get
            url = str(read(address_key) or "") if address_key else ""
            provider = str(read("curator.provider") or "")
            via_openrouter = provider == "openai_compatible" and is_openrouter(
                str(read("curator.openai_base_url") or "")
            )
        hosted_name = "OpenRouter" if via_openrouter else ""
        # plexapi/PMS exceptions can embed the tokened request URL, so the sentence is redacted
        # (plex-safety rule 9: tokens never leave the box, even in an error string).
        message = failure_sentence(service, url, e, provider, hosted_name)
        if trial and (key := str(trial.get("curator.api_key"))):
            message = message.replace(key, "•••••")
        return {"ok": False, "message": message}
