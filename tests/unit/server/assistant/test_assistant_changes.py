"""Assistant changes commit configuration, audit and owed jobs as one durable operation."""

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import sessionmaker

from shortlist.server.assistant import changes as changes_module
from shortlist.server.assistant.changes import (
    AccessRequirements,
    ChangeError,
    ChangeService,
    DomainPlan,
    DomainResult,
    EffectIntent,
    fingerprint,
)
from shortlist.server.assistant.runtime import build_change_service
from shortlist.server.db.assistant_models import AssistantChange, AssistantOperation
from shortlist.server.db.models import Event, Job, Run, Setting
from tests.db_helpers import create_schema, disposing_engine

NOW = datetime(2026, 10, 5, tzinfo=UTC)


class Policy:
    def current_grant(self, session, principal, now):
        if session.get(Setting, "test.revoked"):
            raise ChangeError("missing_permission", "Connection revoked")
        revision = session.get(Setting, "test.revision")
        access = session.get(Setting, "test.access_role")
        return SimpleNamespace(
            grant_id=principal.grant_id,
            owner_account_id=principal.owner_account_id,
            client_id=principal.client_id,
            revision=revision.value["v"] if revision else 1,
            access_role=access.value["role"] if access else "manage",
        )

    def authorize(self, grant, requirements):
        if "rows.delete" in requirements.capabilities:
            raise ChangeError("missing_permission", "Needs owner approval")


class SettingAdapter:
    kind = "test.setting"
    fail_after_write = False
    require_approval = False

    def prepare(self, session, intent):
        row = session.get(Setting, "test.value")
        return DomainPlan(
            normalized_intent={"value": int(intent["value"])},
            dependencies={"setting:test.value": fingerprint(row.value if row else None)},
            requirements=AccessRequirements(capabilities=("rows.delete" if self.require_approval else "config.write",)),
            effects=(EffectIntent("privacy.sync", {"reason": "test"}, "privacy"),),
            summary={"value": int(intent["value"])},
        )

    def apply(self, session, intent):
        row = session.get(Setting, "test.value")
        if row is None:
            session.add(Setting(key="test.value", value={"v": intent["value"]}))
        else:
            row.value = {"v": intent["value"]}
        if self.fail_after_write:
            raise RuntimeError("injected failure")
        return DomainResult(result={"saved": True}, audit_diff={"value": intent["value"]})


@pytest.fixture
def env(tmp_path):
    with disposing_engine(
        create_engine(f"sqlite:///{tmp_path / 'changes.db'}", connect_args={"timeout": 10})
    ) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        adapter = SettingAdapter()
        principal = SimpleNamespace(grant_id="grant-a", client_id="client-a", owner_account_id=42)
        service = ChangeService(sessions, {adapter.kind: adapter}, Policy(), clock=lambda: NOW)
        yield SimpleNamespace(sessions=sessions, adapter=adapter, principal=principal, service=service)


