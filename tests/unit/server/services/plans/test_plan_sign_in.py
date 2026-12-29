"""A sign-in from start to end, or to wherever the owner or a limit stops it."""

from __future__ import annotations

import threading

import httpx
import pytest
import respx

from shortlist.engine.curator.base import PlanError
from shortlist.server.services.chatgpt import oauth, tokens
from shortlist.server.services.plans import connection, conversation, install, plan, process, sign_in
from shortlist.server.services.plans.connection import Connection
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services import chatgpt_support
from tests.unit.server.services.plans.plans_support import PROGRAM_IDS, alive, app_state, wait_until

CLAUDE = PROGRAMS["claude"]


@pytest.fixture
def state(threaded_sessions, tmp_path, fake, monkeypatch):
    def put_in_place(_program, place, on_percent=lambda _percent: None):
        on_percent(50)
        return install.installed(place) or fake.install(place)

    monkeypatch.setattr(install, "install", put_in_place)
    state = app_state(threaded_sessions, tmp_path)
    yield state
    sign_in.cancel(state)
    _finished()


def _finished() -> None:
    for thread in threading.enumerate():
        if thread.name.startswith("plan-sign-in-"):
            thread.join(timeout=20)
            assert not thread.is_alive()


def _wait_for(under_way: sign_in.SignIn, phase: str) -> None:
    wait_until(lambda: under_way.phase in (phase, "failed", "done"))
    assert under_way.phase == phase, under_way.message


def _saved(state) -> Connection | None:
    with state.sessions() as session:
        return connection.read(SettingsStore(session, state.secrets))


def _pids(fake) -> list[int]:
    return [entry["pid"] for entry in fake.seen()]


def _folder(state, program_id: str):
    return state.config_dir / "plans" / program_id


def _sign_in_to(state, program_id: str = "claude") -> sign_in.SignIn:
    program = PROGRAMS[program_id]
    under_way = sign_in.begin(state, program)
    if program.pastes_code:
        _wait_for(under_way, "waiting")
        sign_in.paste(state, "the-code#made-up")
    _finished()
    return under_way


ACCOUNTS = {
    "codex": "",
    "claude": "owner@example.com",
    "copilot": "octo-owner",
    "grok": "owner@example.com",
    "google": "owner@example.com",
}


@pytest.mark.parametrize("program_id", PROGRAM_IDS)
def test_a_whole_sign_in_keeps_the_plan(state, fake, program_id):
    program = PROGRAMS[program_id]
    fake.steer(approved=False)
    under_way = sign_in.begin(state, program)
    _wait_for(under_way, "waiting")

    assert under_way.url.split("/")[2] in program.sign_in_hosts
    assert under_way.percent == 50
    assert bool(under_way.code) is not program.pastes_code
    if program.pastes_code:
        sign_in.paste(state, " the-code#made-up \n")
        assert [e["pasted"] for e in _until_pasted(fake)] == ["the-code#made-up"]
    fake.steer(approved=True)
    _finished()

    assert (under_way.phase, under_way.message) == ("done", "")
    assert _saved(state) == Connection(program_id, ACCOUNTS[program_id])
    assert not any(alive(pid) for pid in _pids(fake))


def _until_pasted(fake) -> list[dict]:
    wait_until(lambda: any("pasted" in entry for entry in fake.seen()))
    return [entry for entry in fake.seen() if "pasted" in entry]


@pytest.mark.parametrize("half", ["abc123", "abc123#", "two words#x"])
def test_half_a_code_is_refused_before_the_program_sees_it(state, fake, half):
    under_way = sign_in.begin(state, CLAUDE)
    _wait_for(under_way, "waiting")

    with pytest.raises(PlanError, match="isn't the whole code") as error:
        sign_in.paste(state, half)

    assert half not in str(error.value)
    assert under_way.phase == "waiting"
    assert not any("pasted" in entry for entry in fake.seen())


