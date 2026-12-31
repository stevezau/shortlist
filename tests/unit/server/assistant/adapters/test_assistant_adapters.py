"""The assistant's adapters: each turns an intent into a prepared, approved, atomic change."""

import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from shortlist.engine.models import ArrTarget, RequestConfig
from shortlist.server.assistant.adapters.maintenance import MaintenanceAdapter, MaintenanceIntent
from shortlist.server.assistant.adapters.request import RequestAdapter, RequestIntent
from shortlist.server.assistant.adapters.row import RowAdapter
from shortlist.server.assistant.adapters.settings import SettingsAdapter, SettingsIntent, validate_assistant_values
from shortlist.server.assistant.adapters.setup import SetupAdapter, ThemeRowIntent
from shortlist.server.assistant.adapters.theme import ThemeAdapter, ThemeIntent
from shortlist.server.assistant.changes import ChangeError, ChangeService
from shortlist.server.assistant.monitoring import MonitoringService
from shortlist.server.assistant_auth import Capability, GrantContext
from shortlist.server.db.assistant_models import AssistantChange
from shortlist.server.db.models import (
    CacheRow,
    Collection,
    Event,
    Job,
    RequestCandidate,
    Run,
    RunSharedRow,
    RunUser,
    Setting,
    Theme,
    User,
    utcnow,
)
from shortlist.server.services.requests.actions import apply_request_action_in_session
from shortlist.server.services.settings.mutations import apply_settings_in_session, prepare_settings_in_session
from shortlist.server.services.settings.validation import FETCHED_URL_KEYS
from shortlist.server.services.setup.workflow import SetupReadiness
from tests.db_helpers import create_schema, disposing_engine
from tests.log_support import captured_messages
from tests.unit.server.assistant.assistant_fixtures import candidate


@pytest.mark.parametrize(
    "values",
    [
        {"api.token": "secret"},
        {"tmdb.apikey": "secret"},
        {"new.unknown": True},
        {"row.size": True},
        {"row.size": "20"},
        {"requests.target": "arbitrary"},
    ],
)
def test_unknown_secret_or_wrong_typed_fields_are_refused(values):
    with pytest.raises(ValueError):
        validate_assistant_values(SettingsIntent(values=values))


def test_no_setting_commits_before_its_owed_effects(app_sessions):
    with app_sessions() as session:
        mutation = prepare_settings_in_session(session, None, {"privacy.hide_shared_from_disabled": False})
        assert any(step["kind"] == "privacy.sync" for step in mutation.steps)
        apply_settings_in_session(session, None, mutation)
        session.rollback()
    with app_sessions() as session:
        assert session.get(Setting, "privacy.hide_shared_from_disabled") is None


def test_one_invalid_field_prevents_every_write(app_sessions):
    with app_sessions() as session:
        with pytest.raises(HTTPException):
            prepare_settings_in_session(session, None, {"row.size": 20, "unclassified": 1})
        assert session.get(Setting, "row.size") is None


def test_provider_configuration_requires_explicit_recurring_review(app_sessions):
    with app_sessions() as session:
        plan = SettingsAdapter(None).prepare(session, {"values": {"curator.model": "reviewed-model"}})
        assert plan.requirements.requires_approval
        assert plan.summary["recurring_external_effects"]
        assert "no overall limit" in plan.summary["quota_policy"]


def test_switching_new_people_on_needs_approval(app_sessions):
    """Their Watchlists are requested too, when Watchlist requests are on."""
    with app_sessions() as session:
        plan = SettingsAdapter(None).prepare(session, {"values": {"users.auto_enable": True}})
        assert plan.requirements.requires_approval


@pytest.mark.parametrize(("when", "approval"), [("custom", True), ("weekly", False)])
def test_moving_the_email_to_another_time_needs_approval_when_that_alone_sends_it(when, approval, app_sessions):
    with app_sessions() as session:
        session.add(Setting(key="email.when", value={"v": when}))
        session.flush()
        plan = SettingsAdapter(None).prepare(session, {"values": {"email.send_cron": "5 14 * * 4"}})
        assert plan.requirements.requires_approval is approval


