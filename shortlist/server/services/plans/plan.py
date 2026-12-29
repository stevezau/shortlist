"""What may use the owner's AI plan, and the only place a client for one is built, except to try a new sign-in.

A plan is what a person already pays a company for, such as ChatGPT Plus or Claude Max, used by signing in instead of
with an API key. One person's plan must not serve another person's requests, and nobody else's activity may start one
(https://openai.com/policies/sign-in-with-chatgpt-terms/, and the other companies' terms say the same). So a caller says
what a call is for, and anything not listed here keeps the provider path. A plan is never a ``curator.provider`` value.

The owner has one plan at a time. It is used through its company's own program (`programs`). ChatGPT has a second way
for when its program can't be used: called directly, with the sign-in OpenAI offers to apps.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from functools import partial

from shortlist.engine.curator.base import Curator, PlanError
from shortlist.engine.curator.chatgpt import SIGN_IN_AGAIN, ChatGPTCurator, plan_models
from shortlist.server.services.chatgpt import tokens
from shortlist.server.services.plans import connection
from shortlist.server.services.plans.conversation import signed_out
from shortlist.server.services.plans.curator import ProgramCurator
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.settings_store import SettingsStore

#: ChatGPT called directly. Through its program it is `CODEX`.
CHATGPT = "chatgpt"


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
    #: The owner lets scheduled rows for everyone use it.
    background: bool
    #: They did, until somebody signed in again. Scheduled rows wait for their answer.
    undecided: bool = False


def chosen_id(store: SettingsStore) -> str:
    """Which plan the owner signed in to, or "". Reads no secret, so an assistant's store can ask too."""
    if store.has_secret(tokens.CONNECTION_KEY):
        return CHATGPT
    program = connection.read(store)
    return "" if program is None else program.id


def saved_plan(store: SettingsStore) -> Plan | None:
    """The plan the owner signed in to, or None. Reads no token."""
    if chosen_id(store) == CHATGPT:
        status = tokens.connection_status(store)
        consent = store.get(tokens.CONSENT_KEY) or {}
        return Plan(
            CHATGPT,
            "ChatGPT",
            status == tokens.CONNECTED,
            (store.get(tokens.CLIENT_KEY) or {}).get("email", ""),
            str(store.get(tokens.MODEL_KEY) or ""),
            bool(consent.get("background")),
            bool(consent.get("undecided")),
        )
    program = connection.read(store)
    if program is None:
        return None
    return Plan(
        program.id,
        program.program.title,
        not program.ended,
        program.account,
        program.model,
        program.background,
        program.undecided,
    )


def plan_of(state) -> Plan | None:
    with state.sessions() as session:
        return saved_plan(SettingsStore(session, state.secrets))


def connected(state) -> bool:
    plan = plan_of(state)
    return plan is not None and plan.connected


def signed_in(state) -> bool:
    """Whether the owner chose to use their plan, even if its company has since ended the sign-in."""
    return plan_of(state) is not None


def scheduled_allowed(state) -> bool:
    """Whether the owner lets scheduled rows for everyone use the plan."""
    plan = plan_of(state)
    return plan is not None and plan.background and not plan.undecided


def makes_scheduled_lists(store: SettingsStore) -> bool:
    """Whether the plan, and never the API key, makes an AI row's scheduled lists for everyone.

    The answer `plan_curator` gives for `PlanUse.SCHEDULED_LIST`. Also true while it answers with an error: those
    lists then stop until the owner signs in again, or says whether they may use the plan.
    """
    if chosen_id(store) == CHATGPT:  # Not `saved_plan`: an assistant's store can't read secrets.
        consent = store.get(tokens.CONSENT_KEY) or {}
        return bool(consent.get("background") or consent.get("undecided"))
    program = connection.read(store)
    return program is not None and (program.background or program.undecided)


def plan_curator(state, use: PlanUse) -> Curator | None:
    """A client for the owner's plan, or None when they never signed in or ``use`` is not allowed.

    Touches no network.

    Raises:
        PlanError: the company ended the sign-in, or the owner must say again whether scheduled rows may use it. The
            caller says so, and must not use the API key instead: that would send what the owner agreed to share with
            one company to another, and bill them for it.
    """
    if not isinstance(use, PlanUse):
        return None
    plan = plan_of(state)
    if plan is None:
        return None
    if use is PlanUse.SCHEDULED_LIST:
        if plan.undecided:
            raise PlanError(
                f"Scheduled rows are waiting. Say in Settings, Connections whether they may use your {plan.title} plan."
            )
        if not plan.background:
            return None
    if plan.id == CHATGPT:
        if not plan.connected:
            raise PlanError(SIGN_IN_AGAIN)
        return ChatGPTCurator(partial(tokens.access_token, state), plan.model)
    program = PROGRAMS[plan.id]
    if not plan.connected:
        raise signed_out(program)
    place = connection.place_of(state, program)

    def still_wanted() -> bool:
        now = plan_of(state)
        same = now is not None and (now.id, now.account) == (plan.id, plan.account)
        return same and (use is not PlanUse.SCHEDULED_LIST or scheduled_allowed(state))

    ended = partial(connection.mark_ended, state, program)
    return ProgramCurator(program, place, plan.model, ended, still_wanted)


def _asking(state) -> Curator:
    """A client for the owner's own question.

    Raises:
        PlanError: they are signed out, perhaps only just.
    """
    curator = plan_curator(state, PlanUse.ASK)
    if curator is None:
        raise PlanError("Sign in to a plan first.")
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


def choose(state, plan: Plan, *, model: str | None, background: bool | None) -> None:
    """Save the model, and whether scheduled rows for everyone may use ``plan``. None leaves either as it is."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        if plan.id == CHATGPT:
            if model is not None:
                store.set_in_transaction(tokens.MODEL_KEY, model)
            if background is not None:
                consent = {"background": background, "at": datetime.now(UTC).isoformat()}
                store.set_in_transaction(tokens.CONSENT_KEY, consent)
            session.commit()
            return

    def chosen(saved: connection.Connection) -> connection.Connection:
        if model is not None:
            saved = replace(saved, model=model)
        return saved if background is None else connection.allow_background(saved, background)

    connection.change(state, plan.id, chosen)


def sign_out(state) -> bool:
    """Forget the owner's plan. False when its company didn't confirm that the sign-in is over."""
    told = connection.sign_out(state)
    return tokens.sign_out(state) and told
