"""What may use the owner's ChatGPT plan, and the only place a client for it is built.

One person's plan must not serve another person's requests, and nobody else's activity may start one
(https://openai.com/policies/sign-in-with-chatgpt-terms/). So a caller says what a call is for, and anything not
listed here keeps the provider path. The plan is never a ``curator.provider`` value.
"""

from __future__ import annotations

from enum import StrEnum
from functools import partial

from shortlist.engine.curator.base import PlanError
from shortlist.engine.curator.chatgpt import SIGN_IN_AGAIN, ChatGPTCurator
from shortlist.server.services.chatgpt import tokens
from shortlist.server.settings_store import SettingsStore


class PlanUse(StrEnum):
    #: The owner's own question, or a connection check they pressed.
    ASK = "ask"
    #: A list for everyone that the owner asked for now.
    OWNER_LIST = "owner_list"
    #: A list for everyone made on a schedule. Needs the owner's consent.
    SCHEDULED_LIST = "scheduled_list"


def plan_use(scope: str, cause: str, *, by_api_token: bool = False) -> PlanUse | None:
    """What an AI row's list counts as, or None when it may not use the plan.

    A script calling with the API token is not the owner pressing a button, so it needs the consent a schedule does.
    """
    if scope != "everyone":
        return None
    if cause == "schedule" or (by_api_token and cause in ("owner", "try")):
        return PlanUse.SCHEDULED_LIST
    if cause in ("owner", "try"):
        return PlanUse.OWNER_LIST
    return None


def _status(state) -> str:
    with state.sessions() as session:
        return tokens.connection_status(SettingsStore(session, state.secrets))


def connected(state) -> bool:
    return _status(state) == tokens.CONNECTED


def signed_in(state) -> bool:
    """Whether the owner chose to use their plan, even if ChatGPT has since ended the sign-in."""
    return _status(state) != tokens.SIGNED_OUT


def _allows_scheduled(store: SettingsStore) -> bool:
    return bool((store.get(tokens.CONSENT_KEY) or {}).get("background"))


def scheduled_allowed(state) -> bool:
    """Whether the owner lets scheduled rows for everyone use the plan."""
    with state.sessions() as session:
        return _allows_scheduled(SettingsStore(session, state.secrets))


def makes_scheduled_lists(store: SettingsStore) -> bool:
    """Whether the plan, and never the API key, makes an AI row's scheduled lists for everyone.

    The answer `plan_curator` gives for `PlanUse.SCHEDULED_LIST`, without reading the token. Also true once ChatGPT
    ends the sign-in: those lists then stop until the owner signs in again.
    """
    return store.has_secret(tokens.CONNECTION_KEY) and _allows_scheduled(store)


def plan_curator(state, use: PlanUse) -> ChatGPTCurator | None:
    """A client for the owner's plan, or None when they never signed in or ``use`` is not allowed.

    Touches no network.

    Raises:
        PlanError: ChatGPT ended the sign-in. The caller says so, and must not use the API key instead: that would
            send what the owner agreed to share with ChatGPT to another company, and bill them for it.
    """
    if not isinstance(use, PlanUse):
        return None
    status = _status(state)
    if status == tokens.SIGNED_OUT or (use is PlanUse.SCHEDULED_LIST and not scheduled_allowed(state)):
        return None
    if status != tokens.CONNECTED:
        raise PlanError(SIGN_IN_AGAIN)
    with state.sessions() as session:
        model = str(SettingsStore(session, state.secrets).get(tokens.MODEL_KEY) or "")
    return ChatGPTCurator(partial(tokens.access_token, state), model)
