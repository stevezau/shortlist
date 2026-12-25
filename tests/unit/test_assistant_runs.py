"""Run plans reject unbudgeted effects and pin explicit execution selectors."""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from unittest.mock import MagicMock

import pytest

from shortlist.server.assistant.changes import ChangeError
from shortlist.server.assistant.run_adapter import RunAdapter, RunIntent
from shortlist.server.db.models import Collection, Theme
from tests.unit.assistant_fixtures import run_env  # noqa: F401


def test_run_requires_explicit_nonempty_selectors():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        RunIntent.model_validate({"row_ids": [], "person_ids": [1], "dry_run": True})
    with pytest.raises(ValidationError):
        RunIntent.model_validate({"row_ids": [1], "person_ids": [1]})


def test_run_projection_is_pure_and_external_effect_is_once(run_env):
    with run_env.sessions() as session:
        plan = RunAdapter(run_env).prepare(session, {"row_ids": [1], "person_ids": [1], "dry_run": True})
        assert not session.new and not session.dirty
        assert plan.effects[0].max_attempts == 1
        assert plan.effects[0].payload == {"run_id": {"$ref": "run_id"}}
        assert "history.use" in plan.requirements.capabilities
        assert plan.requirements.person_ids == (1,)


def test_ai_source_requires_budgeted_dispatch(run_env):
    with run_env.sessions() as session:
        session.get(Collection, 1).candidate_sources = ["llm_web"]
        session.commit()
        with pytest.raises(ChangeError, match="budget"):
            RunAdapter(run_env).prepare(session, {"row_ids": [1], "person_ids": [1], "dry_run": True})


@pytest.mark.parametrize(
    ("row_sources", "default_sources"),
    [
        ([], ["tmdb_similar", "llm_web"]),
        (["llm_web"], ["tmdb_similar"]),
    ],
)
def test_seasonal_rows_exclude_web_search_from_zero_budget_previews(run_env, row_sources, default_sources):
    from shortlist.server.settings_store import SettingsStore

    with run_env.sessions() as session:
        row = session.get(Collection, 1)
        row.seasons = ["halloween"]
        row.candidate_sources = row_sources
        SettingsStore(session, run_env.secrets).set_in_transaction("candidates.sources", default_sources)
        session.commit()

        plan = RunAdapter(run_env).prepare(session, {"row_ids": [1], "person_ids": [1], "dry_run": True})

    assert plan.requirements.provider_calls == 0
    assert plan.summary["external_generation"] is False
    assert plan.summary["provider_calls"] == []


@pytest.mark.parametrize(
    ("row_sources", "default_sources"),
    [
        ([], ["tmdb_similar", "llm_web"]),
        (["llm_web"], ["tmdb_similar"]),
    ],
)
def test_themed_rows_exclude_web_search_from_zero_budget_previews(run_env, row_sources, default_sources):
    from shortlist.server.settings_store import SettingsStore

    with run_env.sessions() as session:
        theme = Theme(slug="spooky", name="Spooky", media=["movie"], genres=["Horror"])
        session.add(theme)
        session.flush()
        row = session.get(Collection, 1)
        row.theme_id = theme.id
        row.candidate_sources = row_sources
        SettingsStore(session, run_env.secrets).set_in_transaction("candidates.sources", default_sources)
        session.commit()

        plan = RunAdapter(run_env).prepare(session, {"row_ids": [1], "person_ids": [1], "dry_run": True})

    assert plan.requirements.provider_calls == 0
    assert plan.summary["external_generation"] is False
    assert plan.summary["provider_calls"] == []


def test_shared_run_rejects_partial_roster(run_env):
    with run_env.sessions() as session:
        session.get(Collection, 1).build = "shared"
        session.commit()
        with pytest.raises(ChangeError, match="roster"):
            RunAdapter(run_env).prepare(
                session,
                {
                    "row_ids": [1],
                    "person_ids": [1],
                    "dry_run": False,
                    "include_shared": True,
                },
            )


def test_run_insert_rolls_back_with_caller(run_env):
    from sqlalchemy import select

    from shortlist.server.db.models import Run

    with run_env.sessions() as session:
        result = RunAdapter(run_env).apply(session, {"row_ids": [1], "person_ids": [1], "dry_run": True})
        assert result.created_run_ids == (result.result["run_id"],)
        session.rollback()
    with run_env.sessions() as session:
        assert list(session.scalars(select(Run))) == []