def test_apply_commits_config_audit_and_one_job(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    receipt = env.service.apply(env.principal, change["change_id"], "request-a")
    with env.sessions() as session:
        assert session.get(Setting, "test.value").value == {"v": 9}
        job = session.scalars(select(Job)).one()
        assert (job.operation_id, job.effect_key) == (receipt["operation_id"], "privacy")
        assert job.payload == {"reason": "test"}
        assert session.scalars(select(Event).where(Event.scope == "assistant.applied")).one()
        assert receipt["status"] == "delivery_pending"


def test_failure_rolls_back_config_receipt_consumption_and_jobs(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    env.adapter.fail_after_write = True
    with pytest.raises(RuntimeError, match="injected"):
        env.service.apply(env.principal, change["change_id"], "request-a")
    with env.sessions() as session:
        assert session.get(Setting, "test.value") is None
        assert session.scalars(select(AssistantOperation)).all() == []
        assert session.scalars(select(Job)).all() == []
        assert session.get(AssistantChange, change["change_id"]).operation_id is None
    env.adapter.fail_after_write = False
    assert env.service.apply(env.principal, change["change_id"], "request-a")["operation_id"]


def test_replay_same_plan_with_new_key_returns_original_operation(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    first = env.service.apply(env.principal, change["change_id"], "request-a")
    assert env.service.apply(env.principal, change["change_id"], "request-b") == first
    with env.sessions() as session:
        assert len(session.scalars(select(Job)).all()) == 1


def test_idempotency_key_cannot_be_reused_for_another_plan(env):
    first = env.service.prepare(env.principal, "test.setting", {"value": 9})
    env.service.apply(env.principal, first["change_id"], "request-a")
    second = env.service.prepare(env.principal, "test.setting", {"value": 10})
    with pytest.raises(ChangeError) as error:
        env.service.apply(env.principal, second["change_id"], "request-a")
    assert error.value.code == "operation_conflict"


def test_a_retry_alias_key_is_bound_to_its_original_change(env):
    first = env.service.prepare(env.principal, "test.setting", {"value": 9})
    env.service.apply(env.principal, first["change_id"], "request-a")
    env.service.apply(env.principal, first["change_id"], "request-b")
    second = env.service.prepare(env.principal, "test.setting", {"value": 10})
    with pytest.raises(ChangeError) as error:
        env.service.apply(env.principal, second["change_id"], "request-b")
    assert error.value.code == "operation_conflict"


def test_adapter_cannot_commit_configuration_outside_operation_boundary(env):
    original = env.adapter.apply

    def committing_adapter(session, intent):
        result = original(session, intent)
        session.commit()
        return result

    env.adapter.apply = committing_adapter
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    with pytest.raises(ChangeError, match="commit"):
        env.service.apply(env.principal, change["change_id"], "request-a")
    with env.sessions() as session:
        assert session.get(Setting, "test.value") is None


def test_planner_cannot_flush_a_mutation(env):
    original = env.adapter.prepare

    def writing_planner(session, intent):
        plan = original(session, intent)
        session.add(Setting(key="test.value", value={"v": 9}))
        session.flush()
        return plan

    env.adapter.prepare = writing_planner
    with pytest.raises(ChangeError, match="write"):
        env.service.prepare(env.principal, "test.setting", {"value": 9})
    with env.sessions() as session:
        assert session.get(Setting, "test.value") is None


def test_concurrent_applies_consume_a_plan_once(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    with ThreadPoolExecutor(max_workers=2) as workers:
        receipts = list(workers.map(lambda key: env.service.apply(env.principal, change["change_id"], key), ["a", "b"]))
    assert receipts[0] == receipts[1]
    with env.sessions() as session:
        assert len(session.scalars(select(Job)).all()) == 1


@pytest.mark.parametrize("mutation", ["dependency", "revision", "revoked", "hash"])
def test_stale_or_unauthorized_plan_cannot_write(env, mutation):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    with env.sessions() as session:
        if mutation == "hash":
            stored = session.get(AssistantChange, change["change_id"])
            stored.intent = {"value": 100}
        else:
            key = {"dependency": "test.value", "revision": "test.revision", "revoked": "test.revoked"}[mutation]
            session.add(Setting(key=key, value={"v": 7}))
        session.commit()
    with pytest.raises(ChangeError):
        env.service.apply(env.principal, change["change_id"], "request-a")
    with env.sessions() as session:
        assert session.scalars(select(Job)).all() == []


def test_expired_plan_cannot_write(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    env.service.clock = lambda: NOW + timedelta(hours=1)
    with pytest.raises(ChangeError) as error:
        env.service.apply(env.principal, change["change_id"], "request-a")
    assert error.value.code == "stale_plan"


def test_an_approved_plan_cannot_be_applied_once_what_it_was_based_on_has_changed(env):
    env.adapter.require_approval = True
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    env.service.approve(change["change_id"], owner_account_id=42)
    with env.sessions() as session:
        session.add(Setting(key="test.value", value={"v": 7}))
        session.commit()
    with pytest.raises(ChangeError) as error:
        env.service.apply(env.principal, change["change_id"], "request-a")
    assert error.value.code == "stale_plan"
    with env.sessions() as session:
        assert session.get(Setting, "test.value").value == {"v": 7}


def test_exact_owner_approval_allows_only_the_prepared_plan(env):
    env.adapter.require_approval = True
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    assert change["authorization"]["can_apply"] is False
    with pytest.raises(ChangeError):
        env.service.apply(env.principal, change["change_id"], "request-a")
    env.service.approve(change["change_id"], owner_account_id=42)
    receipt = env.service.apply(env.principal, change["change_id"], "request-a")
    assert receipt["authorization_basis"] == "operation_approval"


def test_view_role_blocks_an_already_approved_change_before_any_write(env):
    env.adapter.require_approval = True
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    env.service.approve(change["change_id"], owner_account_id=42)
    with env.sessions() as session:
        session.add(Setting(key="test.access_role", value={"role": "view"}))
        session.commit()

    assert env.service.get_change(env.principal, change["change_id"])["authorization"]["can_apply"] is False
    with pytest.raises(ChangeError, match="Manage Shortlist"):
        env.service.apply(env.principal, change["change_id"], "approved-before-downgrade")
    with env.sessions() as session:
        assert session.get(Setting, "test.value") is None
        assert session.scalars(select(AssistantOperation)).all() == []


def test_a_run_planned_by_an_earlier_version_stays_readable_but_cannot_be_applied(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    with env.sessions() as session:
        stored = session.get(AssistantChange, change["change_id"])
        stored.kind = "run"
        stored.requirements = {**stored.requirements, "batch_size": 2, "work_units": 4, "provider_calls": 3}
        stored.content_hash = fingerprint(
            {
                "schema_version": 1,
                "kind": "run",
                "intent": stored.intent,
                "dependencies": stored.dependencies,
                "requirements": stored.requirements,
                "effects": stored.effects,
                "summary": stored.summary,
            }
        )
        session.add(Setting(key="test.access_role", value={"role": "manage"}))
        session.commit()

    response = env.service.get_change(env.principal, change["change_id"])
    assert response["authorization"]["can_apply"] is False
    with pytest.raises(ChangeError, match=r"planned by an earlier version of Shortlist\. Plan a new run\."):
        env.service.apply(env.principal, change["change_id"], "retired-plan")
    with env.sessions() as session:
        assert session.get(Setting, "test.value") is None


def test_an_applied_run_from_an_earlier_version_can_still_be_read(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    receipt = env.service.apply(env.principal, change["change_id"], "request-a")
    with env.sessions() as session:
        stored = session.get(AssistantChange, change["change_id"])
        stored.kind = "run"
        stored.requirements = {**stored.requirements, "batch_size": 2, "work_units": 4, "provider_calls": 3}
        stored.content_hash = fingerprint(
            {
                "schema_version": 1,
                "kind": "run",
                "intent": stored.intent,
                "dependencies": stored.dependencies,
                "requirements": stored.requirements,
                "effects": stored.effects,
                "summary": stored.summary,
            }
        )
        session.add(Setting(key="test.revision", value={"v": 2}))
        session.commit()

    view = env.service.get_change(env.principal, change["change_id"])
    assert view["operation_id"] == receipt["operation_id"]
    assert view["authorization"]["can_apply"] is False
    assert env.service.get_operation(env.principal, receipt["operation_id"])["change_id"] == change["change_id"]


def test_foreign_owner_cannot_approve_or_read_a_plan(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    with pytest.raises(ChangeError):
        env.service.approve(change["change_id"], owner_account_id=7)
    stranger = SimpleNamespace(grant_id="grant-b", client_id="client-b", owner_account_id=42)
    with pytest.raises(ChangeError):
        env.service.get_change(stranger, change["change_id"])


def test_new_resource_references_resolve_only_within_prepared_effects(env):
    original_prepare = env.adapter.prepare
    env.adapter.prepare = lambda session, intent: replace(
        original_prepare(session, intent),
        effects=(EffectIntent("privacy.sync", {"target": {"$ref": "row"}}, "privacy"),),
    )
    env.adapter.apply = lambda session, intent: DomainResult({}, {}, references={"row": 123})
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    env.service.apply(env.principal, change["change_id"], "request-a")
    with env.sessions() as session:
        assert session.scalars(select(Job)).one().payload == {"target": 123}


def test_unknown_reference_rolls_back_everything(env):
    original_prepare = env.adapter.prepare
    env.adapter.prepare = lambda session, intent: replace(
        original_prepare(session, intent),
        effects=(EffectIntent("privacy.sync", {"target": {"$ref": "missing"}}, "privacy"),),
    )
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    with pytest.raises(ChangeError):
        env.service.apply(env.principal, change["change_id"], "request-a")
    with env.sessions() as session:
        assert session.get(Setting, "test.value") is None
        assert session.scalars(select(Job)).all() == []


def test_progress_survives_revision_change_and_rechecks_detailed_receipt(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    receipt = env.service.apply(env.principal, change["change_id"], "first")
    with env.sessions() as session:
        session.add(Setting(key="test.revision", value={"v": 2}))
        session.commit()
    assert env.service.get_operation(env.principal, receipt["operation_id"])["result"]["saved"] is True
    assert env.service.apply(env.principal, change["change_id"], "retry-after-expansion") == receipt


def test_scope_reduction_preserves_only_progress_on_status_and_replay(env, monkeypatch):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    receipt = env.service.apply(env.principal, change["change_id"], "first")
    with env.sessions() as session:
        session.add(Setting(key="test.revision", value={"v": 2}))
        session.commit()

    def deny_details(grant, requirements):
        raise ChangeError("missing_permission", "Scope reduced")

    monkeypatch.setattr(env.service.policy, "authorize", deny_details)
    progress = env.service.get_operation(env.principal, receipt["operation_id"])
    assert progress["operation_id"] == receipt["operation_id"]
    assert progress["status"] == "delivery_pending"
    assert progress["details_available"] is False
    assert set(progress) == {"operation_id", "change_id", "status", "committed_at", "finished_at", "details_available"}
    replay = env.service.apply(env.principal, change["change_id"], "retry-after-reduction")
    assert replay == progress
    with env.sessions() as session:
        assert len(session.scalars(select(Job)).all()) == 1


def test_exact_approval_does_not_carry_detailed_disclosure_across_scope_revision(env):
    env.adapter.require_approval = True
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    env.service.approve(change["change_id"], owner_account_id=42)
    receipt = env.service.apply(env.principal, change["change_id"], "first")
    assert env.service.get_operation(env.principal, receipt["operation_id"])["result"]["saved"] is True
    with env.sessions() as session:
        session.add(Setting(key="test.revision", value={"v": 2}))
        session.commit()
    assert env.service.get_operation(env.principal, receipt["operation_id"])["details_available"] is False


@pytest.mark.parametrize(
    ("failure", "error", "refusal"),
    [("raise", RuntimeError, "injected reservation failure"), ("commit", ChangeError, "attempted to commit")],
)
def test_operation_reservation_failure_rolls_back_configuration_receipt_and_outbox(env, failure, error, refusal):
    def reserve(session, operation, intent):
        assert operation.id and session.get(AssistantOperation, operation.id) is operation
        session.add(Setting(key="test.reservation", value={"operation_id": operation.id}))
        session.flush()
        if failure == "commit":
            session.commit()
        raise RuntimeError("injected reservation failure")

    env.adapter.stage_operation = reserve
    plan = env.service.prepare(env.principal, "test.setting", {"value": 9})
    with pytest.raises(error, match=refusal):
        env.service.apply(env.principal, plan["change_id"], "reservation-failure")
    with env.sessions() as session:
        assert session.get(Setting, "test.value") is None
        assert session.get(Setting, "test.reservation") is None
        assert list(session.scalars(select(AssistantOperation))) == []
        assert list(session.scalars(select(Job))) == []
        assert session.get(AssistantChange, plan["change_id"]).operation_id is None


def test_every_registered_change_kind_has_a_review_preview_category():
    registered = build_change_service(SimpleNamespace(sessions=None, secrets=None)).adapters

    # "run" has no adapter any more, but a plan an earlier version stored still needs its review preview.
    assert set(registered) | {"run"} == set(changes_module._REVIEW_CATEGORIES)
    assert set(registered) | {"run"} == set(changes_module._REVIEW_ACTIONS)


def test_every_job_an_adapter_can_queue_has_a_review_effect_category():
    package = Path(changes_module.__file__).parent
    queued = {
        kind
        for source in package.rglob("*.py")
        for kind in re.findall(r'EffectIntent\(\s*"([^"]+)"', source.read_text())
    }

    assert queued == set(changes_module._REVIEW_EFFECT_CATEGORIES)


@pytest.mark.parametrize("later", ["expired", "permissions_changed"])
def test_an_applied_change_can_still_be_read(env, later):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    receipt = env.service.apply(env.principal, change["change_id"], "request-a")
    if later == "expired":
        env.service.clock = lambda: NOW + timedelta(hours=1)
    else:
        with env.sessions() as session:
            session.add(Setting(key="test.revision", value={"v": 2}))
            session.commit()

    view = env.service.get_change(env.principal, change["change_id"])

    assert view["operation_id"] == receipt["operation_id"]
    assert view["authorization"]["can_apply"] is False


def test_an_expired_change_that_was_never_applied_is_refused(env):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    env.service.clock = lambda: NOW + timedelta(hours=1)

    with pytest.raises(ChangeError, match="expired"):
        env.service.get_change(env.principal, change["change_id"])


def test_an_adapter_cannot_claim_an_existing_run_as_one_it_created(env):
    with env.sessions() as session:
        session.add(Run(id=5, trigger="assistant"))
        session.commit()
    apply = env.adapter.apply
    env.adapter.apply = lambda session, intent: replace(apply(session, intent), created_run_ids=(5,))
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})

    with pytest.raises(ChangeError, match="claim an existing run"):
        env.service.apply(env.principal, change["change_id"], "claim-run")

    with env.sessions() as session:
        assert session.get(Setting, "test.value") is None


def test_a_planner_cannot_run_a_write_statement(env):
    original = env.adapter.prepare

    def writing_planner(session, intent):
        session.execute(update(Setting).values(value={"v": 0}))
        return original(session, intent)

    env.adapter.prepare = writing_planner

    with pytest.raises(ChangeError, match="typed reads"):
        env.service.prepare(env.principal, "test.setting", {"value": 9})


def _nested(depth: int) -> object:
    return [_nested(depth - 1)] if depth else 0


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"effects": tuple(EffectIntent("privacy.sync", {}, f"e{n}") for n in range(65))}, "too many"),
        ({"dependencies": {f"d{n}": "x" for n in range(1025)}}, "too many"),
        ({"effects": (EffectIntent("privacy.sync", {}, "a"), EffectIntent("privacy.sync", {}, "a"))}, "unique"),
        ({"effects": (EffectIntent("privacy.sync", {}, "a", max_attempts=21),)}, "retry limits"),
        ({"requirements": AccessRequirements(capabilities=("made.up",))}, "unrecognized capability"),
        ({"summary": {"text": "x" * 262_144}}, "too large"),
        ({"summary": {"nested": _nested(20)}}, "nested too deeply"),
        ({"summary": {1: "x"}}, "string keys"),
        ({"summary": {"when": NOW}}, "not JSON data"),
        ({"summary": {"ratio": float("nan")}}, "not valid JSON"),
    ],
)
def test_a_plan_outside_its_bounds_is_refused(env, overrides, message):
    original = env.adapter.prepare
    env.adapter.prepare = lambda session, intent: replace(original(session, intent), **overrides)

    with pytest.raises(ChangeError, match=message):
        env.service.prepare(env.principal, "test.setting", {"value": 9})


@pytest.mark.parametrize(
    ("job_status", "expected"), [("failed", "partially_applied"), (None, "outcome_unknown"), ("done", "completed")]
)
def test_an_operation_reports_how_its_follow_up_job_ended(env, job_status, expected):
    change = env.service.prepare(env.principal, "test.setting", {"value": 9})
    receipt = env.service.apply(env.principal, change["change_id"], "request-a")
    with env.sessions() as session:
        job = session.scalars(select(Job)).one()
        if job_status is None:
            session.delete(job)
        else:
            job.status = job_status
        session.commit()

    assert env.service.get_operation(env.principal, receipt["operation_id"])["status"] == expected