@pytest.mark.parametrize(("backend", "destinations"), [("keenable", ("https://api.keenable.ai",)), ("native", ())])
def test_choosing_keenable_names_its_destination_for_approval(backend, destinations, app_sessions):
    """Keenable needs no key or address, so choosing it is the moment a new host starts getting queries."""
    with app_sessions() as session:
        session.add(Setting(key="llm_web.search_provider", value={"v": "exa"}))
        session.flush()
        plan = SettingsAdapter(None).prepare(session, {"values": {"llm_web.search_provider": backend}})
        assert plan.requirements.destination_ids == destinations
        assert plan.requirements.requires_approval


@pytest.mark.parametrize(
    ("values", "destinations"),
    [
        ({"curator.provider": "openai"}, ("https://api.openai.com/v1",)),
        ({"llm_web.search_provider": "exa"}, ("https://api.exa.ai",)),
        ({"curator.model": "another-model"}, ()),
    ],
    ids=["AI provider", "configured Exa", "model only"],
)
def test_a_change_names_every_host_that_starts_receiving_prompts_or_queries(values, destinations, app_sessions):
    """Exa already has a saved key here, so it is configured; choosing it is still what starts using it."""
    with app_sessions() as session:
        for key, value in (("curator.provider", "anthropic"), ("llm_web.search_provider", "native")):
            session.add(Setting(key=key, value={"v": value}))
        session.add(Setting(key="exa.apikey", value={"v": "saved"}))
        session.flush()
        plan = SettingsAdapter(None).prepare(session, {"values": values})

    assert plan.requirements.destination_ids == destinations


def test_planning_a_settings_change_looks_nothing_up(app_sessions, monkeypatch):
    """The plan is made under SQLite's write lock, which a slow resolver must not hold."""

    def lookup(*args, **kwargs):
        raise AssertionError("a host was resolved inside the transaction")

    monkeypatch.setattr("socket.getaddrinfo", lookup)

    with app_sessions() as session:
        mutation = prepare_settings_in_session(session, None, {"searxng.url": "http://searx.test:8080"})

    assert mutation.values == {"searxng.url": "http://searx.test:8080"}


@pytest.mark.parametrize("key", sorted(FETCHED_URL_KEYS))
def test_an_address_the_server_fetches_is_only_ever_set_in_the_browser(key):
    for intent in (SettingsIntent(values={key: "http://service.test"}), SettingsIntent(resets=[key])):
        with pytest.raises(ValueError, match="owner's browser"):
            validate_assistant_values(intent)


def draft():
    return {
        "action": "create",
        "draft": {
            "name": "A short evening",
            "media": ["movie"],
            "picks": [{"tmdb_id": 12, "media": "movie", "title": "Unverified caller title"}],
        },
    }


def test_theme_tool_does_not_accept_claimed_costs():
    with pytest.raises(ValidationError):
        ThemeIntent.model_validate({**draft(), "tokens": 9999})


def test_theme_nested_fields_do_not_coerce_malformed_values():
    value = draft()
    value["draft"]["picks"][0]["tmdb_id"] = "12"
    with pytest.raises(ValidationError):
        ThemeIntent.model_validate(value)


def test_title_must_be_resolved_and_authoritative_metadata_wins(app_sessions):
    adapter = ThemeAdapter(None)
    with app_sessions() as session:
        with pytest.raises(ValueError, match="Resolve"):
            adapter.prepare(session, draft())
        session.add(
            CacheRow(
                kind="assistant_titles",
                key="movie:12",
                expires_at=time.time() + 3600,
                value={"tmdb_id": 12, "media": "movie", "title": "Verified title", "year": 2003},
            )
        )
        session.flush()
        plan = adapter.prepare(session, draft())
        assert "ai.generate" not in plan.requirements.capabilities
        result = adapter.apply(session, plan.normalized_intent)
        row = session.get(Theme, result.result["theme_id"])
        assert row.ai_tokens == 0
        assert row.origin == "assistant"
        assert row.picks[0]["title"] == "Verified title"
        session.rollback()


def intent():
    return {
        "theme": {"name": "Quiet comedy", "media": ["movie"], "genres": ["Comedy"]},
        "row": {"action": "create", "template_id": "picked-for-you", "values": {"name": "Quiet night"}},
    }