def _authorized_run(run_env, *, approved=False, owner_managed=False):
    from shortlist.server.assistant.changes import ChangeService
    from shortlist.server.assistant_auth import GrantConstraints, GrantPreset, StoredGrantIdentity
    from shortlist.server.assistant_auth.models import AssistantGrant
    from shortlist.server.assistant_auth.repository import require_current_grant_in_session
    from shortlist.server.db.models import Server

    capabilities = [
        "changes.prepare",
        "runs.preview",
        "history.use",
        "history.providers",
        "activity.read",
        "jobs.cancel",
    ]
    if approved:
        capabilities.remove("history.providers")
    with run_env.sessions() as session:
        session.add(Server(id=1, machine_id="test", url="http://test.invalid", token_enc="test", owner_account_id=42))
        session.add(
            AssistantGrant(
                id="grant-run",
                owner_account_id=42,
                client_id="test",
                name="Test run",
                preset=GrantPreset.OWNER_AUTOMATION.value,
                capabilities=capabilities,
                constraints=(
                    GrantConstraints(owner_managed=True)
                    if owner_managed
                    else GrantConstraints(
                        row_ids=frozenset({1}),
                        person_ids=frozenset({1}),
                        library_keys=frozenset({"1"}),
                        include_future_libraries=True,
                    )
                ).as_dict(),
            )
        )
        session.commit()
        principal = require_current_grant_in_session(
            session, StoredGrantIdentity(grant_id="grant-run", client_id="test", owner_account_id=42, revision=1)
        )
    service = ChangeService(run_env.sessions, {"run": RunAdapter(run_env)})
    change = service.prepare(principal, "run", {"row_ids": [1], "person_ids": [1], "dry_run": True})
    if approved:
        service.approve(change["change_id"], owner_account_id=42)
    receipt = service.apply(principal, change["change_id"], "run-key")
    return principal, service, receipt


def test_queue_stamps_actor_and_handoff_receipt_is_not_completion(run_env):
    from sqlalchemy import select

    from shortlist.server.db.models import Job, Run

    _principal, service, receipt = _authorized_run(run_env)
    with run_env.sessions() as session:
        run = session.get(Run, receipt["result"]["run_id"])
        actor = run.stats["assistant_actor"]
        assert actor["grant_id"] == "grant-run"
        assert actor["operation_id"] == receipt["operation_id"]
        assert actor["requirements_hash"]
        job = session.scalars(select(Job).where(Job.operation_id == receipt["operation_id"])).one()
        assert job.payload == {"run_id": run.id}
        assert job.max_attempts == 1
        job.status = "done"
        session.commit()
    assert service.get_operation(_principal, receipt["operation_id"])["status"] == "queued"


def test_revocation_rejects_before_context_construction(run_env, monkeypatch):
    from datetime import UTC, datetime

    from shortlist.server.assistant_auth.models import AssistantGrant

    _principal, _service, receipt = _authorized_run(run_env)
    with run_env.sessions() as session:
        session.get(AssistantGrant, "grant-run").revoked_at = datetime.now(UTC)
        session.commit()
    calls = []
    monkeypatch.setattr(run_env.run_service, "build_context", lambda **kwargs: calls.append(kwargs))
    with pytest.raises((ChangeError, PermissionError)):
        run_env.run_service._build_assistant_context(
            receipt["result"]["run_id"], dry_run=True, loop=None, log_sink=None
        )
    assert calls == []


def test_changed_configuration_rejects_before_context_construction(run_env, monkeypatch):
    _principal, _service, receipt = _authorized_run(run_env)
    with run_env.sessions() as session:
        session.get(Collection, 1).size = 99
        session.commit()
    calls = []
    monkeypatch.setattr(run_env.run_service, "build_context", lambda **kwargs: calls.append(kwargs))
    with pytest.raises(ChangeError, match="changed"):
        run_env.run_service._build_assistant_context(
            receipt["result"]["run_id"], dry_run=True, loop=None, log_sink=None
        )
    assert calls == []


def test_interrupted_handoff_is_not_replayed(run_env):
    import asyncio

    from shortlist.server.db.models import Run

    _principal, _service, receipt = _authorized_run(run_env)
    run_id = receipt["result"]["run_id"]
    with run_env.sessions() as session:
        run = session.get(Run, run_id)
        run.stats = {**run.stats, "assistant_handoff_at": "2026-10-05T00:00:00+00:00"}
        session.commit()
    with pytest.raises(ChangeError, match="not replayed"):
        asyncio.run(run_env.run_service.dispatch_queued_assistant_run(run_id))
    assert not run_env.run_service._tasks
    with run_env.sessions() as session:
        assert session.get(Run, run_id).stats["assistant_outcome_unknown"] is True


