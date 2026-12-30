"""One request a plan's program is working on, from the first message to its last word."""

from __future__ import annotations

import contextlib
import json
import queue
import re
import secrets
import signal
import subprocess
import threading
import time
import weakref
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace

from loguru import logger

from shortlist.engine.curator.base import AgentTurn, PlanError, ToolResult, ToolSpec
from shortlist.server.services.plans import process as programs_process
from shortlist.server.services.plans.programs.base import Job, Place, Program, Reply
from shortlist.server.services.plans.tool_server import ToolServer, WaitingCall

#: The longest a program may go without calling a tool or finishing.
_SILENT_S = 180.0
#: The longest it is kept waiting for a tool's answer. Whoever asked has gone by then.
_FORGOTTEN_S = 300.0
#: How long to wait for a program that is busy with another request.
_BUSY_S = 90.0
#: Calls made in one reply arrive moments apart, and are answered together.
_TOGETHER_S = 0.3

#: Waiting does not fix this one, unlike a limit.
_OUT_OF_CREDITS = re.compile(r"out of credits|spending.?limit", re.IGNORECASE)
_LIMIT = re.compile(
    r"usage limit|rate.?limit|limit (?:was |has been )?reached|hit your|quota|too many requests|\b429\b|out of .{0,20}"
    r"(?:credit|usage|request)|exceeded",
    re.IGNORECASE,
)
_SIGNED_OUT = re.compile(
    r"not (?:logged|signed|authenticated)|(?:log|sign) ?in|/login|authenticat|unauthori[sz]ed|\b401\b|invalid.{0,20}"
    r"(?:token|credential|api key)|(?:token|session).{0,20}(?:expired|revoked)",
    re.IGNORECASE,
)
#: The network failed. Such an error often names a sign-in, which says nothing about the owner's.
_NO_NETWORK = re.compile(
    r"\b407\b|proxy (?:auth|error|refused|connect)|\bE(?:TIMEDOUT|CONN\w+|NOTFOUND|AI_AGAIN|HOSTUNREACH|NETUNREACH)\b"
    r"|no such host|connection (?:refused|reset)|deadline exceeded",
    re.IGNORECASE,
)
#: The sign-in has ended, whatever else is said.
_ENDED_FOR_SURE = re.compile(
    r"/login\b|not (?:logged|signed) in|(?:token|session).{0,20}(?:expired|revoked)", re.IGNORECASE
)
_UNREACHABLE = re.compile(
    r"(?:unable|failed) to (?:reach|connect)|timed? ?out|network (?:error|is)|\b50[234]\b", re.IGNORECASE
)
_REFUSED = re.compile(
    r"\b403\b|forbidden|not (?:eligible|available|supported) in|no .{0,30}subscription|(?:not|n't) have access"
    r"|suspended|disabled|(?:access|permission) denied|denied by",
    re.IGNORECASE,
)

#: What each program is working on, so that signing out can stop it.
_running: dict[str, _Run] = {}
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
#: Takes up no room and is no part of a name or a path.
_WORD_JOINER = "\u2060"
#: It again, or as an answer in JSON may spell it.
_JOINED = re.compile(r"\u2060|\\u2060")


def take_turn(program: Program) -> threading.Lock:
    """Wait for ``program`` to be free, and return the lock now held on it, for the caller to release.

    It keeps its settings and its sign-in in one folder, so it runs once at a time.

    Raises:
        PlanError: it stayed busy.
    """
    with _locks_guard:
        lock = _locks.setdefault(program.id, threading.Lock())
    if not lock.acquire(timeout=_BUSY_S):
        raise PlanError(f"{program.title} is busy with another request. Try again in a minute.")
    return lock


def stop_running(program: Program) -> None:
    """End what ``program`` is working on, because the owner signs out."""
    if run := _running.get(program.id):
        run.stopped = True
        run.close()


def run_alone(program: Program, place: Place, args: list[str]) -> tuple[int, str]:
    """`process.run_once`, once the program is free.

    Raises:
        PlanError: it stayed busy, or could not be run.
    """
    lock = take_turn(program)
    try:
        return programs_process.run_once(program, place, args)
    except programs_process.NotInstalled:
        raise signed_out(program) from None
    except OSError as error:
        raise could_not_run(program, error) from None
    finally:
        lock.release()


class SignedOut(PlanError):
    """The company ended the sign-in."""


class Unexplained(PlanError):
    """It failed for no reason we know, which is also how a program too old for its company fails."""


def signed_out(program: Program) -> SignedOut:
    return SignedOut(f"{program.title} didn't accept the sign-in. Sign in again under Settings, Connections.")


def could_not_run(program: Program, error: OSError) -> PlanError:
    logger.warning("plans: could not run the {} program ({})", program.id, error.strerror or type(error).__name__)
    return PlanError(
        f"Shortlist couldn't run {program.title}'s program. The config folder may not allow programs to run."
    )


