"""Ask Shortlist: what the model is offered, what it cannot do, and when a question stops."""

import asyncio
from datetime import UTC, datetime

import pytest
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent
from sqlalchemy import select

from shortlist.engine.curator.base import AgentTurn, ThreadLocalTokenCounts
from shortlist.server.assistant import ask
from shortlist.server.assistant.adapters import request as request_adapter
from shortlist.server.assistant.adapters.run import ConfiguredRunAdapter, validate_execution_in_session
from shortlist.server.assistant.changes import ChangeError, ChangeService
from shortlist.server.assistant.tools import register_tools
from shortlist.server.assistant_auth.repository import ensure_ask_grant
from shortlist.server.db.assistant_models import AssistantChange, AssistantRequestDispatch
from shortlist.server.db.models import Job, RequestCandidate, Run, Server
from tests.unit.engine.agent.support import ScriptedCurator, calls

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


def _ask(env, curator, *, cancelled=None):
    async def question():
        return await ask.run_ask(
            env.state,
            curator,
            [{"role": "owner", "text": "Reject that title."}],
            "/requests",
            lambda _line: None,
            cancelled or asyncio.Event(),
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


def test_the_watch_report_is_not_an_mcp_tool(env):
    server = MCPServer("mcp")
    register_tools(server, env.state)

    assert "shortlist_watch_report" not in {tool.name for tool in asyncio.run(server.list_tools())}


def test_the_watch_report_answers(env):
    server = ask.build_ask_server(env.state, ensure_ask_grant(env.state.sessions, 42))

    output = asyncio.run(server.call_tool("shortlist_watch_report", {"days": "7"}))

    assert "recently_watched" in output.content[0].text


def test_the_docs_search_is_not_an_mcp_tool(env):
    server = MCPServer("mcp")
    register_tools(server, env.state)

    assert "shortlist_search_docs" not in {tool.name for tool in asyncio.run(server.list_tools())}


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
    assert curator.seen[1][1][-1][0].text == ask.PREPARED
    assert _untouched(env)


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
    steps = ScriptedCurator(*[look] * 9)

    result = _ask(env, steps)

    assert result.error == ask.TOO_MANY_STEPS and len(steps.seen) == ask.MAX_REPLIES
    assert "Answer now" in steps.seen[-1][1][-1].text

    spender = ScriptedCurator(*[look] * 9, tokens=100_000)
    assert _ask(env, spender).error == ask.TOO_MANY_STEPS
    assert len(spender.seen) == 2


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