@pytest.mark.parametrize("reduced", [False, True])
def test_queued_standing_run_rechecks_exact_authority_after_revision_change(run_env, reduced):
    from shortlist.server.assistant.run_adapter import validate_execution_in_session
    from shortlist.server.assistant_auth.models import AssistantGrant
    from shortlist.server.db.models import Run

    _principal, _service, receipt = _authorized_run(run_env)
    with run_env.sessions() as session:
        grant = session.get(AssistantGrant, "grant-run")
        grant.revision += 1
        if reduced:
            grant.capabilities = [cap for cap in grant.capabilities if cap != "history.providers"]
        else:
            grant.constraints = {**grant.constraints, "row_ids": [1, 99]}
        session.commit()
        run = session.get(Run, receipt["result"]["run_id"])
        if reduced:
            with pytest.raises(PermissionError):
                validate_execution_in_session(session, run_env, run)
        else:
            contract, profiles = validate_execution_in_session(session, run_env, run)
            assert contract["intent"]["row_ids"] == [1]
            assert [profile.slug for profile in profiles] == ["alice"]


def test_queued_owner_profile_run_reloads_dynamic_resources_before_execution(run_env):
    from shortlist.server.assistant.run_adapter import validate_execution_in_session
    from shortlist.server.db.models import Run

    principal, _service, receipt = _authorized_run(run_env, owner_managed=True)
    assert principal.constraints.owner_managed
    assert principal.constraints.include_future_rows and principal.constraints.include_future_libraries
    assert principal.constraints.row_ids == frozenset()
    with run_env.sessions() as session:
        run = session.get(Run, receipt["result"]["run_id"])
        contract, profiles = validate_execution_in_session(session, run_env, run)
        assert contract["intent"]["row_ids"] == [1]
        assert [profile.slug for profile in profiles] == ["alice"]


def test_exact_run_approval_cannot_survive_a_later_grant_revision(run_env):
    from shortlist.server.assistant.run_adapter import validate_execution_in_session
    from shortlist.server.assistant_auth.models import AssistantGrant
    from shortlist.server.db.models import Run

    _principal, _service, receipt = _authorized_run(run_env, approved=True)
    assert receipt["authorization_basis"] == "operation_approval"
    with run_env.sessions() as session:
        run = session.get(Run, receipt["result"]["run_id"])
        validate_execution_in_session(session, run_env, run)
        session.get(AssistantGrant, "grant-run").revision += 1
        session.commit()
        with pytest.raises(PermissionError):
            validate_execution_in_session(session, run_env, run)


@pytest.mark.parametrize("stage", ["dispatch", "context"])
def test_disabling_assistant_access_stops_queued_runs_before_execution(run_env, monkeypatch, stage):
    import asyncio

    from shortlist.server.db.models import Run

    _principal, _service, receipt = _authorized_run(run_env)
    run_id = receipt["result"]["run_id"]
    run_env.assistant_auth = None
    calls = []

    async def execution(*args):
        calls.append(args)

    monkeypatch.setattr(run_env.run_service, "_execute", execution)
    monkeypatch.setattr(run_env.run_service, "build_context", lambda **kwargs: calls.append(kwargs))
    with pytest.raises(ChangeError, match="disabled"):
        if stage == "dispatch":
            asyncio.run(run_env.run_service.dispatch_queued_assistant_run(run_id))
        else:
            run_env.run_service._build_assistant_context(run_id, dry_run=True, loop=None, log_sink=None)
    assert calls == []
    with run_env.sessions() as session:
        run = session.get(Run, run_id)
        assert "assistant_handoff_at" not in run.stats
        if stage == "dispatch":
            assert run.status == "aborted"


@pytest.mark.parametrize(("ended", "expected"), [("error", "partially_applied"), ("aborted", "cancelled")])
def test_an_operation_keeps_how_its_run_ended_once_history_is_cleared(run_env, ended, expected):
    from shortlist.server.db.models import Run
    from shortlist.server.services.run_persistence import delete_runs

    principal, service, receipt = _authorized_run(run_env)
    with run_env.sessions() as session:
        session.get(Run, receipt["result"]["run_id"]).status = ended
        session.commit()
        delete_runs(session, None)
        session.commit()

    view = service.get_operation(principal, receipt["operation_id"])

    assert (view["status"], view["run_record"]) == (expected, "removed")
    assert "_run_status" not in view["result"]


