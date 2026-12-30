"""A connection may reach the exact endpoints configured now, never an alias or a stale one."""

from __future__ import annotations

import pytest

from shortlist.server.assistant.generation import paid_generation_access
from shortlist.server.assistant_auth.credentials import CredentialHasher
from shortlist.server.assistant_auth.destinations import configured_destinations
from shortlist.server.assistant_auth.policy import AuthorizationDenied, require_authorized
from shortlist.server.assistant_auth.repository import AssistantAuthRepository, require_current_grant_in_session
from shortlist.server.assistant_auth.types import Capability, ResourceSelection
from shortlist.server.db.models import Setting
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.settings_store import SettingsStore

PLAN_AT = {
    "codex": "https://chatgpt.com",
    "chatgpt": "https://api.openai.com/v1",
    "claude": "https://api.anthropic.com",
    "copilot": "https://api.githubcopilot.com",
    "grok": "https://api.x.ai",
    "google": "https://antigravity.google",
}


def test_configured_catalog_uses_exact_runtime_destinations_without_secrets(app_sessions) -> None:
    with app_sessions() as session:
        session.add_all(
            [
                Setting(key="curator.provider", value={"v": "openai"}),
                Setting(key="curator.api_key", value={"v": "ciphertext"}),
                Setting(key="exa.apikey", value={"v": "ciphertext"}),
                Setting(key="searxng.url", value={"v": "http://localhost:8080/search/"}),
                Setting(key="requests.radarr.url", value={"v": "http://localhost:7878/"}),
                Setting(key="requests.radarr.apikey", value={"v": "ciphertext"}),
                Setting(key="requests.sonarr.url", value={"v": "https://user:pass@example.com"}),
                Setting(key="requests.sonarr.apikey", value={"v": "ciphertext"}),
                Setting(key="plex.url", value={"v": "http://localhost:32400/"}),
                Setting(key="plex.token", value={"v": "ciphertext"}),
                Setting(key="tautulli.url", value={"v": "http://localhost:8181/"}),
                Setting(key="tautulli.apikey", value={"v": "ciphertext"}),
                Setting(key="tmdb.apikey", value={"v": "ciphertext"}),
                Setting(key="trakt.client_id", value={"v": "client-id"}),
                Setting(key="requests.mdblist.apikey", value={"v": "ciphertext"}),
            ]
        )
        session.commit()
        destinations = configured_destinations(session)

    # Sonarr's address carries a login, so it is not offered.
    assert destinations == {
        "https://api.openai.com/v1",
        "https://api.exa.ai",
        "http://localhost:8080/search",
        "http://localhost:7878",
        "http://localhost:32400",
        "http://localhost:8181",
        "https://api.themoviedb.org/3",
        "https://api.trakt.tv",
        "https://api.mdblist.com",
    }


@pytest.mark.parametrize("role", ["view", "manage"])
def test_a_connection_reaches_only_the_services_configured_in_each_transaction(app_sessions, role) -> None:
    repository = AssistantAuthRepository(app_sessions, CredentialHasher(b"p" * 32))
    grant = repository.create_grant(owner_account_id=42, client_id="local-client", name="Owner", access_role=role)
    credential = repository.issue_local_credential(grant.grant_id).take()
    assert grant.destination_ids == frozenset()

    with app_sessions() as session:
        session.add(Setting(key="searxng.url", value={"v": "http://localhost:8080"}))
        session.commit()
    fresh = repository.authenticate_local_credential(credential)
    assert fresh is not None
    require_authorized(
        fresh,
        [Capability.CONFIG_READ],
        ResourceSelection(destination_ids=frozenset({"http://localhost:8080"})),
    )
    with pytest.raises(AuthorizationDenied, match="destination"):
        require_authorized(
            fresh,
            [Capability.CONFIG_READ],
            ResourceSelection(destination_ids=frozenset({"https://unregistered.invalid"})),
        )
    with app_sessions() as session:
        session.get(Setting, "searxng.url").value = {"v": "http://localhost:8081"}
        session.commit()
    with app_sessions() as session:
        current = require_current_grant_in_session(session, fresh)
        assert current.destination_ids == {"http://localhost:8081"}
        session.delete(session.get(Setting, "searxng.url"))
        session.commit()
    assert repository.get_grant_context(grant.grant_id).destination_ids == frozenset()


def test_openai_is_offered_while_the_owner_is_signed_in_to_chatgpt(app_sessions) -> None:
    with app_sessions() as session:
        # The plan is the saved AI, but signed out it can call nothing.
        session.add(Setting(key="curator.provider", value={"v": "plan"}))
        session.commit()
        assert configured_destinations(session) == frozenset()

        session.add(Setting(key="chatgpt.connection", value={"v": "ciphertext"}))
        session.commit()
        assert configured_destinations(session) == {"https://api.openai.com/v1"}


@pytest.mark.parametrize("plan", ["chatgpt", *PROGRAMS])
def test_a_plan_is_offered_and_approved_at_its_own_company(app_sessions, plan) -> None:
    with app_sessions() as session:
        if plan == "chatgpt":
            session.add(Setting(key="chatgpt.connection", value={"v": "ciphertext"}))
        session.add(Setting(key="curator.provider", value={"v": "plan"}))
        # While ChatGPT is being replaced both are saved, and ChatGPT is still the one in use.
        session.add(Setting(key="plans.program", value={"v": {"id": "claude" if plan == "chatgpt" else plan}}))
        session.commit()

        assert configured_destinations(session) == {PLAN_AT[plan]}
        _, approved = paid_generation_access(SettingsStore(session), web_search=False)
        assert approved == {PLAN_AT[plan]}


def test_keenable_is_offered_only_while_it_is_the_chosen_search_backend(app_sessions) -> None:
    with app_sessions() as session:
        # A key alone is not a selection: Keenable stays out of the list until the owner picks it.
        session.add(Setting(key="keenable.apikey", value={"v": "ciphertext"}))
        session.add(Setting(key="llm_web.search_provider", value={"v": "native"}))
        session.commit()
        assert configured_destinations(session) == frozenset()

        session.get(Setting, "llm_web.search_provider").value = {"v": "keenable"}
        session.delete(session.get(Setting, "keenable.apikey"))  # keyless is a valid setup
        session.commit()
        assert configured_destinations(session) == {"https://api.keenable.ai"}


@pytest.mark.parametrize(
    ("provider", "address", "has_key", "offered"),
    [
        pytest.param("openai_compatible", "http://localhost:11434", False, "http://localhost:11434/v1", id="bare-host"),
        pytest.param("openai_compatible", "http://localhost:8000/v1", False, "http://localhost:8000/v1", id="keyless"),
        pytest.param("openai", "", False, None, id="openai-without-a-key"),
        pytest.param("none", "", True, None, id="switched-off-with-a-leftover-key"),
        pytest.param("openai_compatible", "", False, None, id="local-without-an-address"),
    ],
)
def test_the_ai_provider_is_offered_only_when_it_can_be_called(
    provider: str, address: str, has_key: bool, offered: str | None, app_sessions
) -> None:
    with app_sessions() as session:
        session.add(Setting(key="curator.provider", value={"v": provider}))
        session.add(Setting(key="curator.openai_base_url", value={"v": address}))
        if has_key:
            session.add(Setting(key="curator.api_key", value={"v": "ciphertext"}))
        session.commit()
        assert configured_destinations(session) == ({offered} if offered else set())
