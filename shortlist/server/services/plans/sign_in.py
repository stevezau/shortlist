"""Signing in to a plan. One sign-in runs at a time, and the page asks how it is going.

A company's own program is fetched, its sign-in page is passed on, and its answer is waited for. That runs on its own
thread, because fetching a program and the owner's own steps take minutes. ChatGPT can also be signed in to without a
program, which ends with the address the owner pastes.
"""

from __future__ import annotations

import contextlib
import re
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from typing import Literal

from loguru import logger

from shortlist.engine.curator.base import PlanError
from shortlist.server.services.chatgpt import oauth, tokens
from shortlist.server.services.plans import connection, install, process
from shortlist.server.services.plans.connection import Connection, place_of
from shortlist.server.services.plans.conversation import SignedOut, could_not_run, take_turn
from shortlist.server.services.plans.curator import ProgramCurator
from shortlist.server.services.plans.plan import CHATGPT
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.services.plans.programs.base import Program
from shortlist.server.services.plans.programs.codex import CODEX
from shortlist.server.settings_store import SettingsStore

#: How long the owner has to finish at the company's page.
_PATIENCE_S = 15 * 60
#: How long a program has to accept a code. One that didn't like it asks again and waits.
_CODE_S = 60

Phase = Literal["downloading", "opening", "waiting", "checking", "done", "failed"]


@dataclass
class SignIn:
    """One sign-in under way, read by the page while its thread moves it on."""

    #: None for ChatGPT called directly.
    program: Program | None
    phase: Phase = "downloading"
    percent: int = 0
    url: str = ""
    code: str = ""
    #: Why it failed or, once "done", what is wrong with a plan that did sign in, such as a limit that is used up.
    message: str = ""
    process: subprocess.Popen | None = None
    pasted: bool = False
    deadline: threading.Timer | None = None
    cancelled: bool = False
    #: The company's program finished signing in, so there is a sign-in to end if Shortlist doesn't keep it.
    accepted: bool = False
    #: ChatGPT called directly only: when its page stops accepting an answer.
    ends_at: float = 0

    @property
    def id(self) -> str:
        return self.program.id if self.program else CHATGPT

    @property
    def under_way(self) -> bool:
        return self.phase not in ("done", "failed")


_starting = threading.Lock()


def current(state) -> SignIn | None:
    sign_in = getattr(state, "plan_sign_in", None)
    if sign_in is not None and sign_in.program is None and sign_in.under_way and time.monotonic() > sign_in.ends_at:
        sign_in.phase, sign_in.message = "failed", oauth.TIMED_OUT
    return sign_in


def begin(state, program: Program | None) -> SignIn:
    """Start signing in, in place of any sign-in under way. ``program`` is None for ChatGPT called
    directly."""
    with _starting:
        cancel(state)
        sign_in = SignIn(program)
        if program is None:
            sign_in.url, sign_in.phase = tokens.start_sign_in(state), "waiting"
            sign_in.ends_at = time.monotonic() + oauth.PENDING_S
        state.plan_sign_in = sign_in
    if program is None:
        return sign_in
    threading.Thread(target=_work, args=(state, sign_in), name=f"plan-sign-in-{program.id}", daemon=True).start()
    return sign_in


def cancel(state) -> None:
    """Stop a sign-in under way and forget how it went."""
    sign_in = current(state)
    state.plan_sign_in = None
    if sign_in is not None and sign_in.under_way:
        sign_in.cancelled = True
        if sign_in.program is None:
            tokens.cancel_sign_in(state)
        elif sign_in.process is not None:
            process.stop(sign_in.process, place_of(state, sign_in.program))


