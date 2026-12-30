"""Ask Shortlist: what the model is offered, what it cannot do, and when a question stops."""

import asyncio
import time
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import UnexpectedToolError
from mcp_types import CallToolResult, TextContent
from sqlalchemy import select

from shortlist.engine.curator.base import AgentTurn, ThreadLocalTokenCounts
from shortlist.server.assistant import ask
from shortlist.server.assistant.adapters import request as request_adapter
from shortlist.server.assistant.adapters.row import RowAdapter
from shortlist.server.assistant.adapters.run import ConfiguredRunAdapter, validate_execution_in_session
from shortlist.server.assistant.changes import ChangeError, ChangeService
from shortlist.server.assistant.runtime import build_change_service
from shortlist.server.assistant.tools import register_tools
from shortlist.server.assistant_auth.policy import AuthorizationDenied
from shortlist.server.assistant_auth.repository import ensure_ask_grant
from shortlist.server.db.assistant_models import AssistantChange, AssistantRequestDispatch
from shortlist.server.db.models import Job, RequestCandidate, Run, Server, User
from shortlist.server.services.library.find import Filters
from shortlist.server.settings_store import SettingsStore
from tests.unit.engine.agent.support import ScriptedCurator, calls
from tests.unit.server.assistant.assistant_fixtures import candidate

REFUSED_TOOLS = frozenset(
    f"shortlist_{name}"
    for name in (
        "get_instance",
        "start_connection",
        "get_connection_status",
        "check_connection",
        "get_change",
        "apply_change",
        "get_operation",
        "cancel_operation",
        "get_activity",
    )
)

DONE = AgentTurn(text="Here you go.", calls=(), stop="done", raw=None)
PLAN = ("shortlist_plan_requests", {"request": {"action": "reject", "candidate_ids": [1]}})


@pytest.fixture
def env(request_env):
    """The request tests' install as the app is without SHORTLIST_MCP_URL."""
    state = request_env.state
    state.assistant_auth = None
    state.base_path = ""
    state.assistant_changes = request_env.service
    state.owner_account_id = lambda: 42
    return request_env


def _ask(env, curator, *, cancelled=None, private_already=False):
    async def question():
        return await ask.run_ask(
            env.state,
            curator,
            [{"role": "owner", "text": "Reject that title."}],
            "/requests",
            lambda _line: None,
            cancelled or asyncio.Event(),
            private_already=private_already,
        )

    return asyncio.run(question())


def _untouched(env) -> bool:
    with env.state.sessions() as session:
        return (
            all(change.operation_id is None for change in session.scalars(select(AssistantChange)))
            and session.get(RequestCandidate, 1).status != "rejected"
        )


def _tools(env):
    server = ask.build_ask_server(env.state, ensure_ask_grant(env.state.sessions, 42))
    return {tool.name: tool for tool in asyncio.run(server.list_tools())}


def test_every_tool_is_offered_or_listed_as_refused(env):
    assert not ask.ASK_TOOLS & REFUSED_TOOLS
    assert set(_tools(env)) == ask.ASK_TOOLS | REFUSED_TOOLS


def test_offered_tools_only_read_or_plan(env):
    tools = _tools(env)
    for name in ask.ASK_TOOLS:
        planning = name.startswith("shortlist_plan_") or name == "shortlist_preview_row"
        assert tools[name].annotations.read_only_hint or planning, name


def test_the_panels_own_look_ups_are_not_mcp_tools(env):
    server = MCPServer("mcp")
    register_tools(server, env.state)

    for_mcp = {tool.name for tool in asyncio.run(server.list_tools())}

    assert set(_tools(env)) - for_mcp == {
        f"shortlist_{name}"
        for name in (
            "search_docs",
            "watch_report",
            "person_watches",
            "find_picks",
            "server_status",
            "search_library",
            "report_bug",
            "report_privately",
        )
    }


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("watch_report", {}),
        ("person_watches", {"person": "x"}),
        ("find_picks", {"title": "x"}),
        ("server_status", {}),
        ("search_library", {"words": "x"}),
        ("report_bug", {"title": "x", "what_happened": "x", "expected": "x"}),
    ],
)
def test_a_look_up_needs_the_permission_for_what_it_reads(env, monkeypatch, tool, arguments):
    none = replace(ensure_ask_grant(env.state.sessions, 42), capabilities=frozenset())
    monkeypatch.setattr(ask.AuthGrantPolicy, "current_grant", lambda *_: none)
    server = ask.build_ask_server(env.state, none)

    with pytest.raises(UnexpectedToolError) as refused:
        asyncio.run(server.call_tool(f"shortlist_{tool}", arguments))

    assert isinstance(refused.value.__cause__, AuthorizationDenied)


