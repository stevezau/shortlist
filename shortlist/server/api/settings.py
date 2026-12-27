"""Settings API: typed settings + connection tests (all re-testable in place)."""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Literal

import httpx
import requests
from fastapi import APIRouter, Depends, HTTPException, Request
from loguru import logger
from plexapi.exceptions import Unauthorized as PlexUnauthorized
from pydantic import Field

from shortlist.engine.clients.http_retry import redact
from shortlist.engine.curator.base import LIMIT_REACHED, NO_CREDIT, NO_SUCH_MODEL, advice_for
from shortlist.server.api.offload import service_error_detail, unanswered
from shortlist.server.auth import require_owner
from shortlist.server.net_guard import BlockedUrl, check_url
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel
from shortlist.server.services import jobs
from shortlist.server.services.audit import actor_of, add_audit
from shortlist.server.services.local_effects import apply_local_steps
from shortlist.server.services.settings.connection_checks import TESTABLE_SERVICES, probe_connection
from shortlist.server.services.settings.connection_choices import (
    AppNotConfigured,
    configured_arr_connection,
    configured_seerr_connection,
    read_arr_choices,
    read_curator_models,
)
from shortlist.server.services.settings.mutations import (
    SettingsMutation,
    ai_key_moves,
    apply_settings_in_session,
    plan_settings_in_session,
)
from shortlist.server.services.settings.validation import check_settings_change, reject_blocked_urls
from shortlist.server.services.setup.linked_server import SWITCH_SERVERS_HELP, linked_server, read_machine_id
from shortlist.server.services.setup.plex_reachability import PlexUnreachable, error_text
from shortlist.server.settings_store import (
    DEFAULTS,
    PRIVATE_KEYS,
    REDACTED_PLACEHOLDER,
    SECRET_KEYS,
    DetachedSettings,
    SettingsStore,
)

router = APIRouter(prefix="/settings", tags=["settings"], dependencies=[Depends(require_owner)])


class SettingsUpdate(StrictRequestModel):
    values: dict[str, object]
    #: Keys to put back on their built-in default. A key can't be in `values` too.
    resets: list[str] = Field(default_factory=list)


class CuratorModelsRequest(StrictRequestModel):
    """Optional live overrides from the settings form, so the model picker can list the provider being edited
    before it is saved.

    A blank field falls back to the saved setting. A redacted API key ("•••••") means use the saved key, which
    happens only for the saved provider and server address. The key is used only to build the client in memory
    and is never logged.
    """

    provider: str | None = None
    api_key: str | None = None
    ollama_url: str | None = None


async def _reject_a_different_server(state, values: dict[str, object]) -> None:
    """Refuse a `plex.url`/`plex.token` edit that points at a DIFFERENT Plex server.

    Everything Shortlist knows is scoped to one machine: which collection is whose (the delivery
    ledger), whose share filters were snapshotted before we touched them, which account is the owner.
    Silently repointing at another server leaves all of that describing a machine nobody is talking to
    — and the next reconcile would go looking for those collections on a server that never had them.

    Changing servers takes the replace action (`services/setup/server_replace`), which retires those records first,
    not a settings edit, so this says so instead of guessing.
    A read failure is NOT a rejection: the box may simply be down or the URL not reachable yet, and
    refusing to save a URL because it does not answer would make a broken connection unfixable.
    """
    if not (set(values) & {"plex.url", "plex.token"}):
        return
    with state.sessions() as session:
        server = linked_server(session)
        if server is None:
            return  # not linked yet — this IS the link, and setup owns that path
        store = SettingsStore(session, state.secrets)
        # ``values`` are already trimmed: with a trailing space the probe cannot parse the address, reads that
        # as "unreachable" and lets a different server through.
        url = str(values.get("plex.url") or store.get("plex.url") or "")
        token = values.get("plex.token")
        if token in (None, REDACTED_PLACEHOLDER):
            # One this secret.key cannot read can't be probed with, and must not stop a new address being saved.
            token = store.readable_secret("plex.token")
        token = str(token or "")
    if not url or not token:
        return

    def probe() -> str | None:
        try:
            # No redirects: the address guard passed this host, not wherever it might send us.
            return read_machine_id(url, token, follow_redirects=False)
        except Exception as e:
            logger.info("could not read the machine id while saving Plex settings ({})", type(e).__name__)
            return None

    machine_id = await asyncio.get_running_loop().run_in_executor(None, probe)
    if machine_id and machine_id != server.machine_id:
        raise HTTPException(
            status_code=409,
            detail=f"That is a different Plex server. {SWITCH_SERVERS_HELP}",
        )