@pytest.mark.parametrize("program_id", ["claude", "google"])
def test_a_wrong_code_fails_the_sign_in(state, fake, program_id):
    fake.steer(login="wrong-code")

    under_way = _sign_in_to(state, program_id)

    title = PROGRAMS[program_id].title
    assert (under_way.phase, under_way.message) == (
        "failed",
        f"{title} didn't accept that code. Start again, and copy all of it.",
    )
    assert _saved(state) is None
    # Nothing was accepted, so the download is kept for the next try and there is nothing to sign out of.
    assert install.installed(connection.place_of(state, PROGRAMS[program_id]))
    assert not any("logout" in command for command in fake.commands())


def test_a_code_with_no_sign_in_waiting_is_refused(state):
    with pytest.raises(PlanError, match="no longer waiting"):
        sign_in.paste(state, "a#b")


def test_a_program_that_needs_no_code_takes_none(state, fake):
    fake.steer(login="hang")
    under_way = sign_in.begin(state, PROGRAMS["copilot"])
    _wait_for(under_way, "waiting")

    with pytest.raises(PlanError, match="no longer waiting"):
        sign_in.paste(state, "a#b")


@pytest.mark.parametrize(
    ("how", "message"),
    [
        ("no-link", "Claude couldn't start a sign-in. Try again in a moment."),
        ("ends", "The Claude sign-in ended before it was finished. Start again."),
    ],
)
def test_a_sign_in_the_program_ends_is_said(state, fake, how, message):
    fake.steer(login=how)

    under_way = sign_in.begin(state, CLAUDE)
    _finished()

    assert (under_way.phase, under_way.message) == ("failed", message)
    assert "PROGRAM-WORDS" not in under_way.message


def test_a_program_that_exits_well_but_holds_no_sign_in_fails(state, fake):
    fake.steer(status="out")

    under_way = _sign_in_to(state)

    assert under_way.phase == "failed"
    assert _saved(state) is None


def test_a_download_that_fails_says_why(state, monkeypatch):
    def broken(*_args):
        raise install.InstallError("Shortlist couldn't download it.")

    monkeypatch.setattr(install, "install", broken)

    under_way = sign_in.begin(state, CLAUDE)
    _finished()

    assert (under_way.phase, under_way.message) == ("failed", "Shortlist couldn't download it.")


def test_anything_unforeseen_is_said_without_its_words(state, monkeypatch):
    def broken(*_args):
        raise ZeroDivisionError("made-up-secret")

    monkeypatch.setattr(install, "install", broken)

    under_way = sign_in.begin(state, CLAUDE)
    _finished()

    assert (under_way.phase, under_way.message) == ("failed", "Shortlist couldn't sign in to Claude. Start again.")


class _SlowDownload:
    def __init__(self, fake, monkeypatch):
        self.fake, self.going_on, self.started = fake, threading.Event(), threading.Event()
        monkeypatch.setattr(install, "install", self)

    def __call__(self, _program, place, on_percent):
        self.started.set()
        assert self.going_on.wait(20)
        on_percent(80)
        return self.fake.install(place)


def test_cancelling_while_downloading_starts_nothing(state, fake, monkeypatch):
    download = _SlowDownload(fake, monkeypatch)
    under_way = sign_in.begin(state, CLAUDE)
    assert download.started.wait(20)
    assert under_way.phase == "downloading"

    sign_in.cancel(state)
    download.going_on.set()
    _finished()

    assert sign_in.current(state) is None
    assert fake.seen() == []
    assert not conversation._locks["claude"].locked()


def test_cancelling_while_the_program_starts_stops_it(state, fake, monkeypatch):
    fake.steer(login="hang-before-link")
    start = process.start
    started: list = []

    def cancel_as_it_starts(*args, **kwargs):
        started.append(start(*args, **kwargs))
        sign_in.cancel(state)
        return started[-1]

    monkeypatch.setattr(process, "start", cancel_as_it_starts)

    sign_in.begin(state, CLAUDE)
    _finished()

    assert [running.poll() is not None for running in started] == [True]
    assert sign_in.current(state) is None
    assert _saved(state) is None