def test_the_watch_report_answers(env):
    server = ask.build_ask_server(env.state, ensure_ask_grant(env.state.sessions, 42))

    output = asyncio.run(server.call_tool("shortlist_watch_report", {"days": "7"}))

    assert "newest_watches" in output.content[0].text


def test_the_library_search_passes_every_filter_on(env, monkeypatch):
    asked = []
    monkeypatch.setattr(ask.ask_lookups, "search_library", lambda _state, *rest: asked.append(rest) or {})
    server = ask.build_ask_server(env.state, ensure_ask_grant(env.state.sessions, 42))
    wanted = {
        "words": "space",
        "media": "movie",
        "min_imdb": 8.5,
        "genre": "Drama",
        "age_rating": "R",
        "country": "France",
        "year_from": 1990,
        "year_to": 1999,
        "max_minutes": 90,
        "sort": "newest",
    }

    asyncio.run(server.call_tool("shortlist_search_library", wanted))

    assert asked == [("space", "movie", Filters(8.5, "Drama", "R", "France", 1990, 1999, 90), "newest")]


@pytest.fixture
def sydney(monkeypatch):
    monkeypatch.setenv("TZ", "Australia/Sydney")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_the_model_reads_times_as_the_owners_clock_shows_them(env, sydney):
    with env.state.sessions() as session:
        began = datetime(2026, 12, 28, 2, 25, tzinfo=UTC)
        session.add(Run(trigger="schedule", status="ok", began_at=began, stats={"scope": {"row_slugs": ["movies"]}}))
        session.commit()
    curator = ScriptedCurator(calls(("shortlist_list_runs", {"request": {}})), DONE)

    _ask(env, curator)

    answer = curator.seen[1][1][-1][0].text
    assert '"began_at": "2026-12-28 13:25"' in answer and "+00:00" not in answer


def test_the_look_ups_only_ask_has_give_local_times_too(env, sydney, monkeypatch):
    found = {"last_runs": [{"started": "2026-12-28T02:25:00+00:00"}]}
    monkeypatch.setattr(ask.ask_lookups, "server_status", lambda _state: found)
    curator = ScriptedCurator(calls(("shortlist_server_status", {})), DONE)

    _ask(env, curator)

    answer = curator.seen[1][1][-1][0].text
    assert "2026-12-28 13:25" in answer and "+00:00" not in answer


def test_a_date_that_is_not_one_is_left_alone(sydney):
    said = "2026-99-01T00:00:00Z and 9999-12-31T23:59:59Z"

    assert ask._for_the_model(said) == said


def test_no_email_address_reaches_the_ai(env):
    with env.state.sessions() as session:
        account = {"plex_account_id": 77, "username": "jane.doe@example.com", "slug": "jane-doe"}
        session.add(User(enabled=True, user_type="shared", **account))
        SettingsStore(session).set("email.from_address", "owner@example.com")
        session.commit()
    looks = calls(
        ("shortlist_list_people", {"request": {}}),
        ("shortlist_get_configuration", {"request": {"group": "notifications"}}),
        ("shortlist_person_watches", {"person": "jane.doe@example.com x"}),
    )
    curator = ScriptedCurator(looks, DONE)

    _ask(env, curator)

    people, settings, failed = [answer.text for answer in curator.seen[1][1][-1]]
    assert "jane.doe@(hidden)" in people and "owner@(hidden)" in settings
    assert "called 'jane.doe@(hidden) x'" in failed
    assert "example.com" not in people + settings + failed


def test_the_model_reads_the_docs_it_searches_for(env):
    curator = ScriptedCurator(calls(("shortlist_search_docs", {"words": "single sign-on"})), DONE)

    _ask(env, curator)

    answer = curator.seen[1][1][-1][0]
    assert not answer.is_error
    assert "https://shortlistapp.dev/guides/single-sign-on/" in answer.text


