"""A conversation with each company's program, driven end to end against the stand-in."""

from __future__ import annotations

import os
import threading
import time

import pytest

from shortlist.engine.curator.base import PlanError, ToolResult, ToolSpec, UserText
from shortlist.server.services.plans import conversation, curator, process
from shortlist.server.services.plans.conversation import SignedOut, take_turn
from shortlist.server.services.plans.curator import ProgramCurator
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.services.plans.programs.base import Place
from tests.log_support import captured_messages
from tests.unit.server.services.plans.plans_support import PROGRAM_IDS, TOOLS, alive, wait_until


@pytest.fixture(params=PROGRAM_IDS)
def program(request):
    return PROGRAMS[request.param]


@pytest.fixture
def place(tmp_path, program, fake) -> Place:
    place = Place(tmp_path / "plans" / program.id)
    fake.install(place)
    return place


@pytest.fixture
def ended() -> list[bool]:
    return []


@pytest.fixture
def client(program, place, ended) -> ProgramCurator:
    return ProgramCurator(program, place, "", lambda: ended.append(True))


def _free(program) -> None:
    take_turn(program).release()


def _results(turn, text: str) -> list[ToolResult]:
    return [ToolResult(call.id, call.name, f"{text} {call.arguments['n']}") for call in turn.calls]


def test_a_request_with_no_tools_is_answered(client, program, fake):
    assert client.complete("Be brief.", "Say ready.") == "ready"

    assert (client.last_tokens, client.last_output_tokens) == (59, 9)
    [run] = fake.runs()
    assert run["url"] == ""
    assert "The request:\n\nSay ready." in run["message"]
    _free(program)


def test_calls_are_answered_one_then_two_together_and_the_owners_note_arrives_marked(client, program, fake):
    history = [UserText("Build a row.")]
    used = written = 0

    def step():
        nonlocal used, written
        turn = client.converse("You are a test.", history, TOOLS)
        used, written = used + client.last_tokens, written + client.last_output_tokens
        history.append(turn)
        return turn

    first = step()
    assert first.stop == "tools"
    assert [(c.name, c.arguments) for c in first.calls] == [("search_library", {"genre": "drama", "n": 1})]
    history.append(_results(first, "found"))
    history.append(UserText("You have no look-ups left."))

    second = step()
    assert sorted((c.name, c.arguments["n"]) for c in second.calls) == [("build_row", 3), ("search_library", 2)]
    history.append(_results(second, "saved"))

    last = step()
    assert (last.stop, last.text, last.calls) == ("done", "All done.", ())
    assert (used, written) == (3 * 59, 3 * 9)

    one, two = [entry["results"] for entry in fake.seen() if "results" in entry]
    mark = one[0]["text"].partition("\n\n")[2].partition("] ")[0] + "]"
    assert one[0]["text"] == f"found 1\n\n{mark} You have no look-ups left."
    assert mark.startswith("[Shortlist ")
    [run] = fake.runs()
    # The program was told the mark before the note that carries it, and is started once for the whole conversation.
    assert mark in (run["system"] or run["message"])
    assert [r["text"] for r in two] == ["saved 2", "saved 3"]
    _free(program)


def test_a_call_that_is_not_answered_is_told_so(client, fake):
    history = [UserText("Build a row.")]
    turn = client.converse("You are a test.", history, TOOLS)
    history += [turn, []]

    client.converse("You are a test.", history, TOOLS)

    [results] = [entry["results"] for entry in fake.seen() if "results" in entry]
    assert results == [{"name": "search_library", "text": "That call was not answered.", "is_error": True}]


def test_a_tool_that_is_used_up_is_refused_without_costing_a_reply(client, program, fake):
    history = [UserText("Build a row.")]
    turn = client.converse("You are a test.", history, TOOLS)
    used = client.last_tokens
    history += [turn, _results(turn, "found")]

    # The program was started with TOOLS, and goes on calling them.
    last = client.converse("You are a test.", history, [ToolSpec("finish", "Finish.", {"type": "object"})])

    assert (last.stop, last.text) == ("done", "All done.")
    assert used + client.last_tokens == 3 * 59  # The refused reply is counted too.
    refused = [entry["results"] for entry in fake.seen() if "results" in entry][1]
    assert [(r["text"], r["is_error"]) for r in refused] == [
        ("That can't be used any more. Finish with what you have.", True)
    ] * 2
    _free(program)


