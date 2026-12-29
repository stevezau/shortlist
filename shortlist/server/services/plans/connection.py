"""Which company's program the owner signed in with, and what they let it do.

Only the choice is kept here. The sign-in itself stays with the program, in its own folder.
"""

from __future__ import annotations

import shutil
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime

from loguru import logger

from shortlist.engine.curator.base import PlanError
from shortlist.server.services.plans.conversation import run_alone
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.services.plans.programs.base import Place, Program
from shortlist.server.settings_store import SettingsStore

KEY = "plans.program"


@dataclass(frozen=True)
class Connection:
    #: A `Program`'s id.
    id: str
    account: str = ""
    model: str = ""
    #: Scheduled rows for everyone may use the plan, and when the owner said so.
    background: bool = False
    background_at: str = ""
    #: The company no longer accepts the sign-in.
    ended: bool = False

    @property
    def program(self) -> Program:
        return PROGRAMS[self.id]


def read(store: SettingsStore) -> Connection | None:
    saved = store.get(KEY)
    return Connection(**saved) if saved and saved.get("id") in PROGRAMS else None


def save(state, connection: Connection) -> None:
    with state.sessions() as session:
        SettingsStore(session, state.secrets).set(KEY, asdict(connection))


def place_of(state, program: Program) -> Place:
    return Place(state.config_dir / "plans" / program.id)


def allow_background(connection: Connection, allowed: bool) -> Connection:
    return replace(connection, background=allowed, background_at=datetime.now(UTC).isoformat())


def mark_ended(state, program: Program) -> None:
    """Remember that the company ended ``program``'s sign-in, unless the owner has moved on since."""
    with state.sessions() as session:
        now = read(SettingsStore(session, state.secrets))
    if now is not None and now.id == program.id and not now.ended:
        logger.warning("plans: {} ended the sign-in", program.id)
        save(state, replace(now, ended=True))


def sign_out(state) -> bool:
    """Forget the program the owner signed in with: its sign-in, its folder and what they chose for it.

    False when its company wasn't told.
    """
    with state.sessions() as session:
        store = SettingsStore(session, state.secrets)
        connection = read(store)
        store.unset_in_transaction(KEY)
        session.commit()
    return connection is None or remove(state, connection.program)


def remove(state, program: Program) -> bool:
    """Sign ``program`` out at its company, as far as it can, and delete its folder. False when it couldn't."""
    place = place_of(state, program)
    told = bool(program.sign_out)
    if program.sign_out:
        try:
            run_alone(program, place, list(program.sign_out))
        except PlanError as error:
            told = False
            logger.warning("plans: {} could not be signed out by its own program ({})", program.id, error)
    shutil.rmtree(place.root, ignore_errors=True)
    logger.info("plans: signed out of {}", program.id)
    return told
