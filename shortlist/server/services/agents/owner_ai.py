"""The AI for something the owner asks for now and reads themselves: their plan, else the provider they saved."""

from __future__ import annotations

from loguru import logger

from shortlist.engine.curator.base import Curator, PlanError
from shortlist.server.services.agents.lists import NO_PROVIDER
from shortlist.server.services.plans.plan import PlanUse, plan_curator
from shortlist.server.services.runs.context_builder import saved_curator
from shortlist.server.settings_store import SettingsStore


class NoOwnerAI(RuntimeError):
    """There is no AI to ask, as a sentence for the owner."""


def owner_curator(state) -> Curator:
    """The owner's AI. Only for a request made in the owner's own browser session: it can spend their plan.

    Raises:
        NoOwnerAI: none is connected, their plan's sign-in ended, or the saved settings don't work.
    """
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        try:
            curator = plan_curator(state, PlanUse.ASK) or saved_curator(store.get, agent=True)
        except PlanError as error:
            raise NoOwnerAI(str(error)) from None
        except Exception as error:
            logger.warning("the AI provider could not be set up ({})", type(error).__name__)
            raise NoOwnerAI("The AI provider settings are invalid. Check them in Settings.") from None
    if curator is None:
        raise NoOwnerAI(NO_PROVIDER)
    return curator
