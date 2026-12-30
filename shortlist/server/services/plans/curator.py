"""The owner's plan at a company whose program Shortlist runs, in the shape every AI provider has here.

Only `plan.plan_curator` builds one, and `sign_in`, which tries a new sign-in with it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from functools import partial

from shortlist.engine.curator.base import (
    AgentTurn,
    PlanError,
    PlanStopped,
    ThreadLocalTokenCounts,
    ToolResult,
    ToolSpec,
    UserText,
)
from shortlist.engine.curator.base import Conversation as History
from shortlist.server.services.plans.conversation import (
    QUEUED_S,
    Conversation,
    NoTurn,
    SignedOut,
    Unexplained,
    run_alone,
    take_turn,
)
from shortlist.server.services.plans.install import InstallError, install, installed, is_fresh
from shortlist.server.services.plans.programs.base import Place, Program

#: How many times in a row a program may call a tool it can't use any more, and what it is told.
_REFUSALS = 3
#: A program that fails this often in a row is asked no more: each try can take minutes.
_GIVE_UP_AFTER = 3
_USED_UP = "That can't be used any more. Finish with what you have."


class ProgramCurator(ThreadLocalTokenCounts):
    supports_native_web_search = False
    can_complete = True
    supports_tools = True
    ping_is_status = False
    #: Why this client asks no more (`PlanStopped`), "" while it does.
    stopped = ""

    def __init__(
        self,
        program: Program,
        place: Place,
        model: str,
        on_signed_out: Callable[[], None] = lambda: None,
        still_wanted: Callable[[], bool] = lambda: True,
        *,
        owner: bool = False,
        cancelled: Callable[[], bool] = lambda: False,
        wait_s: float = QUEUED_S,
    ):
        """``on_signed_out`` is told when the company no longer accepts the sign-in. ``still_wanted`` and
        ``cancelled`` are asked while it waits for the program. ``owner`` marks the owner's own question, test or
        model list, which goes ahead of background work. ``wait_s`` is how long background work
        waits for the program."""
        self.name = program.id
        self._program = program
        self._place = place
        self._model = model
        self._on_signed_out = on_signed_out
        self._still_wanted = still_wanted
        self._background = not owner
        self._cancelled = cancelled
        self._wait_s = wait_s
        self._failed_in_a_row = 0

    def converse(
        self, system: str, conversation: History, tools: Sequence[ToolSpec], *, max_tokens: int = 8000
    ) -> AgentTurn:
        """The program's next tool calls or its answer. ``max_tokens`` is not sent: no program takes a cap.

        The program keeps the conversation itself, so ``tools`` are the ones it is started with, and only what is new
        in ``conversation`` goes to it.
        """
        self._record_tokens()
        if self.stopped:
            raise PlanStopped(self.stopped)
        try:
            turn = self._answer(system, conversation, tools)
        except NoTurn:
            raise
        except PlanError as error:
            self._failed_in_a_row += 1
            if isinstance(error, PlanStopped) or self._failed_in_a_row >= _GIVE_UP_AFTER:
                self.stopped = str(error)
            if isinstance(error, SignedOut):
                self._on_signed_out()
            raise
        self._failed_in_a_row = 0
        return turn

    def _answer(self, system: str, conversation: History, tools: Sequence[ToolSpec]) -> AgentTurn:
        turns = [at for at, entry in enumerate(conversation) if isinstance(entry, AgentTurn)]
        running = conversation[turns[-1]].raw if turns else None
        if isinstance(running, Conversation) and running.waiting:
            new = conversation[turns[-1] + 1 :]
            results = [result for entry in new if isinstance(entry, list) for result in entry]
            running.answer(results, " ".join(entry.text for entry in new if isinstance(entry, UserText)))
            return self._next_turn(running, tools)
        message = _as_text(conversation)
        try:
            return self._next_turn(self._start(system, message, tools), tools)
        except Unexplained:
            if not self._updated():
                raise
            return self._next_turn(self._start(system, message, tools), tools)

    def _start(self, system: str, message: str, tools: Sequence[ToolSpec]) -> Conversation:
        return Conversation(
            self._program,
            self._place,
            system,
            message,
            tools,
            self._model,
            background=self._background,
            wait_s=self._wait_s,
            still_wanted=self._wanted,
            cancelled=self._cancelled,
        )

    def _wanted(self) -> bool:
        """As ``still_wanted``, asked while waiting: a call that queued before the plan stopped gives up too."""
        if self.stopped:
            raise PlanStopped(self.stopped)
        return self._still_wanted()

    def _next_turn(self, running: Conversation, tools: Sequence[ToolSpec]) -> AgentTurn:
        """Its next turn. The program keeps every tool it was started with, so a call to one that is no longer in
        ``tools`` is refused here, and it is asked again."""
        offered = {tool.name for tool in tools}
        try:
            turn = running.next_turn()
            for _ in range(_REFUSALS):
                if not turn.calls or any(call.name in offered for call in turn.calls):
                    break
                running.answer([ToolResult(call.id, call.name, _USED_UP, is_error=True) for call in turn.calls])
                turn = running.next_turn()
            return turn
        finally:
            self._record_tokens(*running.new_tokens())

    def _updated(self) -> bool:
        """Fetch a newer program when this one is old. One that works is left alone: a new version can break things."""
        here = installed(self._place)
        if here is None or is_fresh(here):
            return False
        turn = take_turn(
            self._program,
            background=self._background,
            wait_s=self._wait_s,
            still_wanted=self._still_wanted,
            cancelled=self._cancelled,
        )
        try:
            # Gone when the owner signed out while this waited its turn.
            return installed(self._place) is not None and install(self._program, self._place) != here
        except InstallError:
            return False
        finally:
            turn.release()

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        """As `Curator.complete`. ``max_tokens`` is not sent: no program takes a cap."""
        return self.converse(system, [UserText(user)], ()).text

    def ping(self) -> str:
        return self.complete("You are a connection test.", "Reply with the single word: ready")

    def list_models(self) -> list[str]:
        """Raises:
        PlanError: the program could not be run.
        """
        return self._program.models(partial(run_alone, self._program, self._place))

    def recommend_web(self, *_args, **_kwargs) -> list[dict]:
        raise PlanError(f"Your {self._program.plan} can't be used for AI web search.")


def _as_text(history: History) -> str:
    """The conversation so far as one message, for a program that is started afresh.

    The first line is ours, so that no message starts with "/", which some programs take as a command.
    """
    parts = []
    for entry in history:
        if isinstance(entry, UserText):
            parts.append(entry.text)
        elif isinstance(entry, AgentTurn):
            called = [f"(You called {call.name} with {call.arguments}.)" for call in entry.calls]
            parts.append("\n".join(["You said:", entry.text, *called]))
        else:
            parts += [f"{result.name} answered:\n{result.text}" for result in entry]
    return "The request:\n\n" + "\n\n".join(parts)