@pytest.mark.parametrize(("call_status", "expected"), [(None, "completed"), ("external_started", "outcome_unknown")])
def test_an_operation_whose_run_history_was_removed_is_judged_by_its_ledgers(run_env, call_status, expected):
    from shortlist.server.assistant.operation_models import AssistantRunCall
    from shortlist.server.db.models import Run

    principal, service, receipt = _authorized_run(run_env)
    run_id = receipt["result"]["run_id"]
    with run_env.sessions() as session:
        if call_status:
            session.add(
                AssistantRunCall(
                    run_id=run_id,
                    operation_id=receipt["operation_id"],
                    kind="completion",
                    provider="openai",
                    destination="https://api.openai.com/v1",
                    model="test-model",
                    output_tokens=128,
                    status=call_status,
                )
            )
        session.delete(session.get(Run, run_id))
        session.commit()

    view = service.get_operation(principal, receipt["operation_id"])

    assert (view["status"], view["run_record"]) == (expected, "removed")


@pytest.mark.parametrize(
    ("run_status", "stats", "expected"),
    [
        ("ok", {}, "ok"),
        ("error", {"assistant_stop_reason": "budget_exceeded"}, "partially_applied"),
        ("ok", {"assistant_outcome_unknown": True}, "outcome_unknown"),
    ],
)
def test_a_run_outcome_says_when_external_work_was_cut_short(run_status, stats, expected):
    from shortlist.server.assistant.run_spend import run_outcome_status
    from shortlist.server.db.models import Run

    usage = {"outcome_unknown": False, "stopped": False}

    assert run_outcome_status(Run(status=run_status, stats=stats), usage) == expected


def _cancel_through_the_tool(run_env, monkeypatch, *, lost_capability):
    """Apply a run, narrow the connection, then call the cancel tool as that connection."""
    import asyncio

    from mcp.server.mcpserver import MCPServer

    from shortlist.server.assistant import tools
    from shortlist.server.assistant_auth import StoredGrantIdentity
    from shortlist.server.assistant_auth.models import AssistantGrant

    _principal, service, receipt = _authorized_run(run_env)
    with run_env.sessions() as session:
        grant = session.get(AssistantGrant, "grant-run")
        grant.capabilities = [name for name in grant.capabilities if name != lost_capability]
        grant.revision += 1
        session.commit()
    narrowed = StoredGrantIdentity(grant_id="grant-run", client_id="test", owner_account_id=42, revision=2)
    monkeypatch.setattr(tools, "resolve_mcp_principal", lambda _repository: narrowed)
    run_env.assistant_changes = service
    run_env.assistant_auth = MagicMock()
    server = MCPServer("test")
    tools.register_tools(server, run_env)
    operation = {"request": {"operation_id": receipt["operation_id"]}}
    return receipt, asyncio.run(server.call_tool("shortlist_cancel_operation", operation))


def test_a_run_is_cancelled_though_its_receipt_details_are_withheld(run_env, monkeypatch):
    from shortlist.server.db.models import Run

    receipt, _result = _cancel_through_the_tool(run_env, monkeypatch, lost_capability="history.use")

    with run_env.sessions() as session:
        assert session.get(Run, receipt["result"]["run_id"]).status == "aborted"


def test_cancelling_without_the_permission_says_so(run_env, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError

    with pytest.raises(ToolError, match="missing_permission"):
        _cancel_through_the_tool(run_env, monkeypatch, lost_capability="jobs.cancel")


def test_the_dispatch_job_says_what_it_did(run_env, monkeypatch):
    """The Jobs page prints `detail`; without it the job's history shows a dash."""
    import asyncio

    from shortlist.server.db.models import Run

    async def engine(*_args):
        return None

    monkeypatch.setattr(run_env.run_service, "_execute", engine)
    _principal, _service, receipt = _authorized_run(run_env)
    run_id = receipt["result"]["run_id"]

    async def dispatch_twice():
        first = await run_env.run_service.dispatch_queued_assistant_run(run_id)
        with run_env.sessions() as session:
            session.get(Run, run_id).status = "ok"
            session.commit()
        return first, await run_env.run_service.dispatch_queued_assistant_run(run_id)

    started, finished = asyncio.run(dispatch_twice())

    assert started["detail"] == f"Started run {run_id}"
    assert finished["detail"] == f"Run {run_id} has already finished"