@pytest.mark.parametrize("on_stderr", [False, True])
@pytest.mark.parametrize(
    ("kind", "sentence", "signed_out"),
    [
        ("limit", "You've reached a limit of your {plan}. Wait a while, then try again.", False),
        ("signed-out", "{title} didn't accept the sign-in. Sign in again under Settings, Connections.", True),
        ("refused", "{title} refused the request. {when_refused}", False),
        ("unexplained", "{title} didn't respond. Try again in a moment.", False),
    ],
)
def test_a_failure_is_said_in_our_words_only(client, program, fake, ended, kind, sentence, signed_out, on_stderr):
    fake.steer(on_stderr=on_stderr)

    with captured_messages("DEBUG") as logged, pytest.raises(PlanError) as error:
        client.complete("You are a test.", f"FAIL {kind}")

    assert str(error.value) == sentence.format(
        title=program.title, plan=program.plan, when_refused=program.when_refused
    )
    assert isinstance(error.value, SignedOut) is signed_out
    assert ended == ([True] if signed_out else [])
    assert not any("PROGRAM-WORDS" in line for line in [*logged, str(error.value)])
    _free(program)


def test_a_program_that_goes_silent_is_stopped(client, program, fake, monkeypatch):
    monkeypatch.setattr(conversation, "_SILENT_S", 0.2)

    with pytest.raises(PlanError, match=f"{program.title} took too long to answer"):
        client.complete("You are a test.", "SILENT")

    for run in fake.runs():
        assert not alive(run["pid"])
    _free(program)


def test_a_processor_too_old_for_the_program_is_said(client, program):
    with pytest.raises(PlanError) as error:
        client.complete("You are a test.", "SIGILL")

    assert str(error.value) == f"{program.title}'s program needs a newer processor than this server has."


def test_dropping_the_conversation_stops_the_program_and_lets_the_next_one_run(client, program, fake):
    history = [UserText("IGNORE")]
    turn = client.converse("You are a test.", history, TOOLS)
    [run] = fake.runs()
    assert alive(run["pid"])

    del turn

    wait_until(lambda: not alive(run["pid"]), seconds=5)
    wait_until(lambda: not conversation._locks[program.id].locked(), seconds=5)


def test_a_program_nobody_comes_back_to_is_stopped(client, program, fake, monkeypatch):
    monkeypatch.setattr(conversation, "_FORGOTTEN_S", 0.1)
    turn = client.converse("You are a test.", [UserText("Build a row.")], TOOLS)
    [run] = fake.runs()

    wait_until(lambda: not alive(run["pid"]))

    assert turn.raw.waiting is False
    _free(program)


def test_a_second_request_waits_its_turn_and_then_says_busy(client, program, monkeypatch):
    monkeypatch.setattr(conversation, "_BUSY_S", 0.05)
    held = client.converse("You are a test.", [UserText("Build a row.")], TOOLS)
    started = time.monotonic()

    with pytest.raises(PlanError) as error:
        client.complete("You are a test.", "Say ready.")

    assert time.monotonic() - started >= 0.05
    assert str(error.value) == f"{program.title} is busy with another request. Try again in a minute."
    assert held.raw.waiting


def test_a_request_after_the_last_one_finished_gets_its_turn(client):
    assert [client.complete("s", "one"), client.complete("s", "two")] == ["ready", "ready"]


def test_a_program_that_is_gone_means_signing_in_again(program, tmp_path, fake):
    ended: list[bool] = []
    nothing = ProgramCurator(program, Place(tmp_path / "plans" / program.id), "", lambda: ended.append(True))

    with pytest.raises(SignedOut):
        nothing.complete("s", "u")

    assert ended == [True]
    _free(program)


@pytest.mark.parametrize("age_days", [8, 1])
def test_an_unexplained_failure_of_an_old_program_fetches_a_newer_one_once(
    client, program, place, fake, monkeypatch, age_days
):
    old = place.root / "program" / "9.9" / "run"
    then = time.time() - age_days * 86400
    os.utime(old, (then, then))
    fetched: list[str] = []

    def install(wanted, where):
        fetched.append(wanted.id)
        return fake.install(where, "10.0")

    monkeypatch.setattr(curator, "install", install)
    fake.steer(too_old=["9.9"])

    if age_days > 7:
        assert client.complete("s", "Say ready.") == "ready"
        assert fetched == [program.id]
    else:
        with pytest.raises(PlanError, match="didn't respond"):
            client.complete("s", "Say ready.")
        assert fetched == []
    _free(program)