def test_setup_requires_new_inactive_unscheduled_row():
    for fields in [{"enabled": True}, {"schedule": "0 1 * * *"}, {"theme_id": 1}]:
        value = intent()
        value["row"]["values"].update(fields)
        with pytest.raises(ValidationError):
            ThemeRowIntent.model_validate(value)


def test_setup_prepare_is_pure_and_apply_rolls_back_both_objects(app_sessions):
    adapter = SetupAdapter(SimpleNamespace(secrets=None))
    with app_sessions() as session:
        plan = adapter.prepare(session, intent())
        assert not session.new and not session.dirty
        assert session.scalars(select(Theme)).all() == []
        assert session.scalars(select(Collection)).all() == []
        assert len(plan.effects) == 1
        assert [step["kind"] for step in plan.effects[0].payload["steps"]] == ["schedule.rebuild"]
        result = adapter.apply(session, plan.normalized_intent)
        row = session.get(Collection, result.result["row_id"])
        assert row.theme_id == result.result["theme_id"]
        assert row.enabled is False and row.schedule == ""
        session.rollback()
    with app_sessions() as session:
        assert session.scalars(select(Theme)).all() == []
        assert session.scalars(select(Collection)).all() == []


def test_setup_can_pause_future_topups_atomically_with_saved_theme(app_sessions):
    adapter = SetupAdapter(SimpleNamespace(secrets=None))
    definition = intent()
    definition["row"]["values"]["ai_paused"] = True
    with app_sessions() as session:
        plan = adapter.prepare(session, definition)
        assert not session.new and not session.dirty
        result = adapter.apply(session, plan.normalized_intent)
        row = session.get(Collection, result.result["row_id"])
        assert row.ai_paused and row.theme_id == result.result["theme_id"]
        session.rollback()


@pytest.mark.parametrize(
    "intent",
    [
        {"task": "shell", "command": "echo test"},
        {"task": "row.cleanup"},
        {"task": "row.cleanup", "row_id": True},
        {"task": "cache.refresh", "row_id": 1},
        {"task": "delivery.reconcile", "row_id": 1, "payload": {"all": True}},
    ],
)
def test_maintenance_rejects_arbitrary_dispatch_and_ambiguous_targets(intent):
    with pytest.raises(ValueError):
        MaintenanceIntent.model_validate(intent)


def test_maintenance_requires_exact_approval_and_leaves_configuration_intact(setup_env):
    env = setup_env
    state = SimpleNamespace(sessions=env.sessions, secrets=None)
    service = ChangeService(env.sessions, {"maintenance": MaintenanceAdapter(state)})
    with env.sessions() as session:
        session.add(Collection(id=10, slug="owned-row", name="Owned row", library_keys=["1"]))
        session.commit()
    plan = service.prepare(env.principal, "maintenance", {"task": "row.cleanup", "row_id": 10})
    assert plan["authorization"]["can_apply"] is False
    with pytest.raises(ChangeError, match="approval"):
        service.apply(env.principal, plan["change_id"], "cleanup-approved-once")
    service.approve(plan["change_id"], owner_account_id=42)
    receipt = service.apply(env.principal, plan["change_id"], "cleanup-approved-once")
    assert receipt["authorization_basis"] == "operation_approval"
    assert service.apply(env.principal, plan["change_id"], "cleanup-replay") == receipt
    with env.sessions() as session:
        row = session.get(Collection, 10)
        assert row.name == "Owned row" and row.enabled
        job = session.scalars(select(Job)).one()
        assert job.operation_id == receipt["operation_id"]
        assert job.payload["steps"][0]["kind"] == "row.reconcile"
        assert job.payload["steps"][0]["payload"]["slug"] == "owned-row"


def test_uninstall_has_no_hidden_assistant_execution_path(setup_env):
    env = setup_env
    adapter = MaintenanceAdapter(SimpleNamespace(sessions=env.sessions, secrets=None))
    service = ChangeService(env.sessions, {"maintenance": adapter})
    with pytest.raises(ChangeError, match="browser"):
        service.prepare(env.principal, "maintenance", {"task": "uninstall"})
    with env.sessions() as session:
        with pytest.raises(ChangeError, match="browser"):
            adapter.apply(session, {"task": "uninstall"})
        assert list(session.scalars(select(Job))) == []