class SettingsOut(PassthroughModel):
    """The whole settings store as a flat map, for example `{"row.size": 15, "plex.url": "…"}`. Secrets are
    redacted to "•••••".
    """

    # Declares no fields on purpose: the keys are settings_store.KNOWN_KEYS, and listing them here would be a
    # second copy that goes stale. extra="allow" passes every key through.


@router.get("", response_model=SettingsOut)
def get_settings(request: Request) -> dict:
    with request.app.state.sessions() as session:
        return SettingsStore(session, request.app.state.secrets).all_public()


@router.get("/defaults", response_model=SettingsOut)
def get_setting_defaults() -> dict:
    """Every setting's built-in default, so the page can mark one the owner has changed.

    Secrets and private keys are left out: a default carries no credential, and what is stored under
    those keys is never this endpoint's to say.
    """
    return {key: value for key, value in DEFAULTS.items() if key not in PRIVATE_KEYS and key not in SECRET_KEYS}


@router.put("", response_model=SettingsOut)
async def put_settings(
    update: SettingsUpdate,
    request: Request,
    # `Annotated`, not `= Depends(...)`: ruff's B008 refuses a call in a default. Declaring the
    # router's own dependency again is free — FastAPI caches it per request, so `require_owner`
    # authenticates once and this just receives what it returned.
    auth: Annotated[dict, Depends(require_owner)],
) -> dict:
    from shortlist.server.services.convergence import queue_convergence_in_session

    state = request.app.state
    resets = tuple(update.resets)

    def checked() -> dict:
        with state.sessions() as session:
            values = check_settings_change(SettingsStore(session, state.secrets), update.values, resets)
        reject_blocked_urls(values)
        return values

    # In a thread: the address guard resolves host names, and a slow resolver must not stall the loop. Checked
    # before the probe below, which fetches the address.
    values = await asyncio.to_thread(checked)
    await _reject_a_different_server(state, values)

    def save() -> tuple[bool, SettingsMutation, dict]:
        with state.sessions() as session:
            mutation = plan_settings_in_session(session, state.secrets, values, resets=resets)
            apply_settings_in_session(session, state.secrets, mutation)
            if mutation.changed:
                add_audit(session, "settings.change", "info", changed=mutation.changed, actor=actor_of(auth, request))
            job = None
            if mutation.steps:
                job = queue_convergence_in_session(session, list(mutation.steps), domain="settings")
            session.commit()
            return job is not None, mutation, SettingsStore(session, state.secrets).all_public()

    needs_drain, mutation, result = await asyncio.to_thread(save)
    apply_local_steps(state, mutation.steps)
    if "requests.display_language" in mutation.changed:
        # Two TMDB reads per listed request, and `drain_now` waits for every queued job, whatever else changed.
        jobs.drain_in_background(state, "request card language changed")
    elif needs_drain:
        await jobs.drain_briefly(state, "settings changed")
    return result


class ConnectionTestOut(PassthroughModel):
    """`message` is plain English either way: the success line, or a redacted failure the screens show as sent."""

    ok: bool
    message: str