def test_cancelling_while_it_waits_stops_the_program(state, fake):
    under_way = sign_in.begin(state, CLAUDE)
    _wait_for(under_way, "waiting")

    sign_in.cancel(state)

    wait_until(lambda: not any(alive(pid) for pid in _pids(fake)))
    _finished()
    assert sign_in.current(state) is None
    assert _saved(state) is None


@pytest.mark.parametrize("connected_already", [False, True])
def test_cancelling_after_it_was_accepted_drops_the_login_unless_it_is_the_plan(
    state, fake, monkeypatch, connected_already
):
    if connected_already:
        connection.save(state, Connection("claude", "before@example.com"))

    def cancel_instead_of_trying(*_args):
        sign_in.cancel(state)
        return ""

    monkeypatch.setattr(sign_in, "_try_it", cancel_instead_of_trying)

    _sign_in_to(state)

    assert _folder(state, "claude").exists() is connected_already
    assert (["auth", "logout"] in fake.commands()) is not connected_already
    # The saved plan already runs on the new sign-in, so it takes the new account.
    assert _saved(state) == (Connection("claude", "owner@example.com") if connected_already else None)


def test_another_sign_in_takes_the_place_of_the_first(state, fake):
    first = sign_in.begin(state, CLAUDE)
    _wait_for(first, "waiting")
    [pid] = [entry["pid"] for entry in fake.seen() if entry.get("command") == ["auth", "login", "--claudeai"]][:1]

    second = sign_in.begin(state, PROGRAMS["google"])
    _wait_for(second, "waiting")

    assert first.cancelled
    wait_until(lambda: not alive(pid))
    assert sign_in.current(state) is second


def test_it_ends_when_the_owner_takes_too_long(state, fake, monkeypatch):
    monkeypatch.setattr(sign_in, "_PATIENCE_S", 0.2)
    fake.steer(login="hang-before-link")

    under_way = sign_in.begin(state, CLAUDE)
    _finished()

    assert (under_way.phase, under_way.message) == (
        "failed",
        "Claude couldn't start a sign-in. Try again in a moment.",
    )
    assert under_way.process.returncode < 0  # Stopped, where one that failed by itself says so with a code.
    assert not any(alive(pid) for pid in _pids(fake))


def test_it_ends_when_a_code_is_not_taken(state, fake, monkeypatch):
    monkeypatch.setattr(sign_in, "_CODE_S", 0.2)
    fake.steer(login="deaf")

    under_way = _sign_in_to(state)

    assert (under_way.phase, under_way.message) == (
        "failed",
        "Claude didn't accept that code. Start again, and copy all of it.",
    )
    assert not any(alive(pid) for pid in _pids(fake))


@respx.mock
def test_signing_in_takes_the_place_of_the_other_plan_and_of_chatgpt(state, fake):
    connection.save(state, Connection("google", "old@example.com"))
    fake.install(connection.place_of(state, PROGRAMS["google"]))
    process.make_folders(PROGRAMS["google"], connection.place_of(state, PROGRAMS["google"]))
    chatgpt_support.connect(state)
    revoke = respx.post(oauth.REVOKE_URL).respond(200)

    _sign_in_to(state)

    assert _saved(state).id == "claude"
    assert not _folder(state, "google").exists()
    assert ["logout"] in fake.commands()
    assert revoke.call_count == 1
    assert not chatgpt_support.get(state, tokens.CONNECTION_KEY)


@pytest.mark.parametrize(("before", "kept"), [("owner@example.com", True), ("other@example.com", False)])
def test_signing_in_again_keeps_the_consent_only_for_the_same_account(state, before, kept):
    at = "2026-01-01T00:00:00+00:00"
    connection.save(state, Connection("claude", before, "opus", True, at, True))

    _sign_in_to(state)

    assert _saved(state) == Connection("claude", "owner@example.com", "opus", kept, at if kept else "", False, not kept)


@pytest.mark.parametrize("known", [True, False])
def test_another_accounts_sign_in_has_no_consent_even_while_it_is_tried(state, monkeypatch, known):
    connection.save(state, Connection("claude", "other@example.com", "opus", True, "2026-01-01T00:00:00+00:00"))
    allowed: list[bool] = []
    monkeypatch.setattr(sign_in, "_try_it", lambda *_args: allowed.append(_saved(state).background) or "")
    if not known:
        monkeypatch.setattr(type(CLAUDE), "account", lambda *_args: None)

    under_way = _sign_in_to(state)

    assert under_way.phase == ("done" if known else "failed")
    assert allowed == ([False] if known else [])
    assert (_saved(state).background, _saved(state).undecided) == (False, True)