def test_an_answer_links_only_to_docs_pages_that_exist(env):
    spelled_out = AgentTurn(
        text="See [the guide](https://shortlistapp.dev/sarah-watched-dune).", calls=(), stop="done", raw=None
    )

    assert _ask(env, ScriptedCurator(spelled_out)).text == "See [the guide](https://shortlistapp.dev/)."


def test_an_install_without_the_docs_says_so(env, monkeypatch):
    monkeypatch.setattr(ask.docs, "parts", lambda: ())
    curator = ScriptedCurator(calls(("shortlist_search_docs", {"words": "single sign-on"})), DONE)

    _ask(env, curator)

    answer = curator.seen[1][1][-1][0]
    assert answer.is_error and "docs are missing" in answer.text


def test_a_call_to_apply_is_refused_and_changes_nothing(env):
    curator = ScriptedCurator(
        calls(PLAN),
        calls(("shortlist_apply_change", {"request": {"change_id": "x", "idempotency_key": "12345678"}})),
        DONE,
    )

    _ask(env, curator)

    refusal = curator.seen[2][1][-1][0]
    assert refusal.is_error and refusal.text == "That tool is not available."
    assert _untouched(env)


def test_a_plan_returns_a_card_and_applies_nothing(env):
    curator = ScriptedCurator(calls(PLAN), DONE)

    result = _ask(env, curator)

    assert len(result.change_ids) == 1 and result.text == "Here you go." and result.error is None
    told = curator.seen[1][1][-1][0].text
    assert "Do it button" in told and "Title 1" in told
    assert _untouched(env)


def _change_row(**values) -> tuple[str, dict]:
    return "shortlist_plan_row", {"request": {"action": "update", "row_id": 1, "values": values}}


def _new_row(name: str, **values) -> tuple[str, dict]:
    request = {
        "action": "create",
        "template_id": "from-the-vault",
        "values": {"name": name, "enabled": False, **values},
    }
    return "shortlist_plan_row", {"request": request}


@pytest.fixture
def row_env(env):
    env.service.adapters["row"] = RowAdapter(env.state)
    return env


def _headings(env, result) -> list[str]:
    with env.state.sessions() as session:
        return [session.get_one(AssistantChange, change).summary["description"] for change in result.change_ids]


def test_the_model_is_told_what_the_card_says_and_can_put_it_right(row_env):
    curator = ScriptedCurator(calls(_change_row(max_year=2005)), calls(_change_row(min_year=2005)), DONE)

    result = _ask(row_env, curator)

    first, second = (curator.seen[step][1][-1][0].text for step in (1, 2))
    assert "Newest year" in first and "earlier card" not in first
    # What the first card said goes back too, so a second, different change to the row does not lose it.
    said, replaced = second.split("your earlier card, which said:")
    assert "Oldest year" in said and "Newest year" in replaced
    with row_env.state.sessions() as session:
        (change_id,) = result.change_ids
        assert session.get_one(AssistantChange, change_id).summary["configuration_diff"] == {
            "min_year": {"before": None, "after": 2005}
        }


@pytest.mark.parametrize(
    ("first", "second", "cards"),
    [
        (_new_row("Mine"), _new_row("Mine", size=30), ["Create the row “Mine”, switched off."]),
        (
            _new_row("Mine"),
            _new_row("Yours"),
            ["Create the row “Mine”, switched off.", "Create the row “Yours”, switched off."],
        ),
        (_change_row(size=12), _new_row("Mine"), ["Change the row “Movies”.", "Create the row “Mine”, switched off."]),
    ],
)
def test_only_the_same_change_takes_an_earlier_cards_place(row_env, first, second, cards):
    result = _ask(row_env, ScriptedCurator(calls(first), calls(second), DONE))

    assert _headings(row_env, result) == cards


THEME = {"action": "create", "theme_id": None, "draft": {"name": "Space", "genres": ["Drama"]}}
ROW = {"action": "create", "row_id": None, "template_id": "from-the-vault", "values": {"name": "Mine", "size": 10}}


