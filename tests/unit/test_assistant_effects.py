"""The assistant's declared effects, provider budgets, generation dispatch and runtime configuration."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from shortlist.server.assistant import run_effects
from shortlist.server.assistant.budgets import AssistantBudget, reserve_provider_calls
from shortlist.server.assistant.generation import dispatch_generation
from shortlist.server.assistant.operation_models import AssistantChange, AssistantOperation
from shortlist.server.assistant.policy import ChangeError
from shortlist.server.assistant.row_effects import (
    convergence_effect,
    nickname_rename_step,
    poster_reset_step,
    privacy_sync_step,
    queue_convergence_in_session,
    row_rename_step,
    validate_convergence_steps,
    visibility_step,
)
from shortlist.server.assistant.run_effects import paid_effect_contract
from shortlist.server.assistant.runtime import settings_from_environment
from shortlist.server.assistant_auth.destinations import provider_destination
from shortlist.server.db.models import Collection, Job
from shortlist.server.services import collection_reconcile, jobs, user_sync
from tests.db_helpers import create_schema, disposing_engine


def _contract(settings: dict, *, max_provider_calls: int = 5):
    row = SimpleNamespace(candidate_sources=["llm_web"], seasons=False, theme=None)
    config = SimpleNamespace(
        rows=[row], should_build=lambda _row: True, candidate_sources=["llm_web"], dry_run=True, requests=None
    )
    store = SimpleNamespace(get=settings.get)
    intent = SimpleNamespace(max_provider_calls=max_provider_calls)
    return paid_effect_contract(config, store, intent, config_hash=lambda _cfg: "hash")


_OPENAI = {"curator.provider": "openai", "curator.api_key": "ciphertext", "curator.model": "gpt-test"}


class TestKeenableEffects:
    def test_a_keyless_keenable_run_declares_the_search_host_and_the_model_call(self):
        out = _contract({**_OPENAI, "llm_web.search_provider": "keenable"})

        search, completion = out["providers"]
        assert (search["kind"], search["provider"], search["destination"]) == (
            "external_search",
            "keenable",
            "https://api.keenable.ai",
        )
        assert completion["kind"] == "completion"  # Keenable returns snippets; the curator reads them
        assert out["provider_managed_search"] is False

    def test_a_saved_key_changes_nothing_about_the_declared_effect(self):
        keyless = _contract({**_OPENAI, "llm_web.search_provider": "keenable"})
        keyed = _contract({**_OPENAI, "llm_web.search_provider": "keenable", "keenable.apikey": "secret"})
        assert keyed == keyless
        assert "secret" not in repr(keyed)

    def test_keenable_without_a_model_is_refused_like_searxng(self):
        with pytest.raises(ChangeError, match="Keenable recommendations also require a configured model"):
            _contract({"llm_web.search_provider": "keenable"})

    def test_a_run_needs_an_explicit_provider_call_budget(self):
        with pytest.raises(ChangeError):
            _contract({**_OPENAI, "llm_web.search_provider": "keenable"}, max_provider_calls=0)


def test_a_search_backend_the_preview_does_not_know_is_refused_not_called_searxng():
    with (
        pytest.raises(ChangeError, match="cannot be previewed for the newthing search"),
        pytest.MonkeyPatch.context() as m,
    ):
        m.setattr(run_effects, "EXTERNAL_SEARCH_MODES", (*run_effects.EXTERNAL_SEARCH_MODES, "newthing"))
        _contract({**_OPENAI, "llm_web.search_provider": "newthing"})


def test_convergence_steps_are_a_closed_discriminated_union():
    with pytest.raises(ValidationError):
        validate_convergence_steps([{"kind": "arbitrary.callable", "payload": {}}])
    with pytest.raises(ValidationError):
        validate_convergence_steps([{"kind": "privacy.sync", "payload": {"reason": "x", "extra": True}}])


def test_effect_and_queue_use_one_normalized_convergence_payload(app_sessions):
    step = privacy_sync_step("the row audience changed")
    effect = convergence_effect([step], domain="rows", effect_key="row-12")
    assert effect.kind == "assistant.converge"
    assert effect.payload == {"domain": "rows", "steps": [step]}

    with app_sessions() as session:
        job = queue_convergence_in_session(session, [step], domain="rows", operation_id="op_test", effect_key="row-12")
        assert job.kind == "assistant.converge"
        assert job.payload == effect.payload
        assert session.get(Job, job.id) is job
        session.rollback()


def test_retry_skips_checkpointed_steps(monkeypatch, app_sessions):
    state = SimpleNamespace(sessions=app_sessions)
    ran: list[str] = []

    monkeypatch.setitem(jobs._HANDLERS, "privacy.sync", lambda state, payload: ran.append("privacy") or {"ok": 1})

    def fail_once(state, payload):
        ran.append("cleanup")
        raise RuntimeError("Plex is down")

    monkeypatch.setitem(jobs._HANDLERS, "user.cleanup", fail_once)
    payload = {
        "domain": "people",
        "steps": [privacy_sync_step("audience changed"), {"kind": "user.cleanup", "payload": {"slug": "sarah"}}],
    }
    with app_sessions() as session:
        job = Job(kind="assistant.converge", payload=payload, status="running")
        session.add(job)
        session.commit()
        job_id = job.id

    with pytest.raises(RuntimeError, match="Plex is down"):
        asyncio.run(jobs._HANDLERS["assistant.converge"](state, payload, job_id=job_id))
    with app_sessions() as session:
        saved = session.get(Job, job_id).payload
        assert saved["completed_steps"] == [0]

    monkeypatch.setitem(jobs._HANDLERS, "privacy.sync", lambda state, payload: pytest.fail("checkpoint replayed"))
    monkeypatch.setitem(jobs._HANDLERS, "user.cleanup", lambda state, payload: ran.append("cleanup retry") or {"ok": 2})
    result = asyncio.run(jobs._HANDLERS["assistant.converge"](state, saved, job_id=job_id))
    assert result["completed_steps"] == 2
    assert ran == ["privacy", "cleanup", "cleanup retry"]


def test_local_provider_destination_is_explicit_and_credential_free():
    store = SimpleNamespace(
        get=lambda key: {
            "curator.provider": "openai_compatible",
            "curator.openai_base_url": "http://localhost:1234/v1",
        }.get(key)
    )
    assert provider_destination(store) == "http://localhost:1234/v1"
    bad = SimpleNamespace(
        get=lambda key: {
            "curator.provider": "openai_compatible",
            "curator.openai_base_url": "https://user:secret@example.com/v1",
        }.get(key)
    )
    with pytest.raises(ValueError):
        provider_destination(bad)


@pytest.mark.parametrize(
    ("prior_stage", "expected_status"),
    [(None, "cancelled"), ("external_started", "outcome_unknown"), ("provider_returned", "outcome_unknown")],
)
def test_historical_queued_generation_never_replays_or_forgets_dispatch_evidence(
    tmp_path, monkeypatch, prior_stage, expected_status
):

    # A saved operation may have crossed the paid-call checkpoint before an upgrade.
    # The retired worker must preserve that uncertainty and the historical reservation.
    with disposing_engine(create_engine(f"sqlite:///{tmp_path / 'retired-generation.db'}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        state = SimpleNamespace(sessions=sessions)
        now = datetime.now(UTC)
        with sessions() as session:
            session.add(
                AssistantChange(
                    id="change",
                    grant_id="grant",
                    owner_account_id=1,
                    client_id="client",
                    grant_revision=1,
                    kind="generation",
                    intent={},
                    dependencies={},
                    requirements={},
                    effects=[],
                    summary={},
                    content_hash="hash",
                    expires_at=now + timedelta(days=1),
                )
            )
            session.add(
                AssistantOperation(
                    id="operation",
                    grant_id="grant",
                    owner_account_id=1,
                    client_id="client",
                    change_id="change",
                    idempotency_key="key",
                    request_hash="hash",
                    status="queued",
                    authorization_basis="standing",
                    result={"generation_stage": prior_stage} if prior_stage else {},
                )
            )
            session.add(AssistantBudget(grant_id="grant", provider_calls_reserved=1))
            job = Job(kind="assistant.generate_theme", operation_id="operation", payload={}, status="queued")
            session.add(job)
            session.commit()
            job_id = job.id

        first = dispatch_generation(state, {}, job_id=job_id)
        second = dispatch_generation(state, {}, job_id=job_id)
        assert first["status"] == second["status"] == expected_status
        with sessions() as session:
            operation = session.get(AssistantOperation, "operation")
            assert operation.status == expected_status
            assert operation.finished_at is not None
            assert session.get(AssistantBudget, "grant").provider_calls_reserved == 1
            if prior_stage:
                assert operation.result["generation_stage"] == prior_stage
                assert operation.result["generation_retired"] is True
            else:
                assert operation.result["generation_stage"] == "cancelled_before_dispatch"


def test_retired_dispatch_rejects_an_uncorrelated_job(tmp_path):
    with disposing_engine(create_engine(f"sqlite:///{tmp_path / 'no-operation.db'}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine)
        with sessions() as session:
            job = Job(kind="assistant.generate_theme", payload={})
            session.add(job)
            session.commit()
            job_id = job.id
        with pytest.raises(RuntimeError, match="correlated approved operation"):
            dispatch_generation(SimpleNamespace(sessions=sessions), {}, job_id=job_id)


def test_lifetime_quota_is_reserved_and_rollback_is_atomic(app_sessions):
    with app_sessions() as session:
        reserve_provider_calls(session, "grant", requested=1, limit=2)
        session.commit()
        reserve_provider_calls(session, "grant", requested=1, limit=2)
        session.rollback()
        assert session.get(AssistantBudget, "grant").provider_calls_reserved == 1
        reserve_provider_calls(session, "grant", requested=1, limit=2)
        session.commit()
        with pytest.raises(ChangeError, match="quota"):
            reserve_provider_calls(session, "grant", requested=1, limit=2)
        assert session.get(AssistantBudget, "grant").provider_calls_reserved == 2


def test_zero_budget_denies_paid_dispatch(app_sessions):
    with app_sessions() as session, pytest.raises(ChangeError):
        reserve_provider_calls(session, "grant", requested=1, limit=0)


def test_disabled_by_default():
    assert settings_from_environment({}, base_path="").enabled is False


@pytest.mark.parametrize(
    "base,url", [("", "http://127.0.0.1:5959/mcp"), ("/shortlist", "https://media.example/shortlist/mcp")]
)
def test_exact_canonical_path(base, url):
    settings = settings_from_environment({"SHORTLIST_MCP_URL": url}, base_path=base)
    settings.validate()
    assert settings.resource == url
    assert settings.issuer == url.removesuffix("/mcp") + "/assistant/oauth"


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/wrong",
        "https://user:secret@example.com/mcp",
        "https://example.com/mcp?token=bad",
        "http://192.0.2.1/mcp",
    ],
)
def test_ambiguous_or_insecure_canonical_urls_are_rejected(url):
    with pytest.raises(ValueError):
        settings_from_environment({"SHORTLIST_MCP_URL": url}, base_path="")


def _queued_convergence(app_sessions, steps):
    payload = {"domain": "rows", "steps": steps}
    with app_sessions() as session:
        job = Job(kind="assistant.converge", payload=payload, status="running")
        session.add(job)
        session.commit()
        return job.id, payload


def test_a_failed_poster_reset_runs_the_later_steps_and_is_the_only_step_retried(monkeypatch, app_sessions):
    """No later run puts Plex's own artwork back, so a swallowed failure would keep the old poster for good."""
    state = SimpleNamespace(sessions=app_sessions)
    with app_sessions() as session:
        session.add(Collection(slug="quiet", name="Quiet", poster={}))
        session.commit()
    ran: list[str] = []
    errors = ["ConnectionError: Plex is unreachable", None]

    async def reset(state, **payload):
        ran.append("poster")
        return [], errors.pop(0)

    monkeypatch.setattr(collection_reconcile, "run_poster_reset", reset)
    monkeypatch.setitem(jobs._HANDLERS, "rows.visibility", lambda state, payload: ran.append("visibility") or {})
    job_id, payload = _queued_convergence(
        app_sessions,
        [poster_reset_step("quiet", build="shared", scope="collection.poster"), visibility_step("quiet")],
    )

    with pytest.raises(RuntimeError, match="Plex is unreachable"):
        asyncio.run(jobs._HANDLERS["assistant.converge"](state, payload, job_id=job_id))
    with app_sessions() as session:
        saved = session.get(Job, job_id).payload
    assert saved["completed_steps"] == [1]

    asyncio.run(jobs._HANDLERS["assistant.converge"](state, saved, job_id=job_id))
    assert ran == ["poster", "visibility", "poster"]