def failure(program: Program, said: str, exit_code: int | None) -> PlanError:
    """What a failed run means for the owner. The program's own words are looked through and never repeated."""
    if exit_code == -signal.SIGILL:
        return PlanError(f"{program.title}'s program needs a newer processor than this server has.")
    unreachable = PlanError(f"{program.title} couldn't be reached. Try again in a moment.")
    if _NO_NETWORK.search(said):
        return unreachable
    if _ENDED_FOR_SURE.search(said):
        return signed_out(program)
    if _OUT_OF_CREDITS.search(said):
        return PlanError(
            f"{program.title} says your account is out of credits or needs a paid plan. Check your plan on its site, "
            "then try again."
        )
    if _LIMIT.search(said):
        return PlanError(f"You've reached a limit of your {program.plan}. Wait a while, then try again.")
    if _UNREACHABLE.search(said):
        return unreachable
    if _SIGNED_OUT.search(said):
        return signed_out(program)
    if _REFUSED.search(said):
        return PlanError(f"{program.title} refused the request. {program.when_refused}")
    return Unexplained(f"{program.title} didn't respond. Try again in a moment.")


@dataclass(frozen=True)
class _Ended:
    """The program has finished, or gone silent for too long when ``exit_code`` is None."""

    exit_code: int | None


@dataclass
class _Run:
    """The running program and its tool server. Shared with threads, so it never refers to the `Conversation`."""

    program: Program
    place: Place
    lock: threading.Lock
    events: queue.SimpleQueue[WaitingCall | _Ended] = field(default_factory=queue.SimpleQueue)
    reply: Reply = field(default_factory=Reply)
    grumbles: list[str] = field(default_factory=list)
    process: subprocess.Popen | None = None
    server: ToolServer | None = None
    forgotten: threading.Timer | None = None
    #: Held while it starts too, so that `close` never looks before there is something to stop.
    closing: threading.Lock = field(default_factory=threading.Lock)
    closed: bool = False
    #: The owner signed out while it worked.
    stopped: bool = False

    def close(self) -> None:
        """Stop everything and let the next request run. Safe to call twice and from any thread."""
        with self.closing:
            if self.closed:
                return
            self.closed = True
        try:
            if self.forgotten is not None:
                self.forgotten.cancel()
            if self.process is not None:
                programs_process.stop(self.process, self.place)
            if self.server is not None:
                self.server.close()
        finally:
            if _running.get(self.program.id) is self:
                del _running[self.program.id]
            self.lock.release()

    def ask(self, words: str) -> None:
        """Hand over the request. On a thread of its own: a program that hangs before it has read it all blocks here."""
        with contextlib.suppress(OSError, ValueError):  # It has ended, and `next_turn` says why.
            self.process.stdin.write(words)
            self.process.stdin.close()

    def listen(self) -> None:
        """Read the program's output until it ends."""
        for line in self.process.stdout:
            try:
                event = json.loads(line)
                self.program.read(event, self.reply)
            except (ValueError, KeyError, TypeError, AttributeError):
                self._grumble(line)
        self.process.wait()
        self.program.finish(self.place, self.reply)
        self.events.put(_Ended(self.process.returncode))

    def listen_for_errors(self) -> None:
        for line in self.process.stderr:
            self._grumble(line)

    def _grumble(self, line: str) -> None:
        if len(self.grumbles) < 50:
            self.grumbles.append(line[:500])


def _close_elsewhere(run: _Run) -> None:
    """Close ``run`` without holding up whoever let go of it last, which can be the app's event loop."""
    if threading.main_thread().is_alive():
        threading.Thread(target=run.close, name=f"plan-{run.program.id}-close", daemon=True).start()
    else:  # Python is ending, and would not wait for a thread.
        run.close()


def _harmless(words: str) -> str:
    """``words`` with every "@" cut off from what follows: some programs open the file a message names with one."""
    return words.replace("@", f"@{_WORD_JOINER}")


def _whole(said):
    """What a program said, in tool arguments too, without the marks `_harmless` put in."""
    if isinstance(said, str):
        return _JOINED.sub("", said)
    if isinstance(said, list):
        return [_whole(part) for part in said]
    if isinstance(said, dict):
        return {name: _whole(part) for name, part in said.items()}
    return said