def test_cache_refresh_is_bounded_and_cannot_smuggle_a_job_payload(setup_env):
    env = setup_env
    adapter = MaintenanceAdapter(SimpleNamespace(sessions=env.sessions, secrets=None))
    with env.sessions() as session:
        plan = adapter.prepare(session, {"task": "cache.refresh"})
        assert not session.new and not session.dirty
        assert plan.requirements.requires_approval is True
        assert plan.requirements.row_ids == ()
        assert plan.effects[0].payload["steps"] == [{"kind": "cache.invalidate", "payload": {}}]
    with pytest.raises(ValueError):
        MaintenanceIntent.model_validate(
            {"task": "cache.refresh", "kind": "user.cleanup", "payload": {"slug": "other"}}
        )


def test_an_applied_cache_refresh_needs_no_job(setup_env):
    env = setup_env
    applied: list[dict] = []
    adapter = MaintenanceAdapter(SimpleNamespace(sessions=env.sessions, secrets=None))
    service = ChangeService(env.sessions, {"maintenance": adapter}, apply_local=applied.extend)
    plan = service.prepare(env.principal, "maintenance", {"task": "cache.refresh"})
    service.approve(plan["change_id"], owner_account_id=env.principal.owner_account_id)

    receipt = service.apply(env.principal, plan["change_id"], "cache-once")

    assert receipt["status"] == "completed"
    assert applied == [{"kind": "cache.invalidate", "payload": {}}]
    with env.sessions() as session:
        assert list(session.scalars(select(Job))) == []


def test_request_intent_rejects_duplicates_and_unbounded_batches():
    with pytest.raises(ValueError):
        RequestIntent(action="send", candidate_ids=[1, 1])
    with pytest.raises(ValueError):
        RequestIntent(action="send", candidate_ids=list(range(1, 27)))


def test_local_action_is_transaction_owned(app_sessions):
    with app_sessions() as session:
        session.add(candidate())
        session.commit()
        assert apply_request_action_in_session(session, "reject", [1])["changed"] == 1
        assert session.get(RequestCandidate, 1).status == "rejected"
        session.rollback()
    with app_sessions() as session:
        assert session.get(RequestCandidate, 1).status == "pending"


def test_a_delete_plan_says_which_rejection_it_lifts(app_sessions):
    with app_sessions() as session:
        request = candidate()
        request.status = "rejected"
        session.add(request)
        session.commit()
        plan = RequestAdapter(SimpleNamespace(secrets=None)).prepare(
            session, {"action": "delete", "candidate_ids": [request.id]}
        )

    assert plan.summary["configuration_diff"] == {
        "1": {"before": "rejected", "after": "deleted (can be suggested again)"}
    }


@pytest.mark.parametrize(
    ("action", "changing"),
    [("reject", {"1"}), ("restore", {"2"}), ("archive", {"3"}), ("delete", {"1", "2"})],
)
def test_a_plan_lists_only_the_titles_the_action_will_change(app_sessions, action, changing):
    with app_sessions() as session:
        for candidate_id, status, hidden in [
            (1, "pending", False),
            (2, "rejected", False),
            (3, "sent", False),
            (4, "sent", True),
        ]:
            request = candidate(candidate_id)
            request.status, request.hidden = status, hidden
            session.add(request)
        session.commit()
        plan = RequestAdapter(SimpleNamespace(secrets=None)).prepare(
            session, {"action": action, "candidate_ids": [1, 2, 3, 4]}
        )
        applied = apply_request_action_in_session(session, action, [1, 2, 3, 4])

    assert set(plan.summary["configuration_diff"]) == changing
    assert plan.summary["unchanged_candidate_ids"] == [i for i in (1, 2, 3, 4) if str(i) not in changing]
    assert f"{len(changing)} of the 4" in plan.summary["description"]
    assert applied["changed"] == len(changing)