@pytest.mark.parametrize("row", [{"poster": {"mode": "text"}}, None], ids=["new poster", "row deleted"])
def test_a_poster_reset_that_has_been_overtaken_leaves_plex_alone(monkeypatch, app_sessions, row):
    """A retry can run after the owner gave the row a new poster."""
    if row is not None:
        with app_sessions() as session:
            session.add(Collection(slug="quiet", name="Quiet", **row))
            session.commit()

    async def reset(state, **payload):
        pytest.fail("the artwork was reset")

    monkeypatch.setattr(collection_reconcile, "run_poster_reset", reset)
    job_id, payload = _queued_convergence(
        app_sessions, [poster_reset_step("quiet", build="shared", scope="collection.poster")]
    )

    result = asyncio.run(
        jobs._HANDLERS["assistant.converge"](SimpleNamespace(sessions=app_sessions), payload, job_id=job_id)
    )

    assert result["completed_steps"] == 1


def _converge(app_sessions, job_id, payload):
    state = SimpleNamespace(sessions=app_sessions, secrets=None)
    return asyncio.run(jobs._HANDLERS["assistant.converge"](state, payload, job_id=job_id))


def _rename_job(monkeypatch, app_sessions, outcomes: list, *, name: str = "Jewels"):
    """A queued rename of the row "quiet" followed by a visibility step; each rename answers the next outcome."""
    with app_sessions() as session:
        session.add(Collection(slug="quiet", name=name, name_template=name))
        session.commit()
    ran: list[str] = []

    async def rename(state, **payload):
        ran.append("rename")
        return outcomes.pop(0)

    monkeypatch.setattr(collection_reconcile, "run_row_rename_from_plex", rename)
    monkeypatch.setitem(jobs._HANDLERS, "rows.visibility", lambda state, payload: ran.append("visibility") or {})
    step = row_rename_step(
        "quiet", build="per_person", new_template="Jewels", old_template="Gems", scope="collection.rename"
    )
    job_id, payload = _queued_convergence(app_sessions, [step, visibility_step("quiet")])
    return ran, job_id, payload