@pytest.mark.parametrize(
    ("kind", "first", "second", "same"),
    [
        ("theme", THEME, {**THEME, "draft": {"name": "Space", "genres": ["Comedy"]}}, True),
        ("theme", THEME, {**THEME, "draft": {"name": "Heists"}}, False),
        ("setup", {"theme": {"name": "Space"}, "row": ROW}, {"theme": {"name": "Space", "tags": []}, "row": ROW}, True),
        ("row", ROW, {**ROW, "template_id": "seasonal"}, True),
        (
            "row",
            {"action": "update", "row_id": 1, "values": {"size": 12}},
            {"action": "update", "row_id": 1, "values": {"size": 12, "name": "X"}},
            True,
        ),
        (
            "row",
            {"action": "update", "row_id": 1, "values": {"size": 12}},
            {"action": "update", "row_id": 2, "values": {"size": 12}},
            False,
        ),
        ("configuration", {"values": {"a": 1}, "resets": []}, {"values": {"a": 1, "b": 2}, "resets": []}, True),
        ("people", {"person_id": 1, "patch": {"enabled": False}}, {"person_id": 2, "patch": {"enabled": False}}, False),
        ("seasons", {"action": "update", "slug": "diwali"}, {"action": "update", "slug": "easter"}, False),
        ("maintenance", {"task": "cache.refresh"}, {"task": "people.sync"}, False),
        ("requests", {"action": "send", "candidate_ids": [1]}, {"action": "send", "candidate_ids": [2]}, False),
        ("configured_run", {"row_ids": [1], "person_ids": [1]}, {"row_ids": [2], "person_ids": [1]}, False),
        (
            "configured_run",
            {"row_ids": [1], "person_ids": [1], "dry_run": True},
            {"row_ids": [1], "person_ids": [1], "dry_run": False},
            True,
        ),
    ],
)
def test_a_change_is_the_same_one_when_it_is_to_the_same_thing(env, kind, first, second, same):
    with env.state.sessions() as session:
        for change_id, intent in (("one", first), ("two", second)):
            session.add(
                AssistantChange(
                    id=change_id,
                    grant_id="g",
                    owner_account_id=42,
                    client_id="c",
                    grant_revision=1,
                    kind=kind,
                    intent=intent,
                    dependencies={},
                    requirements={},
                    effects=[],
                    summary={},
                    content_hash="h",
                    expires_at=datetime.now(UTC),
                )
            )
        session.commit()

    assert (ask._card(env.state, "one").about == ask._card(env.state, "two").about) is same


def test_every_kind_of_change_says_what_makes_two_of_them_the_same(env):
    assert set(ask._DONE_TO) == set(build_change_service(env.state).adapters)


def test_two_titles_turned_down_one_by_one_are_two_cards(env):
    with env.state.sessions() as session:
        session.add(candidate(2))
        session.commit()
    second = ("shortlist_plan_requests", {"request": {"action": "reject", "candidate_ids": [2]}})

    assert len(_ask(env, ScriptedCurator(calls(PLAN), calls(second), DONE)).change_ids) == 2


@pytest.mark.parametrize(
    ("said", "heading"),
    [
        ({}, "Create the row “Mine” and switch it on."),
        ({"enabled": True}, "Create the row “Mine” and switch it on."),
        ({"enabled": False}, "Create the row “Mine”, switched off."),
    ],
)
def test_a_new_row_is_switched_on_unless_the_owner_wants_it_off(row_env, said, heading):
    request = {"action": "create", "template_id": "from-the-vault", "values": {"name": "Mine", **said}}

    result = _ask(row_env, ScriptedCurator(calls(("shortlist_plan_row", {"request": request})), DONE))

    assert _headings(row_env, result) == [heading]


def test_a_change_to_a_row_does_not_switch_it_on():
    name, arguments = _change_row(size=12)

    assert ask._with_ask_defaults(ask.ToolCall("1", name, arguments)) == arguments


def test_the_model_is_told_which_field_was_refused_and_that_no_field_is_a_genre(row_env):
    curator = ScriptedCurator(calls(_new_row("Mine", media=["movie"])), DONE)

    result = _ask(row_env, curator)

    assert result.change_ids == []
    assert "Not accepted: media (Input should be a valid string)" in curator.seen[1][1][-1][0].text
    said = _tools(row_env)["shortlist_plan_row"].input_schema["$defs"]["RowIntent"]["properties"]["values"]
    assert "No field picks a genre" in said["description"] and "ai-agent" in said["description"]