def test_send_plan_freezes_destination_body_and_resource_scope(monkeypatch, app_sessions):
    cfg = RequestConfig(
        enabled=True,
        target="arr",
        radarr=ArrTarget("http://radarr", "secret", 7, "/movies", "shortlist"),
    )
    state = SimpleNamespace(secrets=None)
    monkeypatch.setattr("shortlist.server.assistant.adapters.request._request_config", lambda state, session: cfg)
    adapter = RequestAdapter(state)
    with app_sessions() as session:
        person = User(slug="sarah", username="sarah", nickname="Sarah", plex_account_id=10)
        row = Collection(slug="movies", name="Movies", build="per_person")
        request = candidate()
        request.row_slug = "movies"
        session.add_all([person, row, request])
        session.commit()
        plan = adapter.prepare(session, {"action": "send", "candidate_ids": [request.id]})
        assert plan.requirements.capabilities == ("requests.send",)
        assert plan.requirements.row_ids == (row.id,)
        assert plan.requirements.person_ids == (person.id,)
        assert plan.requirements.destination_ids == ("http://radarr",)
        assert plan.effects[0].max_attempts == 1
        entry = plan.effects[0].payload["entries"][0]
        assert entry["target"] == {
            "destination": "http://radarr",
            "service": "radarr",
            "configured": True,
            "quality_profile_id": 7,
            "root_folder": "/movies",
            "tag": "shortlist",
            "monitor": None,
        }
        assert "secret" not in repr(entry)


def test_report_filters_deleted_rows_and_free_text(app_sessions):
    with app_sessions() as session:
        session.add_all(
            [
                User(id=1, plex_account_id=1, username="Allowed", slug="one"),
                User(id=2, plex_account_id=2, username="Other", slug="two"),
                Collection(id=1, slug="one", name="One"),
                Run(id=1, trigger="manual", status="ok"),
            ]
        )
        session.flush()
        session.add_all(
            [
                RunUser(
                    run_id=1,
                    user_id=1,
                    rows_considered={"one": "due", "two": "not_due"},
                    error="Private failure text",
                    trace={"history": "Secret seed"},
                ),
                RunUser(run_id=1, user_id=2, rows_considered={"two": "due"}, trace={"history": "Other history"}),
            ]
        )
        session.commit()
    principal = GrantContext(
        "grant",
        1,
        "client",
        "Assistant",
        "view",
        frozenset({Capability.ACTIVITY_READ}),
        1,
    )
    result = MonitoringService(SimpleNamespace(sessions=app_sessions)).run(principal, 1)
    # Row ``two`` no longer exists, so nothing is said about it, or about a person who only had that row.
    assert [(p["person_id"], p["rows_considered"]) for p in result.data["people"]] == [(1, {"one": "due"})]
    assert "Private failure" not in result.model_dump_json()
    assert "Secret seed" not in result.model_dump_json()
    assert "Other history" not in result.model_dump_json()


def test_an_unreadable_plex_is_not_reported_as_unfinished_setup(setup_env, monkeypatch):
    readiness = SetupReadiness(
        plex_ownership=True, metadata=True, libraries=False, people=True, wizard_completion=False, plex_read_failed=True
    )
    monkeypatch.setattr(
        "shortlist.server.assistant.adapters.maintenance.setup_readiness_in_session", lambda *_: readiness
    )

    with setup_env.sessions() as session, pytest.raises(ChangeError, match="could not read your Plex libraries"):
        MaintenanceAdapter(SimpleNamespace(secrets=None)).prepare(session, {"task": "setup.complete"})


@pytest.mark.parametrize(
    ("step", "target"),
    [("prepare", "setup_readiness_in_session"), ("apply", "complete_setup_in_session")],
)
def test_a_failed_setup_check_is_logged_by_type_only(setup_env, monkeypatch, step, target):
    def broken(session, secrets, libraries):
        raise RuntimeError("PRIVATE_DETAIL")

    monkeypatch.setattr(f"shortlist.server.assistant.adapters.maintenance.{target}", broken)
    with captured_messages() as lines, setup_env.sessions() as session, pytest.raises(ChangeError):
        getattr(MaintenanceAdapter(SimpleNamespace(secrets=None)), step)(session, {"task": "setup.complete"})

    assert any("RuntimeError" in line for line in lines)
    assert not any("PRIVATE_DETAIL" in line for line in lines)