def test_a_row_rename_plex_failed_on_runs_the_later_steps_and_is_the_only_step_retried(monkeypatch, app_sessions):
    failed = collection_reconcile.RenameResult([], "sarah: ConnectionError", "sarah: ConnectionError")
    ran, job_id, payload = _rename_job(monkeypatch, app_sessions, [failed, collection_reconcile.RenameResult([])])

    with pytest.raises(RuntimeError, match="ConnectionError"):
        _converge(app_sessions, job_id, payload)
    with app_sessions() as session:
        saved = session.get(Job, job_id).payload
    assert saved["completed_steps"] == [1]

    _converge(app_sessions, job_id, saved)
    assert ran == ["rename", "visibility", "rename"]


def test_a_refused_name_is_reported_and_not_retried(monkeypatch, app_sessions):
    refused = collection_reconcile.RenameResult([], error="sarah: Plex refused 'Jewels' in Movies")
    ran, job_id, payload = _rename_job(monkeypatch, app_sessions, [refused])

    assert _converge(app_sessions, job_id, payload)["completed_steps"] == 2
    assert ran == ["rename", "visibility"]

    with app_sessions() as session:
        assert session.get(Job, job_id).payload["step_results"][0]["result"]["error"] == refused.error


def test_a_rename_overtaken_by_a_later_one_leaves_plex_alone(monkeypatch, app_sessions):
    """A retry can run after the owner renamed the row again."""
    ran, job_id, payload = _rename_job(monkeypatch, app_sessions, [], name="Treasures")

    _converge(app_sessions, job_id, payload)

    assert ran == ["visibility"]