def test_the_row_plan_says_which_year_limit_is_which(env):
    said = _tools(env)["shortlist_plan_row"].input_schema["$defs"]["RowIntent"]["properties"]["values"]["description"]

    assert "min_year: Earliest release year" in said and "max_year: Latest release year" in said


def test_the_model_is_told_that_a_length_limit_counts_the_number_itself(env):
    server = ask.build_ask_server(env.state, ensure_ask_grant(env.state.sessions, 42))

    search = next(t for t in asyncio.run(server.list_tools()) if t.name == "shortlist_search_library")

    assert "under 90 minutes is 89" in search.description
    assert '"under 90 minutes" is a limit of 89' in ask.system_prompt("/library")


def test_the_model_is_told_not_to_guess_whether_someone_is_a_man_or_a_woman():
    assert 'or "they", never "he" or "she"' in ask.system_prompt("/users/2")


def test_a_plan_with_no_details_goes_back_to_the_model(env, monkeypatch):
    async def no_details(self, name, arguments):
        return CallToolResult(content=[TextContent(type="text", text="Nothing to plan.")])

    monkeypatch.setattr(MCPServer, "call_tool", no_details)
    curator = ScriptedCurator(calls(PLAN), DONE)

    result = _ask(env, curator)

    assert result.change_ids == [] and result.error is None
    assert curator.seen[1][1][-1][0].text == "Nothing to plan."


def test_tokens_are_counted_from_the_provider_thread(env):
    class Counting(ThreadLocalTokenCounts):
        def converse(self, system, conversation, tools, *, max_tokens=8000):
            self.last_tokens = 1234
            return DONE

    assert _ask(env, Counting()).tokens == 1234


def test_limits_stop_the_question(env):
    look = calls(("shortlist_list_rows", {"request": {}}))
    steps = ScriptedCurator(*[look] * (ask.MAX_REPLIES + 1))

    result = _ask(env, steps)

    assert result.error == ask.TOO_MANY_STEPS and len(steps.seen) == ask.MAX_REPLIES
    assert "Answer now" in steps.seen[-1][1][-1].text
    # A model that looks things up regardless is no longer offered anything to look up with.
    assert set(steps.offered[-2]) > ask._PLAN_TOOLS
    assert set(steps.offered[-1]) == ask._PLAN_TOOLS | {ask._REPORT_TOOL, ask._PRIVATE_TOOL}

    spender = ScriptedCurator(*[look] * 9, tokens=100_000)
    assert _ask(env, spender).error == ask.TOO_MANY_STEPS
    assert len(spender.seen) == 2


def test_the_docs_can_only_be_searched_so_often_for_one_question(env):
    look = calls(("shortlist_search_docs", {"words": "schedule"}))
    curator = ScriptedCurator(*[look] * (ask.MAX_DOC_SEARCHES + 1), DONE)

    result = _ask(env, curator)

    *found, last = [message[0] for message in curator.seen[-1][1] if isinstance(message, list)]
    assert [answer.is_error for answer in found] == [False] * ask.MAX_DOC_SEARCHES
    assert (last.is_error, last.text) == (True, ask._ENOUGH_SEARCHES)
    assert result.text == DONE.text


def test_cancel_makes_no_further_call(env):
    cancelled = asyncio.Event()

    class Stopped(ScriptedCurator):
        def converse(self, system, conversation, tools, *, max_tokens=8000):
            cancelled.set()
            return super().converse(system, conversation, tools, max_tokens=max_tokens)

    curator = Stopped(calls(PLAN), DONE)

    result = _ask(env, curator, cancelled=cancelled)

    assert len(curator.seen) == 1 and result.change_ids == []
    with env.state.sessions() as session:
        assert session.scalars(select(AssistantChange)).all() == []


