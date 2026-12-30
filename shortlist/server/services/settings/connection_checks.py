"""The Test button's probe of each saved service connection, in two sets.

``READ_ONLY_PROBES`` only reads, so the assistant may run them too. ``OWNER_ONLY_PROBES`` spend the owner's
money or send a real message, so only the Test button runs them.
"""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from shortlist.server.settings_store import DetachedSettings, SettingsStore

#: What the owner calls each AI provider, to start a sentence with.
AI_PROVIDER_NAMES = {
    "anthropic": "Claude",
    "openai": "OpenAI",
    "google": "Gemini",
    "openai_compatible": "The AI server",
    "plan": "Your AI plan",
}

READ_ONLY_PROBES = frozenset({"plex", "tautulli", "tmdb", "radarr", "sonarr", "overseerr", "mdblist", "trakt"})


def app_address(get: Callable[[str], object], prefix: str) -> tuple[str, str]:
    """The ``(url, api key)`` saved under a ``requests.*`` app prefix; empty strings when unset."""
    return (get(f"{prefix}.url") or "").strip(), get(f"{prefix}.apikey") or ""


def probe_read_only_connection(service: str, get: Callable[[str], object]) -> str:
    """Perform a named API read with values from an owner-controlled settings snapshot.

    Provider generation, paid search and notification delivery have deliberately separate paths.
    """
    if service == "plex":
        from shortlist.engine.clients.plex_pms import PlexClient
        from shortlist.server.services.setup.plex_reachability import explained

        url = get("plex.url")
        with explained(url):
            plex = PlexClient(url, get("plex.token"))
        return f"Connected to {plex.server_name} (Plex Media Server {plex.version})"
    if service == "tautulli":
        from shortlist.engine.clients.tautulli import TautulliClient

        TautulliClient(get("tautulli.url"), get("tautulli.apikey")).ping()
        return "Tautulli responded"
    if service == "tmdb":
        from shortlist.engine.clients.tmdb import TmdbClient

        return TmdbClient(get("tmdb.apikey")).ping()
    if service in ("radarr", "sonarr"):
        from shortlist.engine.clients.arr import make_arr_client
        from shortlist.engine.models import ArrTarget

        url, api_key = app_address(get, f"requests.{service}")
        if not url or not api_key:
            raise RuntimeError(f"{service.title()} URL and API key are both required")
        return make_arr_client(
            service, ArrTarget(url=url, api_key=api_key, quality_profile_id=0, root_folder="")
        ).ping()
    if service == "overseerr":
        from shortlist.engine.clients.seerr import SeerrClient
        from shortlist.engine.models import SeerrTarget

        url, api_key = app_address(get, "requests.overseerr")
        if not url or not api_key:
            raise RuntimeError("Overseerr URL and API key are both required")
        return SeerrClient(SeerrTarget(url=url, api_key=api_key)).ping()
    if service == "mdblist":
        from shortlist.engine.clients.mdblist import MdbListClient

        api_key = get("requests.mdblist.apikey") or ""
        if not api_key:
            raise RuntimeError("An MDBList API key is required for IMDb/Trakt/RT/Metacritic ratings")
        return MdbListClient(api_key).ping()
    if service == "trakt":
        from shortlist.engine.clients.trakt import TraktClient

        client_id = get("trakt.client_id") or ""
        if not client_id:
            raise RuntimeError("A Trakt API key (client id) is required")
        return TraktClient(client_id).ping()
    raise ValueError("This connection has no non-generating read-only probe.")


def _probe_exa(store: SettingsStore | DetachedSettings) -> str:
    from shortlist.engine.clients.search import EXA_SEARCH_TYPES, ExaClient

    api_key = store.get("exa.apikey") or ""
    if not api_key:
        raise RuntimeError("An Exa API key is required for AI web search")
    # Ping on the CHEAPEST OFFERED mode, whatever the configured one: Test should answer in a couple of
    # seconds and cost as little as possible, and proving the key is the only thing this button claims to do.
    #
    # Taken from EXA_SEARCH_TYPES rather than named literally: a literal for a dropped mode is clamped by
    # `ExaClient` to the DEFAULT, so every auto-test on the Settings page would silently run `deep-lite` at
    # 1.7x the price.
    return ExaClient(api_key, search_type=EXA_SEARCH_TYPES[0]).ping()


def _saved_curator(store: SettingsStore | DetachedSettings, *, agent: bool = False):
    from shortlist.engine.curator.null import NullCurator
    from shortlist.server.services.runs.context_builder import saved_curator

    state = getattr(store, "state", None)
    return saved_curator(state, get=store.get, agent=agent, owner=True) or NullCurator()