@pytest.mark.parametrize("build", ["per_person", "shared"])
def test_a_queued_rename_renames_the_collections_of_the_rows_own_build(monkeypatch, app_sessions, build):
    """A shared row is one collection under its own label; walking people's labels would miss it, and could
    retitle a person's collection that wears the old name."""
    with app_sessions() as session:
        session.add(Collection(slug="quiet", name="Jewels", name_template="Jewels", build=build))
        session.commit()
    renamed: list[str] = []

    def iterate(state, **kwargs):
        renamed.append(kwargs["build"])
        yield {"done": True, "total": 0, "dry_run": False}

    monkeypatch.setattr(collection_reconcile, "reconcile_row_rename_iter", iterate)
    step = row_rename_step("quiet", build=build, new_template="Jewels", old_template="Gems", scope="collection.rename")
    job_id, payload = _queued_convergence(app_sessions, [step])

    _converge(app_sessions, job_id, payload)

    assert renamed == [build]


def test_a_nickname_rename_plex_failed_on_is_retried(monkeypatch, app_sessions):
    errors = ["sarah: ConnectionError", None]

    async def rename(state, was_called):
        return errors.pop(0)

    monkeypatch.setattr(user_sync, "rename_after_nickname", rename)
    job_id, payload = _queued_convergence(app_sessions, [nickname_rename_step({"sarah": "Sazza"})])

    with pytest.raises(RuntimeError, match="ConnectionError"):
        _converge(app_sessions, job_id, payload)
    with app_sessions() as session:
        saved = session.get(Job, job_id).payload
    assert saved.get("completed_steps", []) == []

    assert _converge(app_sessions, job_id, saved)["completed_steps"] == 1