def test_a_sign_in_cancelled_once_the_program_kept_it_holds_scheduled_rows(state, fake):
    connection.save(state, Connection("claude", "other@example.com", "opus", True, "2026-01-01T00:00:00+00:00"))
    fake.steer(login="lingers")
    under_way = sign_in.begin(state, CLAUDE)
    _wait_for(under_way, "waiting")
    sign_in.paste(state, "the-code#made-up")
    wait_until(lambda: any("kept" in entry for entry in fake.seen()))

    sign_in.cancel(state)
    _finished()

    # Whose sign-in the folder holds now is not known, so nothing is made by itself and no API key is used instead.
    with pytest.raises(PlanError, match="Scheduled rows are waiting"):
        plan.plan_curator(state, plan.PlanUse.SCHEDULED_LIST)
    assert not plan.scheduled_allowed(state)

    plan.choose(state, plan.plan_of(state), model=None, background=True)

    assert plan.scheduled_allowed(state)
    assert plan.plan_curator(state, plan.PlanUse.SCHEDULED_LIST) is not None


def test_an_accepted_sign_in_left_to_a_newer_one_ends_with_it(state, fake, monkeypatch):
    newer: list[sign_in.SignIn] = []

    def cancel_and_start_again(*_args):
        sign_in.cancel(state)
        newer.append(sign_in.begin(state, CLAUDE))
        return ""

    monkeypatch.setattr(sign_in, "_try_it", cancel_and_start_again)
    first = sign_in.begin(state, CLAUDE)
    _wait_for(first, "waiting")
    sign_in.paste(state, "the-code#made-up")
    wait_until(lambda: first.phase == "failed")
    _wait_for(newer[0], "waiting")
    assert _folder(state, "claude").exists()

    sign_in.cancel(state)
    _finished()

    assert ["auth", "logout"] in fake.commands()
    assert not _folder(state, "claude").exists()


def test_a_plan_at_its_limit_still_connects_and_says_so(state, fake):
    fake.steer(run="FAIL limit")

    under_way = _sign_in_to(state)

    assert (under_way.phase, under_way.message) == (
        "done",
        "You've reached a limit of your Claude plan. Wait a while, then try again.",
    )
    assert _saved(state).id == "claude"


def test_a_sign_in_the_company_turns_away_is_not_kept(state, fake):
    fake.steer(run="FAIL signed-out")

    under_way = _sign_in_to(state)

    assert under_way.phase == "failed"
    assert "didn't accept the sign-in" in under_way.message
    assert _saved(state) is None
    assert ["auth", "logout"] in fake.commands()
    assert not _folder(state, "claude").exists()


@pytest.mark.parametrize(
    ("consent", "program_id", "waits"),
    [
        ({"background": True}, "codex", True),
        ({"background": False, "undecided": True}, "codex", True),
        ({"background": False}, "codex", False),
        ({"background": True}, "claude", False),
    ],
)
@respx.mock
def test_scheduled_rows_wait_when_chatgpt_is_signed_in_to_through_its_program(state, fake, consent, program_id, waits):
    respx.post(oauth.REVOKE_URL).respond(200)
    chatgpt_support.connect(state)
    chatgpt_support.put(state, tokens.CONSENT_KEY, consent)

    _sign_in_to(state, program_id)

    assert _saved(state) == Connection(program_id, ACCOUNTS[program_id], undecided=waits)
    with state.sessions() as session:
        assert plan.makes_scheduled_lists(SettingsStore(session, state.secrets)) is waits