#: What each testable service is called in a failure, and the setting holding its address. No setting means a
#: hosted service with nothing for the owner to check.
_TESTED_SERVICE = {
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

#: The tested services that are the owner's AI provider, and each provider's name as the screens say it.
_AI_SERVICES = frozenset({"llm", "native_search"})
_AI_PROVIDER_NAMES = {
    "anthropic": "Claude",
    "openai": "OpenAI",
    "google": "Gemini",
    "openai_compatible": "The AI server",
}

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


def _status_of(error: Exception) -> int | None:
    return getattr(error, "status_code", None) or getattr(getattr(error, "response", None), "status_code", None)


def _key_refused(error: Exception) -> bool:
    status = _status_of(error)
    return (
        status in (401, 403)
        # Google's SDK calls the status `code`, and answers a wrong key with a 400 that names this reason.
        or getattr(error, "code", None) in (401, 403)
        or "API_KEY_INVALID" in str(error)
        or isinstance(error, PlexUnauthorized)
        or re.search(r"API error HTTP 40[13]", str(error)) is not None
    )


#: Where a JSON body starts: an object, or a list of them, with a quoted first key.
_BODY_START = re.compile(r"""(?:\[\s*)?\{\s*['"][^'"]{1,60}['"]\s*:""")
#: The sentence inside a body. A backslash matches only as an escape, or a cut-off body takes exponential time.
_BODY_MESSAGE = re.compile(r"""['"](?:message|errorMessage|error)['"]\s*:\s*(['"])((?:\\.|(?!\1)[^\\])*)\1""")


def _without_body(text: str) -> str:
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


def _test_failure(service: str, url: str, error: Exception, provider: str = "") -> str:
    """A failed connection test as a finished sentence, safe to show: no class names, no credentials.

    Messages our own clients wrote are kept as they are, because they often carry the fix.
    """
    name, _ = _TESTED_SERVICE[service]
    if isinstance(error, PlexUnreachable):
        return str(error)
    if _no_answer(error):
        return unanswered(name, url) if url else f"{name} didn't answer. Check the connection and press Test."
    if service in _AI_SERVICES and (advice := advice_for(error)) in (NO_CREDIT, LIMIT_REACHED, NO_SUCH_MODEL):
        return advice
    status = _status_of(error)
    if service in _AI_SERVICES and provider == "openai_compatible" and status == 404:
        return "Nothing found at that address. Check the server URL."
    text = _without_body(redact(str(error)))
    if _key_refused(error):
        if service in _AI_SERVICES:
            return f"{_AI_PROVIDER_NAMES.get(provider, name)} refused the key. Check it, then press Test."
        return f"{name} refused the key. Check it and press Test." + (f" It said: {text}" if text else "")
    if not text and str(error).strip():
        return f"{name} returned an error. Check it, then press Test."
    return text or error_text(error)


@router.post("/test/{service}", response_model=ConnectionTestOut)
async def test_connection(service: str, request: Request) -> dict:
    """One tiny call per service; returns plain-English ok/error (design: everything re-testable)."""
    state = request.app.state
    if service not in TESTABLE_SERVICES:
        raise HTTPException(status_code=404, detail=f"unknown service {service!r}")

    def probe() -> str:
        # Reads one setting at a time: only the tested service's secret is decrypted, and no database
        # connection is held while the service answers.
        return probe_connection(service, DetachedSettings(state.sessions, state.secrets))

    try:
        message = await asyncio.get_running_loop().run_in_executor(None, probe)
        return {"ok": True, "message": message}
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("{} connection test failed ({}): {}", service, type(e).__name__, redact(str(e)))
        address_key = _TESTED_SERVICE[service][1]
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            url = str(store.get(address_key) or "") if address_key else ""
            provider = str(store.get("curator.provider") or "")
        # plexapi/PMS exceptions can embed the tokened request URL, so the sentence is redacted
        # (plex-safety rule 9: tokens never leave the box, even in an error string).
        return {"ok": False, "message": _test_failure(service, url, e, provider)}


class QualityProfileOut(PassthroughModel):
    id: int
    name: str


class RootFolderOut(PassthroughModel):
    id: int
    path: str


class ArrOptionsOut(PassthroughModel):
    quality_profiles: list[QualityProfileOut]
    root_folders: list[RootFolderOut]


@router.get("/arr/{service}/options", response_model=ArrOptionsOut)
async def arr_options(service: str, request: Request) -> dict:
    """Quality profiles + root folders for a connected Sonarr/Radarr, so the UI offers dropdowns
    rather than asking a non-technical owner to hunt down numeric profile ids and server paths."""
    if service not in ("radarr", "sonarr"):
        raise HTTPException(status_code=404, detail=f"unknown service {service!r}")
    state = request.app.state
    try:
        connection = configured_arr_connection(state, service)
    except AppNotConfigured as error:
        raise HTTPException(status_code=409, detail=str(error)) from error

    try:
        return await asyncio.get_running_loop().run_in_executor(None, read_arr_choices, service, connection)
    except Exception as e:
        raise HTTPException(status_code=502, detail=service_error_detail(service.title(), connection.url, e)) from e


class SeerrUserOut(PassthroughModel):
    id: int
    name: str
    # Whether this account's requests skip Overseerr's own approval queue. The screen needs it to say
    # what picking the account will actually DO, rather than leaving the owner to find out later.
    auto_approve_movies: bool = False
    auto_approve_tv: bool = False
    # True for a real person on the server, false for a local account made inside Overseerr. Drives
    # the grouping in the picker — see the note on `is_plex_user` in the client.
    is_plex_user: bool = False
    # The Plex account this Overseerr account signs in as (None for a local account).
    plex_id: int | None = None


class SeerrOptionsOut(PassthroughModel):
    users: list[SeerrUserOut]
    # Which of those accounts the API key itself is, so the UI can resolve "Server default" to a real
    # row and say whether it approves. None when the instance would not say.
    default_user_id: int | None = None


@router.get("/overseerr/options", response_model=SeerrOptionsOut)
async def overseerr_options(request: Request) -> dict:
    """The instance's accounts, so the UI can offer a "request as" dropdown.

    Quality profiles and root folders are managed in Overseerr, so the only choice left to Shortlist is
    whose name the request goes out under.
    """
    # Counterpart of arr_options, much smaller.
    state = request.app.state
    try:
        connection = configured_seerr_connection(state)
    except AppNotConfigured as error:
        raise HTTPException(status_code=409, detail=str(error)) from error

    def fetch() -> dict:
        from shortlist.engine.clients.seerr import SeerrClient
        from shortlist.engine.models import SeerrTarget

        client = SeerrClient(SeerrTarget(url=connection.url, api_key=connection.api_key))
        return {"users": client.users(), "default_user_id": client.whoami()}

    try:
        return await asyncio.get_running_loop().run_in_executor(None, fetch)
    except Exception as e:
        raise HTTPException(status_code=502, detail=service_error_detail("Overseerr", connection.url, e)) from e


class CuratorModelsOut(PassthroughModel):
    """The provider the listing was made for (so a stale reply can be told apart from a live one),
    and its model ids. Best-effort: `models` is empty when the provider cannot be asked."""

    provider: str
    models: list[str]
    availability: Literal["available", "disabled", "unavailable"]


@router.post("/curator/models", response_model=CuratorModelsOut)
async def curator_models(request: Request, body: CuratorModelsRequest | None = None) -> dict:
    """Model ids an AI provider offers, for the model picker.

    Lists the provider being edited. The request may carry the unsaved provider and key or URL from the
    settings form, so the dropdown updates as the form changes. A blank field falls back to the saved
    setting, and a redacted key means use the saved key. The saved key is used only for the saved provider and
    server address. The key builds the client in memory only and is never logged.

    Best effort: a list that can't be read still answers 200 with no models and `availability: "unavailable"`,
    and the model can be typed. `disabled` means there is no AI provider to ask.
    """
    # Only the exception class is logged, since an SDK can embed the key in error text.
    from shortlist.server.services.runs.context_builder import curator_kwargs

    body = body or CuratorModelsRequest()
    # The SSRF guard runs when these URLs are SAVED, and this endpoint fetches one WITHOUT saving it
    # — so the "one place to keep right" that `FETCHED_URL_KEYS` documents had a second door. Owner
    # -gated, so not a drive-by, but it defeated a control this codebase deliberately built.
    if body.ollama_url:
        try:
            await asyncio.to_thread(check_url, body.ollama_url, what="The AI server URL")
        except BlockedUrl as e:
            raise HTTPException(422, str(e)) from e
    overrides = {
        "curator.provider": body.provider,
        "curator.api_key": body.api_key,
        # The request's field keeps its older name; renaming it would break API clients.
        "curator.openai_base_url": body.ollama_url,
    }
    state = request.app.state
    with state.sessions() as session:
        saved = SettingsStore(session, state.secrets).get

        def typed_or_saved(key: str) -> object:
            # A supplied override wins, except the redacted placeholder which means "the saved key".
            override = overrides.get(key)
            if override and override != REDACTED_PLACEHOLDER:
                return override
            return saved(key)

        typed_key = body.api_key if body.api_key != REDACTED_PLACEHOLDER else ""
        key_moved = not typed_key and ai_key_moves(saved, typed_or_saved)

        def get(key: str) -> object:
            return None if key == "curator.api_key" and key_moved else typed_or_saved(key)

        provider = (get("curator.provider") or DEFAULTS["curator.provider"]).lower()
        kwargs = curator_kwargs(get)
    choices = await asyncio.get_running_loop().run_in_executor(None, read_curator_models, provider, kwargs)
    return {"provider": provider, "models": choices.models, "availability": choices.availability}
