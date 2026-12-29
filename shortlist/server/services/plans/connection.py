"""Which company's program the owner signed in with, and what they let it do.

Only the choice is kept here. The sign-in itself stays with the program, in its own folder.
"""

from __future__ import annotations

import contextlib
import shutil
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields, replace
from datetime import UTC, datetime

from loguru import logger

from shortlist.engine.curator.base import PlanError
from shortlist.server.services.plans.conversation import stop_running, take_turn
from shortlist.server.services.plans.process import NotInstalled, run_once
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.services.plans.programs.base import Place, Program
from shortlist.server.settings_store import PLAN_CONNECTION_KEY, SettingsStore


@dataclass(frozen=True)
class Connection:
    #: A `Program`'s id.
    id: str
    account: str = ""
    model: str = ""
    #: Scheduled rows for everyone may use the plan, and when the owner agreed. Signing in is agreeing: the page says
    #: so above the button. False only on a sign-in from before that.
    background: bool = False
    background_at: str = ""
    #: The company no longer accepts the sign-in.
    ended: bool = False

    @property
    def program(self) -> Program:
        return PROGRAMS[self.id]


def read(store: SettingsStore) -> Connection | None:
    saved = store.get(PLAN_CONNECTION_KEY)
    if not saved or saved.get("id") not in PROGRAMS:
        return None
    if saved.get("undecided"):  # Saved by a dev build that waited for an answer. Signing in again gives it.
        saved = {**saved, "background": True, "ended": True}
    # Another version of Shortlist may have saved more.
    return Connection(**{field.name: saved[field.name] for field in fields(Connection) if field.name in saved})


def load(state) -> Connection | None:
    with state.sessions() as session:
        return read(SettingsStore(session, state.secrets))


#: Held from reading the record to saving it, or a sign-out in between would be undone.
_changing = threading.Lock()


def save(state, connection: Connection) -> Connection | None:
    """Make ``connection`` the owner's plan, and answer what it takes the place of."""
    with _changing, state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        before = read(store)
        store.set(PLAN_CONNECTION_KEY, asdict(connection))
    return before


def change(state, program_id: str, how: Callable[[Connection], Connection]) -> Connection | None:
    """Change the record of the owner's plan and answer the new one, or None when they moved on from this program."""
    with _changing, state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        now = read(store)
        if now is None or now.id != program_id:
            return None
        changed = how(now)
        if changed != now:
            store.set(PLAN_CONNECTION_KEY, asdict(changed))
    return changed


def place_of(state, program: Program) -> Place:
    return Place(state.config_dir / "plans" / program.id)


def allow_background(connection: Connection) -> Connection:
    return replace(connection, background=True, background_at=datetime.now(UTC).isoformat())


def mark_ended(state, program: Program) -> None:
    """Remember that the company ended ``program``'s sign-in, unless the owner has moved on since."""

    def end(now: Connection) -> Connection:
        if not now.ended:
            logger.warning("plans: {} ended the sign-in", program.id)
        return replace(now, ended=True)

    change(state, program.id, end)


def sign_out(state) -> bool:
    """Forget the program the owner signed in with: its sign-in, its folder and what they chose for it.

    False when its company wasn't told.
    """
    with _changing, state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        connection = read(store)
        store.unset_in_transaction(PLAN_CONNECTION_KEY)
        session.commit()
    return connection is None or remove(state, connection.program)


def remove(state, program: Program) -> bool:
    """Sign ``program`` out at its company, as far as it can, and delete its folder. False when it couldn't."""
    place = place_of(state, program)
    stop_running(program)
    lock, told = None, False
    with contextlib.suppress(PlanError):  # Still busy after a long wait: its folder goes all the same.
        lock = take_turn(program)
    try:
        if lock is not None and program.sign_out:
            told = run_once(program, place, list(program.sign_out))[0] == 0
    except (NotInstalled, OSError) as error:
        logger.warning("plans: {} could not be signed out by its own program ({})", program.id, type(error).__name__)
    finally:
        shutil.rmtree(place.root, ignore_errors=True)
        if lock is not None:
            lock.release()
    logger.info("plans: signed out of {}", program.id)
    return told