@pytest.mark.parametrize("client", ["ask", "other"])
def test_ask_request_send_dispatches_without_mcp_url(env, client):
    principal = env.principal if client == "other" else ensure_ask_grant(env.state.sessions, 42)
    service = env.service
    plan = service.prepare(principal, "requests", {"action": "send", "candidate_ids": [1]})
    if client == "ask":
        service.approve(plan["change_id"], owner_account_id=42)
    receipt = service.apply(principal, plan["change_id"], "send-once")
    with env.state.sessions() as session:
        job = session.scalars(select(Job).where(Job.operation_id == receipt["operation_id"])).one()
        job_id, payload = job.id, job.payload

    request_adapter._begin_dispatch(env.state, job_id, payload["entries"][0], payload["settings_revision"])

    with env.state.sessions() as session:
        status = session.scalars(select(AssistantRequestDispatch)).one().status
    assert status == ("external_started" if client == "ask" else "refused")


@pytest.mark.parametrize("client", ["ask", "other"])
def test_ask_run_dispatches_without_mcp_url(run_env, client):
    with run_env.sessions() as session:
        session.add(Server(machine_id="runs", url="http://unused.invalid", owner_account_id=42))
        session.commit()
    principal = ensure_ask_grant(run_env.sessions, 42)
    if client == "other":
        from shortlist.server.assistant_auth.credentials import CredentialHasher
        from shortlist.server.assistant_auth.repository import AssistantAuthRepository

        principal = AssistantAuthRepository(run_env.sessions, CredentialHasher(b"k" * 32)).create_grant(
            owner_account_id=42, client_id="other", name="Other", access_role="manage"
        )
    service = ChangeService(run_env.sessions, {"configured_run": ConfiguredRunAdapter(run_env)})
    plan = service.prepare(principal, "configured_run", {"row_ids": [1], "person_ids": [1], "dry_run": True})
    service.approve(plan["change_id"], owner_account_id=42)
    run_id = service.apply(principal, plan["change_id"], "run-once")["result"]["run_id"]
    run_env.assistant_auth = None

    with run_env.sessions() as session:
        run = session.get(Run, run_id)
        run.began_at = datetime.now(UTC)
        if client == "ask":
            validate_execution_in_session(session, run_env, run)
        else:
            with pytest.raises(ChangeError, match="access is disabled"):
                validate_execution_in_session(session, run_env, run)


REPORT = {"title": "A row fails", "what_happened": "Run fails.", "expected": "Run finishes.", "error": "KeyError: 7"}


def test_a_bug_report_is_shown_to_the_owner_and_the_model_is_told_nothing_was_sent(env):
    curator = ScriptedCurator(calls(("shortlist_report_bug", REPORT)), DONE)

    result = _ask(env, curator)

    assert result.bug_report is not None
    assert result.bug_report.view() == REPORT
    (told,) = curator.seen[1][1][-1]
    assert "Nothing was sent" in told.text and not told.is_error


@pytest.mark.parametrize("order", [("report_bug", "report_privately"), ("report_privately", "report_bug")])
def test_a_privacy_problem_never_leaves_a_public_bug_report(env, order):
    arguments = {"report_bug": REPORT, "report_privately": {}}
    curator = ScriptedCurator(*(calls((f"shortlist_{name}", arguments[name])) for name in order), DONE)

    result = _ask(env, curator)

    assert result.private_report
    assert result.bug_report is None
    (told,) = curator.seen[2][1][-1]
    assert told.text == (ask.PRIVATE if order[-1] == "report_privately" else ask.NO_PUBLIC_REPORT)
    assert told.is_error == (order[-1] == "report_bug")


def test_a_follow_up_can_not_turn_a_privacy_problem_into_a_public_bug_report(env):
    curator = ScriptedCurator(calls(("shortlist_report_bug", REPORT)), DONE)

    result = _ask(env, curator, private_already=True)

    assert result.bug_report is None
    # The private report is on the earlier answer, so it is not shown again.
    assert result.private_report is False
    (told,) = curator.seen[1][1][-1]
    assert (told.text, told.is_error) == (ask.NO_PUBLIC_REPORT, True)


def test_a_bug_report_with_nothing_in_it_goes_back_to_the_model(env):
    curator = ScriptedCurator(calls(("shortlist_report_bug", {**REPORT, "what_happened": " "})), DONE)

    result = _ask(env, curator)

    assert result.bug_report is None
    assert curator.seen[1][1][-1][0].is_error