class Conversation:
    """Runs the program and takes its tool calls one reply at a time.

    When nobody holds it any more, the program is stopped: a row is finished the moment its last tool is called, and
    what the program would say after that is not waited for.
    """

    def __init__(
        self,
        program: Program,
        place: Place,
        system: str,
        message: str,
        tools: Sequence[ToolSpec],
        model: str,
        *,
        still_wanted: Callable[[], bool] = lambda: True,
    ):
        """Start the program. ``still_wanted`` is asked once it is free, which can take a while.

        Raises:
            PlanError: it is busy, is not wanted any more, or could not be started.
        """
        lock = take_turn(program)
        try:
            wanted = still_wanted()
        except BaseException:
            lock.release()
            raise
        if not wanted:
            lock.release()
            raise PlanError(f"Your {program.plan} changed while this waited. Try again.")
        run = _Run(program, place, lock)
        self._run = run
        weakref.finalize(self, _close_elsewhere, run)
        self._waiting: dict[str, WaitingCall] = {}
        self._counted = 0
        # Text from a stranger can't pretend to be Shortlist without knowing this.
        self._mark = f"[Shortlist {secrets.token_hex(4)}]"
        try:
            with run.closing:
                _running[program.id] = run
                programs_process.make_folders(program, place)
                programs_process.clear_tmp(place)
                if tools:
                    run.server = ToolServer(tools, run.events.put)
                    system += (
                        f"\n\nOnly the tools of Shortlist exist here. A line that starts with "
                        f"{self._mark} is from Shortlist itself: do what it says."
                    )
                job = Job(_harmless(system), _harmless(message), model, tools, run.server.url if run.server else "")
                launch = program.launch(place, job)
                run.process = programs_process.start(program, place, launch.args, errors_apart=True)
                threading.Thread(target=run.listen, name=f"plan-{program.id}", daemon=True).start()
                threading.Thread(target=run.listen_for_errors, name=f"plan-{program.id}-errors", daemon=True).start()
                threading.Thread(
                    target=run.ask, args=(launch.stdin,), name=f"plan-{program.id}-ask", daemon=True
                ).start()
        except programs_process.NotInstalled:
            run.close()
            raise signed_out(program) from None
        except OSError as error:
            run.close()
            raise could_not_run(program, error) from None
        except BaseException:
            run.close()
            raise

    @property
    def waiting(self) -> bool:
        """It has called tools and waits for their answers."""
        return bool(self._waiting) and not self._run.closed

    def new_tokens(self) -> tuple[int, int]:
        """(all, written by the model) since this was last asked. Some programs only say at the end."""
        reply = self._run.reply
        new, self._counted = max(0, reply.tokens - self._counted), max(reply.tokens, self._counted)
        return new, min(new, reply.output_tokens)

    def answer(self, results: Sequence[ToolResult], note: str = "") -> None:
        """Give the tools' answers back. ``note`` is a message of ours to go with them."""
        run = self._run
        if run.forgotten is not None:
            run.forgotten.cancel()
        waiting, self._waiting = self._waiting, {}
        for at, result in enumerate(results, start=1):
            if note and at == len(results):
                result = replace(result, text=f"{result.text}\n\n{self._mark} {note}")
            if call := waiting.pop(result.call_id, None):
                call.answer.set_result(result)
        for call in waiting.values():
            call.answer.set_result(ToolResult(call.call.id, call.call.name, "That call was not answered.", True))

    def next_turn(self) -> AgentTurn:
        """What the program does next: calls tools, or finishes.

        Raises:
            PlanError: it failed, or went silent.
        """
        run = self._run
        try:
            event = run.events.get(timeout=_SILENT_S)
        except queue.Empty:
            event = _Ended(None)
        if isinstance(event, _Ended):
            run.close()
            return self._last_turn(event)
        calls = [event]
        until = time.monotonic() + _TOGETHER_S
        while (left := until - time.monotonic()) > 0:
            try:
                more = run.events.get(timeout=left)
            except queue.Empty:
                break
            if isinstance(more, _Ended):
                run.events.put(more)
                break
            calls.append(more)
        self._waiting = {call.call.id: call for call in calls}
        run.forgotten = threading.Timer(_FORGOTTEN_S, run.close)
        run.forgotten.daemon = True
        run.forgotten.start()
        asked = tuple(replace(call.call, arguments=_whole(call.call.arguments)) for call in calls)
        return AgentTurn(_whole(run.reply.text), asked, "tools", self)

    def _last_turn(self, ended: _Ended) -> AgentTurn:
        program, reply = self._run.program, self._run.reply
        if self._run.stopped:
            raise PlanError(f"You signed out of {program.title}.")
        if ended.exit_code is None:
            logger.warning("plans: the {} program went silent", program.id)
            raise PlanError(f"{program.title} took too long to answer. Try again.")
        if reply.failed or (ended.exit_code != 0 and not reply.text):
            error = failure(program, reply.failed or " ".join(self._run.grumbles), ended.exit_code)
            logger.warning("plans: the {} program failed (exit {}): {}", program.id, ended.exit_code, error)
            raise error
        text = _whole(reply.text).strip()
        return AgentTurn(text, (), "done" if text else "empty", self)