def paste(state, code: str) -> None:
    """Hand over what the owner copied from the company's page: a code, or the whole address for ChatGPT.

    Raises:
        PlanError: it is not a whole code, or no sign-in waits for one.
    """
    sign_in = current(state)
    if sign_in is None or sign_in.phase != "waiting" or (sign_in.program and not sign_in.program.pastes_code):
        raise PlanError("That sign-in is no longer waiting. Start again.")
    if sign_in.program is None:
        _finish_chatgpt(state, sign_in, code)
        return
    code = code.strip()
    if not re.fullmatch(sign_in.program.code_shape, code):
        raise PlanError(f"That isn't the whole code. Copy all of it from {sign_in.program.title}'s page.")
    sign_in.phase, sign_in.pasted = "checking", True
    with contextlib.suppress(OSError, ValueError):  # It has ended, and its thread says why.
        sign_in.process.stdin.write(code + "\n")
        sign_in.process.stdin.flush()
    _stop_after(state, sign_in, _CODE_S)


def _finish_chatgpt(state, sign_in: SignIn, address: str) -> None:
    try:
        tokens.finish_sign_in(state, address)
    except oauth.SignInError as error:
        raise PlanError(str(error)) from None
    before = connection.load(state)
    if before is not None and before.program is CODEX and (before.background or before.undecided):
        with state.sessions() as session:
            # As in `_keep`: ask again before a paid API key takes over the scheduled rows.
            SettingsStore(session, state.secrets).set(tokens.CONSENT_KEY, {"background": False, "undecided": True})
    connection.sign_out(state)  # The owner has one plan at a time.
    sign_in.phase = "done"


def _stop_after(state, sign_in: SignIn, seconds: float) -> None:
    """End the company's sign-in if it is still going by then, in place of any earlier limit."""
    if sign_in.deadline is not None:
        sign_in.deadline.cancel()
    sign_in.deadline = threading.Timer(seconds, process.stop, (sign_in.process, place_of(state, sign_in.program)))
    sign_in.deadline.daemon = True
    sign_in.deadline.start()


def _work(state, sign_in: SignIn) -> None:
    program = sign_in.program
    try:
        account = _sign_in(state, sign_in)
        sign_in.phase = "checking"
        sign_in.message = _try_it(state, program)
        if sign_in.cancelled and not _is_saved(state, program):  # A saved plan already uses this new sign-in.
            raise PlanError("Cancelled.")
        _keep(state, program, account)
        sign_in.phase = "done"
        logger.info("plans: signed in to {}", program.id)
    except (PlanError, install.InstallError) as error:
        _give_up(state, sign_in, str(error))
    except Exception as error:
        logger.warning("plans: signing in to {} failed ({})", program.id, type(error).__name__)
        _give_up(state, sign_in, f"Shortlist couldn't sign in to {program.title}. Start again.")


def _sign_in(state, sign_in: SignIn) -> str:
    """Run the company's own sign-in to its end and answer whose account it is, "" when it doesn't say.

    Raises:
        PlanError: it didn't work, with the reason.
        InstallError: the program could not be fetched.
    """
    program, place = sign_in.program, place_of(state, sign_in.program)

    def on_percent(percent: int) -> None:
        sign_in.percent = percent
        if sign_in.cancelled:
            raise PlanError("Cancelled.")

    lock = take_turn(program)
    try:
        install.install(program, place, on_percent)
        sign_in.phase = "opening"
        process.make_folders(program, place)
        process.clear_tmp(place)
        _hold_scheduled_rows(state, program)
        try:
            sign_in.process = running = process.start(program, place, list(program.sign_in))
        except OSError as error:
            raise could_not_run(program, error) from None
        if sign_in.cancelled:  # While it was starting, when `cancel` had nothing to stop.
            process.stop(running, place)
        _stop_after(state, sign_in, _PATIENCE_S)
        try:
            said = _follow(sign_in)
        finally:
            sign_in.deadline.cancel()
            process.stop(running, place)
        if running.returncode != 0:
            raise PlanError("Cancelled." if sign_in.cancelled else _why_not(sign_in))
        sign_in.accepted = True
        account = None
        try:
            account = program.account(lambda args: process.run_once(program, place, args), said)
        finally:
            _replace_account(state, program, account or "")
        if account is None:
            raise PlanError(_why_not(sign_in))
        return account
    finally:
        lock.release()


