"""Actual outbound run checkpoints keep money and privacy bounds across failures, races and restarts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from sqlalchemy import select

from shortlist.engine.curator.openai import DEFAULT_MODEL as OPENAI_DEFAULT_MODEL
from shortlist.engine.provider_calls import ProviderCall
from shortlist.server.assistant.adapters.run import ConfiguredRunAdapter
from shortlist.server.assistant.changes import ChangeError, ChangeService
from shortlist.server.assistant.run_spend import RunSpendGuard
from shortlist.server.assistant_auth import Capability, StoredGrantIdentity
from shortlist.server.assistant_auth.models import AssistantGrant
from shortlist.server.assistant_auth.policy import AuthorizationDenied, basic_role_capabilities
from shortlist.server.assistant_auth.repository import require_current_grant_in_session
from shortlist.server.db.models import Collection, Run, Server
from shortlist.server.settings_store import SettingsStore


def _paid_run(state, *, images=False, dry_run=True, acquisitions=0, provider="openai"):
    with state.sessions() as session:
        session.add(Server(id=1, machine_id="paid", url="http://fake.invalid", owner_account_id=42))
        store = SettingsStore(session, state.secrets)
        store.set_in_transaction("curator.provider", provider)
        store.set_in_transaction("curator.api_key", "fake-key-never-sent")
        session.get(Collection, 1).candidate_sources = ["llm_web"]
        if images:
            session.get(Collection, 1).poster = {"mode": "ai"}
        if acquisitions:
            for key, value in {
                "requests.enabled": True,
                "requests.auto_send": True,
                "requests.max_per_run": acquisitions,
                "requests.target": "arr",
                "requests.radarr.url": "http://radarr.test",
                "requests.radarr.apikey": "fake-request-key",
                "requests.radarr.quality_profile_id": 7,
                "requests.radarr.root_folder": "/movies",
                "tmdb.apikey": "fake-tmdb-key",
            }.items():
                store.set_in_transaction(key, value)
        session.add(
            AssistantGrant(
                id="paid-grant",
                owner_account_id=42,
                client_id="paid-client",
                name="Paid test",
                access_role="manage",
                capabilities=sorted(capability.value for capability in basic_role_capabilities("manage")),
            )
        )
        session.commit()
        principal = require_current_grant_in_session(session, StoredGrantIdentity("paid-grant", 42, "paid-client", 1))
    service = ChangeService(state.sessions, {"configured_run": ConfiguredRunAdapter(state)})
    change = service.prepare(principal, "configured_run", {"row_ids": [1], "person_ids": [1], "dry_run": dry_run})
    receipt = service.apply(principal, change["change_id"], "paid-once")
    run_id = receipt["result"]["run_id"]
    with state.sessions() as session:
        run = session.get(Run, run_id)
        run.status = "running"
        run.began_at = datetime.now(UTC)
        session.commit()
    return principal, service, receipt, RunSpendGuard(state, run_id)


def _call(**kwargs):
    values = dict(
        kind="native_search",
        provider="openai",
        destination="https://api.openai.com/v1",
        model=OPENAI_DEFAULT_MODEL,
    )
    return ProviderCall(**(values | kwargs))


def test_provider_checkpoint_commits_before_io(run_env):
    from shortlist.server.assistant.run_spend import AssistantRunCall

    _principal, _service, receipt, guard = _paid_run(run_env)
    # A different session sees the checkpoint while network work would be running.
    with guard(_call()), run_env.sessions() as session:
        claim = session.scalars(select(AssistantRunCall)).one()
        assert claim.status == "external_started"
        assert claim.operation_id == receipt["operation_id"]
    with run_env.sessions() as session:
        assert session.scalars(select(AssistantRunCall)).one().status == "returned"


def test_unknown_call_blocks_further_spend_and_cannot_be_hidden_by_engine_success(run_env):
    principal, service, receipt, guard = _paid_run(run_env)
    with pytest.raises(TimeoutError), guard(_call()):
        raise TimeoutError("provider could have charged")
    with pytest.raises(ChangeError), guard(_call()):
        pytest.fail("new paid call entered after unknown result")
    with run_env.sessions() as session:
        run = session.get(Run, receipt["result"]["run_id"])
        run.status = "ok"  # provider facade swallowed the error and engine used a fallback
        session.commit()
    assert service.get_operation(principal, receipt["operation_id"])["status"] == "outcome_unknown"
    from shortlist.server.assistant.monitoring import MonitoringService

    assert MonitoringService(run_env).runs(principal).data["items"][0]["status"] == "outcome_unknown"


@pytest.mark.parametrize(
    ("mutation", "error", "refusal"),
    [
        ("revoke", AuthorizationDenied, "revoked or missing"),
        ("owner", AuthorizationDenied, "previous installation owner"),
        ("scope", AuthorizationDenied, "missing permission: history.providers"),
        ("role", ChangeError, "require current Manage Shortlist access"),
        ("settings", ChangeError, "configuration or resolved scope changed"),
        ("disabled", ChangeError, "access is disabled"),
    ],
)
def test_every_outbound_call_rechecks_live_authority_before_io(run_env, mutation, error, refusal):
    _principal, _service, _receipt, guard = _paid_run(run_env)
    with run_env.sessions() as session:
        grant = session.get(AssistantGrant, "paid-grant")
        if mutation == "revoke":
            grant.revoked_at = datetime.now(UTC)
        elif mutation == "owner":
            session.get(Server, 1).owner_account_id = 99
        elif mutation == "scope":
            grant.capabilities = [cap for cap in grant.capabilities if cap != Capability.HISTORY_PROVIDERS.value]
        elif mutation == "role":
            grant.access_role = "view"
        elif mutation == "settings":
            SettingsStore(session, run_env.secrets).set_in_transaction("curator.model", "different-model")
        elif mutation == "disabled":
            run_env.assistant_auth = None
        session.commit()
    with pytest.raises(error, match=refusal), guard(_call()):
        pytest.fail("unauthorized provider call entered")


@pytest.mark.parametrize(
    "change",
    [
        {"model": "expensive-other-model"},
        {"destination": "https://evil.invalid"},
        {"kind": "image"},
    ],
)
def test_runtime_descriptor_cannot_exceed_the_exact_contract(run_env, change):
    _principal, _service, _receipt, guard = _paid_run(run_env)
    with pytest.raises(ChangeError), guard(_call(**change)):
        pytest.fail("unplanned provider effect entered")


def test_a_later_revision_stops_a_run_whose_token_lost_a_capability(run_env):
    _principal, _service, _receipt, guard = _paid_run(run_env)
    with guard(_call()):
        pass
    with run_env.sessions() as session:
        grant = session.get(AssistantGrant, "paid-grant")
        grant.revision += 1
        grant.capabilities = [cap for cap in grant.capabilities if cap != Capability.HISTORY_USE.value]
        session.commit()
    with pytest.raises(AuthorizationDenied, match=r"missing permission: history\.use"), guard(_call()):
        pytest.fail("a narrowed grant spent again")


def _request(run_env):
    from shortlist.engine.models import MediaType, MissingTitle
    from shortlist.engine.requests.config import resolve_request_config

    with run_env.sessions() as session:
        config = run_env.run_service.engine_config(
            session, SettingsStore(session, run_env.secrets), dry_run=False, collection_ids=[1]
        )
        cfg = resolve_request_config(config.requests, config.rows[0].request_overrides)
    return cfg, MissingTitle(777, "A film", MediaType.MOVIE, 2000, 8.5, 999)


def test_acquisition_count_is_atomic_with_global_claim_and_blocks_other_origins(run_env):
    from shortlist.engine.models import RequestOutcome
    from shortlist.server.db.assistant_models import AssistantRequestDispatch
    from shortlist.server.services.requests.actions import AutomaticRequestGuard

    _principal, _service, receipt, guard = _paid_run(run_env, dry_run=False, acquisitions=1)
    cfg, title = _request(run_env)
    with guard.acquisition("row-one", title, cfg) as record:
        assert record is not None
        with run_env.sessions() as session:
            claim = session.scalars(select(AssistantRequestDispatch)).one()
            assert claim.origin == "assistant_run" and claim.operation_id == receipt["operation_id"]
            assert "fake-request-key" not in str(claim.request_body)
        with AutomaticRequestGuard(run_env.sessions)("row-one", title, cfg) as other:
            assert other is None
        record(RequestOutcome(title.tmdb_id, title.title, title.media_type, "requested"))
    from dataclasses import replace

    with pytest.raises(ChangeError, match="budget"), guard.acquisition("row-one", replace(title, tmdb_id=778), cfg):
        pytest.fail("acquisition budget overrun")


def test_parallel_acquisitions_cannot_overrun_one_remaining_slot(run_env):
    from dataclasses import replace

    from shortlist.engine.models import RequestOutcome

    _principal, _service, _receipt, guard = _paid_run(run_env, dry_run=False, acquisitions=1)
    cfg, title = _request(run_env)
    together = Barrier(2, timeout=5)

    def send(tmdb_id):
        candidate = replace(title, tmdb_id=tmdb_id)
        together.wait()
        try:
            with guard.acquisition("row-one", candidate, cfg) as record:
                record(RequestOutcome(candidate.tmdb_id, candidate.title, candidate.media_type, "requested"))
                return "sent"
        except ChangeError:
            return "denied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(send, [777, 778])) == ["denied", "sent"]


def test_existing_global_claim_does_not_consume_run_acquisition_allowance(run_env):
    from dataclasses import replace

    from shortlist.engine.models import RequestOutcome
    from shortlist.server.db.assistant_models import AssistantRequestDispatch
    from shortlist.server.services.requests.actions import AutomaticRequestGuard

    _principal, _service, _receipt, guard = _paid_run(run_env, dry_run=False, acquisitions=1)
    cfg, title = _request(run_env)
    with AutomaticRequestGuard(run_env.sessions)("row-one", title, cfg) as record:
        record(RequestOutcome(title.tmdb_id, title.title, title.media_type, "requested"))
    with guard.acquisition("row-one", title, cfg) as blocked:
        assert blocked is None
    other = replace(title, tmdb_id=778)
    with guard.acquisition("row-one", other, cfg) as record:
        assert record is not None
        record(RequestOutcome(other.tmdb_id, other.title, other.media_type, "requested"))
    with run_env.sessions() as session:
        assert (
            len(
                list(
                    session.scalars(
                        select(AssistantRequestDispatch).where(AssistantRequestDispatch.origin == "assistant_run")
                    )
                )
            )
            == 1
        )


def test_acquisition_unknown_stops_subsequent_provider_calls(run_env):
    principal, service, receipt, guard = _paid_run(run_env, dry_run=False, acquisitions=1)
    cfg, title = _request(run_env)
    with pytest.raises(TimeoutError), guard.acquisition("row-one", title, cfg):
        raise TimeoutError("could have accepted the request")
    with pytest.raises(ChangeError), guard(_call()):
        pytest.fail("provider spend after uncertain acquisition")
    assert service.get_operation(principal, receipt["operation_id"])["status"] == "outcome_unknown"


def test_google_native_search_discloses_its_uncapped_internal_searches(run_env):
    _principal, _service, receipt, guard = _paid_run(run_env, provider="google")
    from shortlist.server.db.assistant_models import AssistantChange

    with run_env.sessions() as session:
        change = session.get(AssistantChange, receipt["change_id"])
        assert change.summary["provider_managed_search"] is True
    with guard(
        _call(
            provider="google",
            destination="https://generativelanguage.googleapis.com",
            model="gemini-flash-latest",
        )
    ):
        pass


def test_startup_marks_interrupted_provider_call_unknown_without_replay(run_env):
    from shortlist.server.assistant.run_spend import AssistantRunCall, recover_assistant_run_calls

    principal, service, receipt, _guard = _paid_run(run_env)
    with run_env.sessions() as session:
        from dataclasses import asdict

        session.add(
            AssistantRunCall(
                run_id=receipt["result"]["run_id"], operation_id=receipt["operation_id"], **asdict(_call())
            )
        )
        session.commit()
    assert recover_assistant_run_calls(run_env.sessions) == 1
    assert recover_assistant_run_calls(run_env.sessions) == 0
    assert service.get_operation(principal, receipt["operation_id"])["status"] == "outcome_unknown"


def test_public_run_and_preview_accept_only_saved_selectors():
    from shortlist.server.assistant.adapters.run import ConfiguredRunIntent
    from shortlist.server.assistant.tools import PreviewRowInput

    assert set(ConfiguredRunIntent.model_json_schema()["properties"]) == {
        "row_ids",
        "person_ids",
        "dry_run",
        "include_shared",
    }
    assert set(PreviewRowInput.model_json_schema()["properties"]) == {"row_id", "person_ids", "include_shared"}


def test_frozen_context_receives_live_guards_before_any_network_client_is_used(run_env, monkeypatch):
    from types import SimpleNamespace

    _principal, _service, receipt, _guard = _paid_run(run_env)

    def builder(**kwargs):
        session = kwargs["session"]
        config = run_env.run_service.engine_config(
            session, SettingsStore(session, run_env.secrets), dry_run=True, collection_ids=[1]
        )
        return SimpleNamespace(
            config=config, call_guard=kwargs["call_guard"], acquisition_guard=kwargs["acquisition_guard"]
        )

    monkeypatch.setattr(run_env.run_service, "build_context", builder)
    ctx, _profiles = run_env.run_service._build_assistant_context(
        receipt["result"]["run_id"], dry_run=True, loop=None, log_sink=None
    )
    assert isinstance(ctx.call_guard, RunSpendGuard)
    assert ctx.acquisition_guard.__self__ is ctx.call_guard
    with ctx.call_guard(_call()):
        pass


def test_apply_replay_never_queues_a_second_run(run_env):
    principal, service, receipt, _guard = _paid_run(run_env)
    assert service.apply(principal, receipt["change_id"], "second-key") == receipt
    with run_env.sessions() as session:
        assert len(list(session.scalars(select(Run)))) == 1


@pytest.mark.parametrize("contract_policy", [None, "bounded_run_v0"])
def test_a_run_planned_by_an_earlier_version_never_calls_out_after_a_restart(run_env, contract_policy):
    """A bounded run queued before the upgrade has no policy in its contract: it must not send or spend again."""
    import asyncio

    from shortlist.server.assistant.run_spend import AssistantRunCall

    _principal, _service, receipt, guard = _paid_run(run_env)
    run_id = receipt["result"]["run_id"]
    with run_env.sessions() as session:
        run = session.get(Run, run_id)
        contract = {key: value for key, value in run.stats["assistant_contract"].items() if key != "policy"}
        if contract_policy:
            contract["policy"] = contract_policy
        run.stats = {**run.stats, "assistant_contract": contract}
        session.commit()

    with pytest.raises(ChangeError, match="earlier version"), guard(_call()):
        pytest.fail("an earlier version's run spent again")
    with pytest.raises(ChangeError, match="earlier version"):
        run_env.run_service._build_assistant_context(run_id, dry_run=True, loop=None, log_sink=None)
    with run_env.sessions() as session:
        session.get(Run, run_id).status = "queued"
        session.commit()
    with pytest.raises(ChangeError, match="earlier version"):
        asyncio.run(run_env.run_service.dispatch_queued_assistant_run(run_id))
    with run_env.sessions() as session:
        assert list(session.scalars(select(AssistantRunCall))) == []


@pytest.mark.parametrize("derived", ["cold_start", "history_depth"])
def test_runtime_person_progress_does_not_invalidate_approved_remaining_calls(run_env, derived):
    from shortlist.server.db.models import User

    _principal, _service, _receipt, guard = _paid_run(run_env)
    with guard(_call()):
        pass
    # These fields are written by persist_user_live/reconcile_watched during the same run.
    with run_env.sessions() as session:
        person = session.get(User, 1)
        if derived == "cold_start":
            person.cold_start = True
        else:
            person.prefs = {**person.prefs, "history_depth": 42}
        session.commit()
    with guard(_call()):
        pass


def test_real_person_preference_changes_still_invalidate_remaining_calls(run_env):
    from shortlist.server.db.models import User

    _principal, _service, _receipt, guard = _paid_run(run_env)
    with run_env.sessions() as session:
        person = session.get(User, 1)
        person.prefs = {**person.prefs, "excluded_genres": ["Horror"]}
        session.commit()
    with pytest.raises(ChangeError, match="changed"), guard(_call()):
        pytest.fail("a changed preference cannot reuse the frozen run context")


def test_failed_result_checkpoint_stops_more_calls_and_terminal_receipt_is_unknown(run_env, monkeypatch):
    principal, service, receipt, guard = _paid_run(run_env)
    original = guard._finish_provider

    def failed_checkpoint(*args, **kwargs):
        raise OSError("the provider returned but the database checkpoint failed")

    monkeypatch.setattr(guard, "_finish_provider", failed_checkpoint)
    with pytest.raises(OSError), guard(_call()):
        pass
    monkeypatch.setattr(guard, "_finish_provider", original)
    # Even if progress persistence reports a successful engine fallback, the unfinished ledger wins.
    with run_env.sessions() as session:
        session.get(Run, receipt["result"]["run_id"]).status = "ok"
        session.commit()
    assert service.get_operation(principal, receipt["operation_id"])["status"] == "outcome_unknown"
    with run_env.sessions() as session:
        session.get(Run, receipt["result"]["run_id"]).status = "running"
        session.commit()
    with pytest.raises(ChangeError), guard(_call()):
        pytest.fail("paid work continued after a failed result checkpoint")


def test_a_group_code_the_run_claims_for_itself_does_not_stop_it(run_env):
    from shortlist.server.db.models import User
    from shortlist.server.services.people.group_codes import claim_group_code

    _principal, _service, _receipt, guard = _paid_run(run_env)
    with run_env.sessions() as session:
        account_id = session.get(User, 1).plex_account_id
    assert claim_group_code(run_env.sessions, account_id, frozenset()) is not None
    with guard(_call()):
        pass


def test_every_person_column_is_classified_as_owner_controlled_or_written_by_a_run():
    from shortlist.server.assistant.snapshots import DERIVED_USER_COLUMNS
    from shortlist.server.db.models import User

    # A column added here is an owner's to change: a run that writes it itself belongs in DERIVED_USER_COLUMNS,
    # or it stops assistant runs part-way.
    owner_controlled = {
        "id",
        "plex_account_id",
        "username",
        "slug",
        "avatar_url",
        "nickname",
        "friendly_name",
        "shown_name",
        "user_type",
        "restricted",
        "restriction_profile",
        "enabled",
        "manage_sharing",
        "departed_at",
        "removed_at",
        "label",
        "request_tag",
        "requested_by_tag",
        "seerr_user_id",
        "prefs",
        "email_picks",
        "email_address",
        "email_stopped_at",  # the person's own: a plan made before they stopped the emails must not switch them on
    }
    assert set(User.__table__.columns.keys()) == owner_controlled | DERIVED_USER_COLUMNS
    assert not owner_controlled & DERIVED_USER_COLUMNS