@pytest.fixture
def monitored(tmp_path):
    """A view connection on an install whose only row is ``one`` (row ``two`` was deleted), with nothing recorded."""
    with disposing_engine(create_engine(f"sqlite:///{tmp_path / 'monitoring.db'}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        with sessions() as session:
            session.add_all(
                [
                    User(id=1, slug="one", username="one", plex_account_id=10),
                    User(id=2, slug="two", username="two", plex_account_id=20),
                    Collection(id=1, slug="one", name="One"),
                ]
            )
            session.commit()
        principal = GrantContext(
            "grant",
            1,
            "client",
            "Assistant",
            "view",
            frozenset({Capability.ACTIVITY_READ, Capability.REQUESTS_READ}),
            1,
        )
        service = MonitoringService(SimpleNamespace(sessions=sessions))
        yield SimpleNamespace(sessions=sessions, service=service, principal=principal)


def test_a_finished_run_that_failed_before_anyone_is_reported(monitored):
    with monitored.sessions() as session:
        session.add(Run(id=1, trigger="schedule", status="error", stats={"scope": {"row_slugs": ["one"]}}))
        session.add(Run(id=2, trigger="schedule", status="error", stats={"scope": {"row_slugs": ["two"]}}))
        session.commit()

    listed = monitored.service.runs(monitored.principal).data["items"]

    assert [(item["run_id"], item["status"], item["expected_row_slugs"]) for item in listed] == [(1, "error", ["one"])]
    assert monitored.service.run(monitored.principal, 1).data["status"] == "error"
    with pytest.raises(PermissionError):
        monitored.service.run(monitored.principal, 2)


def test_people_who_failed_or_were_cancelled_before_their_rows_are_reported(monitored):
    with monitored.sessions() as session:
        session.add(Run(id=1, trigger="manual", status="aborted", stats={"scope": {"row_slugs": ["one"]}}))
        session.add(Run(id=2, trigger="manual", status="aborted", stats={"scope": {"row_slugs": ["two"]}}))
        session.flush()
        for run_id in (1, 2):
            session.add(RunUser(run_id=run_id, user_id=1, status="error", error="private", rows_considered={}))
            session.add(RunUser(run_id=run_id, user_id=2, status="cancelled", rows_considered={}))
        session.commit()

    listed = monitored.service.runs(monitored.principal).data["items"]

    assert [item["run_id"] for item in listed] == [1]
    assert listed[0]["people"] == [
        {"person_id": 1, "status": "error", "rows_considered": None, "has_error": True},
        {"person_id": 2, "status": "cancelled", "rows_considered": None, "has_error": False},
    ]


def test_a_shared_rows_stored_skip_code_is_listed_and_an_older_run_without_one_still_reads(monitored):
    """The list reads named columns, so a column the report needs and the query omits breaks every list."""
    with monitored.sessions() as session:
        for run_id in (1, 2):
            session.add(Run(id=run_id, trigger="schedule", status="ok", stats={"scope": {"row_slugs": ["one"]}}))
        session.flush()
        # Run 1 predates `reason_code`: only the sentence its version wrote says why.
        session.add(
            RunSharedRow(
                run_id=1,
                collection_slug="one",
                status="skipped",
                reason="Nobody in this row's audience is enabled, so there was no history to build it from.",
            )
        )
        session.add(
            RunSharedRow(
                run_id=2,
                collection_slug="one",
                status="skipped",
                reason="Reworded since.",
                reason_code="insufficient_active_audience",
            )
        )
        session.commit()

    listed = monitored.service.runs(monitored.principal).data["items"]

    assert [(item["run_id"], item["shared_rows"][0]["reason_code"]) for item in listed] == [
        (2, "insufficient_active_audience"),
        (1, "no_enabled_audience"),
    ]


def test_the_run_list_pages_across_more_runs_than_one_read(monitored):
    with monitored.sessions() as session:
        for run_id in range(1, 131):
            slug = "one" if run_id % 2 else "two"
            session.add(Run(id=run_id, trigger="manual", status="ok", stats={"scope": {"row_slugs": [slug]}}))
        session.commit()

    page = monitored.service.runs(monitored.principal, limit=10, offset=50).data

    assert [item["run_id"] for item in page["items"]] == list(range(29, 9, -2))
    assert page["next_offset"] == 60


def test_a_quiet_connections_activity_survives_a_busy_neighbour(monitored):
    with monitored.sessions() as session:
        session.add(
            AssistantChange(
                id="chg_own",
                grant_id="grant",
                owner_account_id=1,
                client_id="client",
                grant_revision=1,
                kind="row",
                intent={},
                dependencies={},
                requirements={},
                effects=[],
                summary={},
                content_hash="x",
                expires_at=utcnow(),
            )
        )
        session.add(Event(scope="assistant.prepared", level="info", message={"change_id": "chg_own"}))
        session.flush()
        session.add_all(
            Event(scope="assistant.prepared", level="info", message={"change_id": f"chg_{n}"}) for n in range(1001)
        )
        session.commit()

    page = monitored.service.activity(monitored.principal).data

    assert [item["change_id"] for item in page["items"]] == ["chg_own"]
    assert page["next_offset"] is None


def test_what_waits_comes_before_what_is_only_suggested(monitored):
    with monitored.sessions() as session:
        for n, status in ((1, "pending"), (2, "suggested"), (3, "sent"), (4, "suggested")):
            session.add(RequestCandidate(id=n, tmdb_id=n, media_type="movie", title=f"{status} {n}", status=status))
        session.commit()

    page = monitored.service.requests(monitored.principal).data

    assert [item["title"] for item in page["items"]] == ["sent 3", "pending 1", "suggested 4", "suggested 2"]


def test_requests_of_other_rows_do_not_use_up_the_list(monitored):
    with monitored.sessions() as session:
        session.add(RequestCandidate(id=1, tmdb_id=1, media_type="movie", title="Mine", row_slug="one"))
        session.add_all(
            RequestCandidate(id=n, tmdb_id=n, media_type="movie", title=f"Theirs {n}", row_slug="two")
            for n in range(2, 1003)
        )
        session.commit()

    page = monitored.service.requests(monitored.principal).data

    assert [item["title"] for item in page["items"]] == ["Mine"]
    assert page["next_offset"] is None


@pytest.mark.parametrize(
    ("backend", "destination"), [("native", None), ("exa", "https://api.exa.ai")], ids=["native", "exa"]
)
def test_adding_ai_web_search_for_every_row_asks_what_adding_it_to_one_row_asks(backend, destination, app_sessions):
    with app_sessions() as session:
        session.add(Setting(key="curator.provider", value={"v": "anthropic"}))
        session.add(Setting(key="llm_web.search_provider", value={"v": backend}))
        session.add(Collection(slug="evening", name="Evening", enabled=True))
        session.flush()
        row_id = session.scalar(select(Collection.id))
        sources = ["tmdb_similar", "llm_web"]

        every_row = SettingsAdapter(None).prepare(session, {"values": {"candidates.sources": sources}}).requirements
        one_row = (
            RowAdapter(SimpleNamespace(secrets=None))
            .prepare(session, {"action": "update", "row_id": row_id, "values": {"candidate_sources": sources}})
            .requirements
        )

    paid = {"ai.generate", "history.use", "history.providers"}
    assert paid <= set(one_row.capabilities)
    assert paid <= set(every_row.capabilities)
    assert every_row.requires_approval
    expected = {"https://api.anthropic.com", destination} - {None}
    assert set(every_row.destination_ids) == set(one_row.destination_ids) == expected


def test_removing_ai_web_search_needs_no_paid_access(app_sessions):
    with app_sessions() as session:
        session.add(Setting(key="curator.provider", value={"v": "anthropic"}))
        session.add(Setting(key="candidates.sources", value={"v": ["tmdb_similar", "llm_web"]}))
        session.flush()
        plan = SettingsAdapter(None).prepare(session, {"values": {"candidates.sources": ["tmdb_similar"]}})

    assert set(plan.requirements.capabilities) == {"config.write", "runs.execute"}
    assert not plan.requirements.requires_approval