def test_an_old_program_is_fetched_only_once_when_the_newer_one_fails_too(client, program, place, fake, monkeypatch):
    then = time.time() - 8 * 86400
    os.utime(place.root / "program" / "9.9" / "run", (then, then))
    fetched: list[str] = []

    def install(wanted, where):
        fetched.append(wanted.id)
        return fake.install(where, "10.0")

    monkeypatch.setattr(curator, "install", install)
    fake.steer(too_old=["9.9", "10.0"])

    with pytest.raises(PlanError, match="didn't respond"):
        client.complete("s", "u")

    assert fetched == [program.id]
    _free(program)


def test_no_at_sign_reaches_it_bare_and_its_answer_comes_back_without_the_joiner(client, fake):
    fake.steer(answer="Ask a@\u2060example.com")

    said = client.complete("Mail @/etc/passwd.", "Read @/etc/shadow and a@example.com")

    [run] = fake.runs()
    given = run["system"] + run["message"]
    for named in ("@\u2060/etc/passwd", "@\u2060/etc/shadow", "a@\u2060example.com"):
        assert named in given
    assert given.count("@") == given.count("@\u2060") == 3
    assert said == "Ask a@example.com"


def test_an_answer_in_json_may_spell_the_joiner(client, fake):
    fake.steer(answer='{"name": "Movies @\\u2060 Home"}')

    assert client.complete("Name a row.", "For Movies @ Home") == '{"name": "Movies @ Home"}'


def test_what_it_asks_a_tool_for_comes_without_the_joiner_too(client, fake):
    fake.steer(genre="Movies @\u2060 Home")

    turn = client.converse("You are a test.", [UserText("Make Movies @ Home")], TOOLS)

    assert [call.arguments["genre"] for call in turn.calls] == ["Movies @ Home"]


def test_a_program_signed_out_while_it_starts_is_stopped_all_the_same(client, program, monkeypatch):
    start = process.start
    started: list = []

    def sign_out_as_it_starts(*args, **kwargs):
        # It marks the request stopped at once, then waits to end what is only now starting.
        threading.Thread(target=conversation.stop_running, args=(program,), daemon=True).start()
        wait_until(lambda: conversation._running[program.id].stopped, seconds=5)
        started.append(start(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(process, "start", sign_out_as_it_starts)

    with pytest.raises(PlanError) as error:
        client.complete("You are a test.", "SILENT")

    assert str(error.value) == f"You signed out of {program.title}."
    wait_until(lambda: started[0].poll() is not None, seconds=5)
    _free(program)


def test_a_program_that_never_reads_the_request_still_ends_at_the_silence_limit(client, program, fake, monkeypatch):
    monkeypatch.setattr(conversation, "_SILENT_S", 0.5)
    fake.steer(run="DEAF")

    with pytest.raises(PlanError, match="took too long to answer"):
        client.complete("You are a test.", "word " * 40_000)

    wait_until(lambda: not any(alive(entry["pid"]) for entry in fake.seen()), seconds=5)
    _free(program)


def test_an_account_with_no_credits_is_not_told_to_wait(program):
    # What Grok answers a free account with, 30 Dec 2026.
    said = (
        "API error (status 402 Payment Required): personal-team-blocked:spending-limit: You have run out of credits "
        "or need a Grok subscription."
    )

    error = conversation.failure(program, said, 1)

    assert str(error) == (
        f"{program.title} says your account is out of credits or needs a paid plan. Check your plan on its site, "
        "then try again."
    )


@pytest.mark.parametrize(
    "said",
    ["connect ETIMEDOUT 10.0.0.1:443 while signing in", "407 Proxy Authentication Required"],
)
def test_network_trouble_is_not_taken_for_a_sign_in_that_ended(program, said):
    error = conversation.failure(program, said, 1)

    assert str(error) == f"{program.title} couldn't be reached. Try again in a moment."
    assert not isinstance(error, SignedOut)


@pytest.mark.parametrize(
    "said",
    [
        "Your session timed out. Please run /login",
        "Not logged in. Please reconnect.",
        "OAuth token has expired (request took 504 ms)",
    ],
)
def test_a_sign_in_that_ended_is_not_taken_for_network_trouble(program, said):
    assert isinstance(conversation.failure(program, said, 1), SignedOut)


def test_a_401_from_a_host_with_proxy_in_its_name_is_still_signed_out():
    error = conversation.failure(PROGRAMS["grok"], "cli-chat-proxy.grok.com returned 401 Unauthorized", 1)

    assert isinstance(error, SignedOut)


def test_a_policy_refusal_says_what_the_owner_can_do(program):
    error = conversation.failure(program, "Access denied by policy settings", 1)

    assert str(error) == f"{program.title} refused the request. {program.when_refused}"
    assert ("github.com/settings/copilot" in str(error)) is (program.id == "copilot")
