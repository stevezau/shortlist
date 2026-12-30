"""The AI plan the owner signed in to, and the only place a client for one is built, except to try a new sign-in.

A plan is what a person already pays a company for, such as ChatGPT Plus or Claude Max, used by signing in instead of
with an API key. It is the AI when ``curator.provider`` is "plan", and then does everything a provider does. Callers
reach it through `runs.context_builder.saved_curator`.

The owner has one plan at a time. It is used through its company's own program (`programs`). ChatGPT has a second way
for when its program can't be used: called directly, with the sign-in OpenAI offers to apps.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import partial

from shortlist.engine.curator import provider_configured
from shortlist.engine.curator.base import Curator, PlanError, PlanStopped, ThreadLocalTokenCounts
from shortlist.engine.curator.chatgpt import SIGN_IN_AGAIN, ChatGPTCurator, plan_models
from shortlist.server.services.chatgpt import tokens
from shortlist.server.services.plans import connection
from shortlist.server.services.plans.conversation import signed_out
from shortlist.server.services.plans.curator import ProgramCurator
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.settings_store import PLAN_PROVIDER, SettingsStore, put_plan_in_use

#: ChatGPT called directly. Through its program it is `CODEX`.
CHATGPT = "chatgpt"
NOT_SIGNED_IN = "Sign in to a plan first."


@dataclass(frozen=True)
class Plan:
    """The plan the owner signed in to."""

    #: `CHATGPT` or a program's id.
    id: str
    title: str
    #: False once the company ended the sign-in. The owner still chose it, so nothing else is used in its place.
    connected: bool
    account: str
    model: str
    #: It is the AI Shortlist uses.
    in_use: bool


def chosen_id(store: SettingsStore) -> str:
    """Which plan the owner signed in to, or "". Reads no secret, so an assistant's store can ask too."""
    if store.has_secret(tokens.CONNECTION_KEY):
        return CHATGPT
    program = connection.read(store)
    return "" if program is None else program.id


def saved_plan(store: SettingsStore) -> Plan | None:
    """The plan the owner signed in to, or None. Reads no token."""
    in_use = store.get("curator.provider") == PLAN_PROVIDER
    if chosen_id(store) == CHATGPT:
        return Plan(
            CHATGPT,
            "ChatGPT",
            tokens.connection_status(store) == tokens.CONNECTED,
            (store.get(tokens.CLIENT_KEY) or {}).get("email", ""),
            str(store.get(tokens.MODEL_KEY) or ""),
            in_use,
        )
    program = connection.read(store)
    if program is None:
        return None
    return Plan(program.id, program.program.title, not program.ended, program.account, program.model, in_use)


def plan_of(state) -> Plan | None:
    with state.sessions() as session:
        return saved_plan(SettingsStore(session, state.secrets))


def ai_ready(state) -> bool:
    """Whether there is an AI to ask: a provider, or a connected plan in use."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        provider = str(store.get("curator.provider") or "").strip().lower()
        if provider != PLAN_PROVIDER:
            return provider_configured(provider)
        plan = saved_plan(store)
        return plan is not None and plan.connected


def plan_curator(
    state, *, owner: bool = False, cancelled: Callable[[], bool] = lambda: False, within_s: float | None = None
) -> Curator | None:
    """A client for the owner's plan, or None when they never signed in. Touches no network.

    ``owner`` marks their own question, a test or a model list: it goes ahead of background work, and works for a
    plan that is signed in but not in use. ``cancelled`` stops a call that is still waiting for its turn, and
    ``within_s`` is how long all its calls may take together, from the first one: later ones are not sent.

    Raises:
        PlanError: the company ended the sign-in. The caller says so, and must not use another AI instead: that
            would send what the owner agreed to share with one company to another, and bill them for it.
    """
    plan = plan_of(state)
    if plan is None:
        return None

    began: float | None = None

    def still_wanted() -> bool:
        nonlocal began
        began = time.monotonic() if began is None else began
        if within_s is not None and time.monotonic() - began >= within_s:
            raise PlanStopped(f"Your {plan.title} plan took too long, so the rest was done without it.")
        now = plan_of(state)
        if now is None or (now.id, now.account) != (plan.id, plan.account):
            return False
        return owner or now.in_use

    if plan.id == CHATGPT:
        if not plan.connected:
            raise PlanError(SIGN_IN_AGAIN)

        def token(force: bool) -> str:
            if not still_wanted():
                raise PlanStopped("You changed the AI while this was going, so the rest was not sent to ChatGPT.")
            return tokens.access_token(state, force)

        return ChatGPTCurator(token, plan.model)
    program = PROGRAMS[plan.id]
    if not plan.connected:
        raise signed_out(program)
    place = connection.place_of(state, program)
    ended = partial(connection.mark_ended, state, program)
    return ProgramCurator(program, place, plan.model, ended, still_wanted, owner=owner, cancelled=cancelled)


class UnusablePlan(ThreadLocalTokenCounts):
    """What a run holds when the plan in use can't be asked. Every call fails with the reason, so it is reported like
    any AI provider that failed, and the run goes on."""

    name = PLAN_PROVIDER
    model = ""
    supports_native_web_search = False
    can_complete = True
    supports_tools = True
    ping_is_status = False

    def __init__(self, why: PlanError):
        self.stopped = str(why)

    def _fail(self, *_args, **_kwargs):
        raise PlanStopped(self.stopped)

    complete = converse = ping = recommend_web = _fail

    def list_models(self) -> Sequence[str]:
        return self._fail()


def _asking(state) -> Curator:
    """A client for the owner's own test or model list.

    Raises:
        PlanError: they are signed out, perhaps only just.
    """
    curator = plan_curator(state, owner=True)
    if curator is None:
        raise PlanError(NOT_SIGNED_IN)
    return curator


def test(state) -> None:
    """Ask the plan one word.

    Raises:
        PlanError: it can't be used, with the reason.
    """
    _asking(state).ping()


def models(state, plan: Plan) -> list[tuple[str, str]]:
    """The models ``plan`` offers as (id, name).

    Raises:
        PlanError: the company didn't give a list.
    """
    if plan.id == CHATGPT:
        return [(m["slug"], m["display_name"]) for m in plan_models(partial(tokens.access_token, state))]
    return [(name, name) for name in _asking(state).list_models()]


def choose(state, plan: Plan, *, model: str | None, use: bool = False) -> None:
    """Save the model unless it is None, and make ``plan`` the AI Shortlist uses if ``use``."""
    if model is not None:
        if plan.id == CHATGPT:
            with state.sessions() as session:
                SettingsStore(session, state.secrets).set(tokens.MODEL_KEY, model)
        else:
            connection.change(state, plan.id, lambda saved: replace(saved, model=model))
    if use:
        with state.sessions() as session:
            put_plan_in_use(SettingsStore(session, state.secrets))
            session.commit()


def sign_out(state) -> bool:
    """Forget the owner's plan. False when its company didn't confirm that the sign-in is over.

    When it was the AI in use, none is from now on.
    """
    told = connection.sign_out(state)
    revoked = tokens.sign_out(state) and told
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        if store.get("curator.provider") == PLAN_PROVIDER:
            store.set("curator.provider", "none")
    return revoked