def _follow(sign_in: SignIn) -> str:
    """Read what the program prints until it ends, passing its sign-in page on as soon as it is there."""
    said = ""
    for line in sign_in.process.stdout:
        said += line
        if sign_in.phase == "opening" and (link := sign_in.program.link(said)):
            sign_in.url, sign_in.code, sign_in.phase = link.url, link.code, "waiting"
    sign_in.process.wait()
    return said


def _why_not(sign_in: SignIn) -> str:
    title = sign_in.program.title
    if sign_in.pasted:
        return f"{title} didn't accept that code. Start again, and copy all of it."
    if sign_in.phase == "opening":
        return f"{title} couldn't start a sign-in. Try again in a moment."
    return f"The {title} sign-in ended before it was finished. Start again."


def _try_it(state, program: Program) -> str:
    """Ask the plan one word. Answers what is wrong when it can't be used just now.

    Raises:
        SignedOut: the company turned the new sign-in away.
    """
    try:
        ProgramCurator(program, place_of(state, program), "").ping()
    except SignedOut:
        raise
    except PlanError as error:
        return str(error)
    return ""


def _give_up(state, sign_in: SignIn, why: str) -> None:
    """End the sign-in with the reason, and at the company too if it went through there."""
    try:
        if sign_in.accepted:
            _end_leftover(state, sign_in.program, besides=sign_in)
    finally:
        sign_in.message, sign_in.phase = why, "failed"


def _is_saved(state, program: Program) -> bool:
    saved = connection.load(state)
    return saved is not None and saved.id == program.id


def _end_leftover(state, program: Program, besides: SignIn | None = None) -> None:
    """Sign ``program`` out, unless it is the owner's plan. A newer sign-in to it than ``besides`` takes this over."""
    now = current(state)
    newer = now is not None and now is not besides and now.id == program.id and now.under_way
    if _is_saved(state, program):  # Asked after the above: the newer sign-in may have just been kept.
        return
    if newer:
        now.accepted = True
        return
    connection.remove(state, program)


def clear_leftovers(state) -> None:
    """Sign out of every program that isn't the owner's plan, on a thread of its own: a restart or a restored backup
    can leave one signed in."""
    left = [p for p in PROGRAMS.values() if place_of(state, p).root.exists() and not _is_saved(state, p)]

    def clear() -> None:
        for program in left:
            _end_leftover(state, program)  # Each takes a while, and the owner may have signed in since.

    if left:
        threading.Thread(target=clear, name="plan-leftovers", daemon=True).start()


def _hold_scheduled_rows(state, program: Program) -> None:
    """If ``program`` is the owner's plan, its scheduled rows wait from here on: the company's program keeps the new
    sign-in before it says whose it is, and may be stopped in between."""
    connection.change(state, program.id, lambda saved: replace(saved, undecided=saved.undecided or saved.background))


def _replace_account(state, program: Program, account: str) -> None:
    """If ``program`` is the owner's plan, it runs on the new sign-in from now on. Unless that is known to be the same
    account, what they allowed for scheduled rows goes: another account's owner allowed nothing yet."""

    def replaced(saved: Connection) -> Connection:
        if account and saved.account == account:
            return replace(saved, undecided=saved.undecided and not saved.background)
        return replace(saved, account=account, background=False, background_at="")

    connection.change(state, program.id, replaced)


def _keep(state, program: Program, account: str) -> None:
    """Make this the plan Shortlist uses, in place of any other: two plans would leave it unclear which one is used."""
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        chatgpt = tokens.connection_status(store) != tokens.SIGNED_OUT
        consent = (store.get(tokens.CONSENT_KEY) or {}) if chatgpt else {}
    # The same plan reached another way, perhaps on another account: ask again before a paid API key takes over.
    undecided = program is CODEX and bool(consent.get("background") or consent.get("undecided"))
    if connection.change(state, program.id, lambda saved: replace(saved, ended=False)) is None:
        before = connection.save(state, Connection(program.id, account, undecided=undecided))
        if before is not None and before.id != program.id:
            connection.remove(state, before.program)
    if chatgpt:
        tokens.sign_out(state)