# A throwaway profile for the `native_search` probe: `build_web_prompt` reads only `.history` (via
# `taste_summary`), and an empty one asks for "well-reviewed titles to watch right now" — enough to
# prove the provider's web-search tool actually runs, without needing a real user.
_PROBE_PROFILE = SimpleNamespace(history=[])


def _probe_native_search(store: SettingsStore | DetachedSettings) -> str:
    """A REAL web search, not a capability lookup.

    `supports_native_web_search` says the provider offers the tool; it cannot say this account's plan or
    model may use it. When it may not, the call fails at run time, logs a warning and returns no titles, so
    the source silently contributes nothing every night and nothing in the UI says so. One small live call
    at setup is what turns that into an answer.
    """
    from shortlist.engine.curator.base import CuratorError

    curator = _saved_curator(store)
    if not curator.supports_native_web_search:
        raise RuntimeError(
            "This AI provider cannot search the web on its own. Only Claude and GPT can. "
            "Choose Exa, SearXNG or Keenable as the search backend, or change provider."
        )
    try:
        found = curator.recommend_web(_PROBE_PROFILE, [], 3)
    except CuratorError as e:
        # A plain completion tells a dead provider (a revoked key, a bad model, no outbound route)
        # from one that only refuses the web-search tool: if the ping raises, THAT is what to
        # report. Blaming the tool would send someone with an expired key off to sign up for a
        # paid search vendor, on the one button meant to diagnose them.
        curator.ping()
        raise RuntimeError(
            f"The provider answered, but its web search failed ({e}). That usually means the "
            "account's plan or model can't use the web-search tool. Choose Exa, SearXNG or "
            "Keenable as the search backend instead, or switch to a model that can."
        ) from None
    if not found:
        raise RuntimeError(
            "The provider answered, but its web search returned no titles. That usually "
            "means the account's plan or model can't use the web-search tool. Choose Exa, "
            "SearXNG or Keenable as the search backend instead, or switch to a model that can."
        )
    if store.get("curator.provider") == "google":  # See `GoogleCurator.recommend_web`.
        return f"ok. Gemini named {len(found)} titles from what it already knows, without searching the web"
    return f"ok. The provider's own web search returned {len(found)} titles"


def _probe_notify(store: SettingsStore | DetachedSettings) -> str:
    """The one test that is not a ping: it really posts a message.

    A test button that exercised its own private send path would prove nothing about the 3am one. Same
    `deliver`, same body builder, same settings; only the trigger differs.
    """
    from shortlist.server.services import notify

    return notify.deliver(store, notify.sample_item())


def _probe_searxng(store: SettingsStore | DetachedSettings) -> str:
    from shortlist.engine.clients.search import SearxngClient

    url = (store.get("searxng.url") or "").strip()
    if not url:
        raise RuntimeError("A SearXNG address is required for local AI web search")
    return SearxngClient(
        url, username=store.get("searxng.username") or "", password=store.get("searxng.password") or ""
    ).ping()


def _probe_keenable(store: SettingsStore | DetachedSettings) -> str:
    from shortlist.engine.clients.search import KeenableClient

    return KeenableClient(store.get("keenable.apikey") or "").ping()


def _probe_llm(store: SettingsStore | DetachedSettings) -> str:
    curator = _saved_curator(store)
    if curator.can_complete:
        if curator.ping_is_status:
            status = curator.ping()
            if store.get("curator.agent_model"):
                agent = _saved_curator(store, agent=True).ping()
                if agent != status:  # its own context warning
                    status += f" For AI rows that make new lists: {agent}"
            return status
        curator.ping()
        connected = f"{AI_PROVIDER_NAMES.get(store.get('curator.provider') or '', 'The AI')} is connected."
        if store.get("curator.agent_model"):
            _saved_curator(store, agent=True).ping()
            connected += " The model for AI rows that make new lists works too."
        return connected
    return "Built-in picker. There is no AI to test."


OWNER_ONLY_PROBES: dict[str, Callable[[SettingsStore], str]] = {
    "exa": _probe_exa,
    "native_search": _probe_native_search,
    "notify": _probe_notify,
    "searxng": _probe_searxng,
    "keenable": _probe_keenable,
    "llm": _probe_llm,
}

TESTABLE_SERVICES = READ_ONLY_PROBES | frozenset(OWNER_ONLY_PROBES)


def probe_connection(service: str, store: SettingsStore | DetachedSettings) -> str:
    """Run the Test button's probe for one of ``TESTABLE_SERVICES``; returns the success line."""
    if service in READ_ONLY_PROBES:
        return probe_read_only_connection(service, store.get)
    return OWNER_ONLY_PROBES[service](store)