@pytest.mark.parametrize(("allowed", "waits"), [({"background": True}, True), ({"undecided": True}, True), ({}, False)])
@respx.mock
def test_scheduled_rows_wait_when_chatgpt_is_signed_in_to_the_other_way(state, fake, monkeypatch, allowed, waits):
    connection.save(state, Connection("codex", **allowed))
    under_way = sign_in.begin(state, None)
    nonce = httpx.URL(under_way.url).params["nonce"]
    respx.post(oauth.TOKEN_URL).respond(200, json=chatgpt_support.token_response(nonce))
    respx.get(oauth.JWKS_URL).respond(200, json=chatgpt_support.JWKS)

    asked = []
    real = connection.sign_out
    monkeypatch.setattr(
        connection, "sign_out", lambda state: (asked.append(plan.plan_of(state).undecided), real(state))
    )

    sign_in.paste(state, _chatgpt_address(under_way.url))

    # Already true when the new sign-in is first there: nothing may run in between.
    assert (asked, plan.plan_of(state).undecided) == ([waits], waits)
    assert _saved(state) is None


def _chatgpt_address(url: str) -> str:
    query = httpx.URL(url).params
    fields = {"code": "made-up-code", "state": query["state"], "client_id": chatgpt_support.CLIENT_ID}
    return f"{oauth.REDIRECT_URI}?{httpx.QueryParams(fields)}"


@respx.mock
def test_pasting_the_chatgpt_address_finishes_and_drops_a_program_plan(state, fake):
    connection.save(state, Connection("claude"))
    fake.install(connection.place_of(state, CLAUDE))
    under_way = sign_in.begin(state, None)
    assert (under_way.id, under_way.phase) == ("chatgpt", "waiting")
    nonce = httpx.URL(under_way.url).params["nonce"]
    respx.post(oauth.TOKEN_URL).respond(200, json=chatgpt_support.token_response(nonce))
    respx.get(oauth.JWKS_URL).respond(200, json=chatgpt_support.JWKS)

    sign_in.paste(state, _chatgpt_address(under_way.url))

    assert under_way.phase == "done"
    assert chatgpt_support.get(state, tokens.CONNECTION_KEY)
    assert _saved(state) is None
    assert not _folder(state, "claude").exists()


def test_a_wrong_chatgpt_address_keeps_waiting(state):
    under_way = sign_in.begin(state, None)

    with pytest.raises(PlanError) as error:
        sign_in.paste(state, "https://example.test/?code=made-up")

    assert str(error.value) == oauth.WRONG_ADDRESS
    assert under_way.phase == "waiting"


def test_a_chatgpt_sign_in_times_out(state):
    under_way = sign_in.begin(state, None)
    under_way.ends_at = 0

    assert sign_in.current(state).phase == "failed"
    assert under_way.message == oauth.TIMED_OUT
    with pytest.raises(PlanError, match="no longer waiting"):
        sign_in.paste(state, _chatgpt_address(under_way.url))


def test_cancelling_chatgpt_forgets_the_pending_sign_in(state):
    sign_in.begin(state, None)
    assert state.chatgpt_pending is not None

    sign_in.cancel(state)

    assert state.chatgpt_pending is None
    assert sign_in.current(state) is None


def _leftovers() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "plan-leftovers"]


def _installed_and_signed_in(state, fake, program_id: str) -> None:
    program = PROGRAMS[program_id]
    place = connection.place_of(state, program)
    process.make_folders(program, place)
    fake.install(place)


def test_leftover_programs_are_signed_out_and_removed_and_the_plan_is_left(state, fake):
    for program_id in ("claude", "grok", "google"):
        _installed_and_signed_in(state, fake, program_id)
    connection.save(state, Connection("google"))

    sign_in.clear_leftovers(state)
    for thread in _leftovers():
        thread.join(timeout=20)

    assert [_folder(state, p).exists() for p in ("claude", "grok", "google")] == [False, False, True]
    assert sorted(fake.commands()) == [["auth", "logout"], ["logout"]]
    assert _saved(state) == Connection("google")


def test_with_no_leftovers_nothing_is_started(state, fake):
    _installed_and_signed_in(state, fake, "claude")
    connection.save(state, Connection("claude"))

    sign_in.clear_leftovers(state)

    assert _leftovers() == []
    assert fake.seen() == []
