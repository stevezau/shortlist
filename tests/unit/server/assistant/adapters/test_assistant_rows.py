"""Assistant row intents are strict, catalog-backed and transaction-owned."""

import sqlite3
from contextlib import closing
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from shortlist.server.assistant.adapters.row import _COSMETIC_FIELDS, RowAdapter, RowIntent, _affects_recurrence
from shortlist.server.assistant.changes import ChangeService
from shortlist.server.assistant_auth import Capability
from shortlist.server.assistant_auth.credentials import CredentialHasher
from shortlist.server.assistant_auth.repository import AssistantAuthRepository
from shortlist.server.db.models import Collection, CollectionAudience, Event, Server, Setting, Theme, User
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import create_schema, disposing_engine


def test_row_intent_rejects_ambiguous_or_unknown_shapes():
    with pytest.raises(ValidationError):
        RowIntent.model_validate({"action": "delete", "row_id": 1, "values": {"enabled": False}})
    with pytest.raises(ValidationError):
        RowIntent.model_validate({"action": "create", "template_id": "picked-for-you", "values": {"mystery": 1}})


def test_catalog_create_defaults_disabled_and_is_rollback_safe(app_sessions):
    adapter = RowAdapter(SimpleNamespace(secrets=None))
    intent = {"action": "create", "template_id": "picked-for-you", "values": {"name": "Quiet picks"}}
    with app_sessions() as session:
        plan = adapter.prepare(session, intent)
        assert plan.normalized_intent["values"]["enabled"] is False
        assert "rows.create" in plan.requirements.capabilities
        assert session.query(Collection).count() == 0
        result = adapter.apply(session, plan.normalized_intent)
        assert session.get(Collection, result.result["row_id"]).enabled is False
        session.rollback()
    with app_sessions() as session:
        assert session.query(Collection).count() == 0


@pytest.mark.parametrize(
    ("values", "reaches_plex_by_itself"),
    [
        ({"enabled": True, "schedule": "30 3 * * *"}, True),
        ({"enabled": True, "schedule": ""}, False),
        ({"enabled": False, "schedule": "30 3 * * *"}, False),
    ],
)
def test_only_a_new_row_that_runs_by_itself_is_a_first_delivery(app_sessions, values, reaches_plex_by_itself):
    with app_sessions() as session:
        adapter = RowAdapter(SimpleNamespace(secrets=None))

        plan = adapter.prepare(session, {"action": "create", "template_id": "popular-here", "values": values})

    assert plan.summary["future_effects"]["first_delivery"] is reaches_plex_by_itself


def test_a_change_to_a_switched_on_row_is_not_a_first_delivery(recurring_row):
    session, row, adapter, _ = recurring_row
    row.schedule = "30 3 * * *"
    session.commit()

    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"size": 12}})

    effects = plan.summary["future_effects"]
    assert (effects["plex_delivery"], effects["first_delivery"]) == (True, False)


def test_a_row_made_from_a_template_is_named_in_the_owners_language_unless_a_name_is_given(app_sessions):
    adapter = RowAdapter(SimpleNamespace(secrets=None))
    with app_sessions() as session:
        SettingsStore(session).set("row.language", "da")
        unnamed = adapter.prepare(session, {"action": "create", "template_id": "popular-here", "values": {}})
        named = adapter.prepare(
            session, {"action": "create", "template_id": "popular-here", "values": {"name": "Our favourites"}}
        )

    assert unnamed.normalized_intent["values"]["name"] == "👥 Populært på denne server: {library_name}"
    assert named.normalized_intent["values"]["name"] == "Our favourites"


def test_delete_declares_exact_row_and_ordered_cleanup(app_sessions):
    adapter = RowAdapter(SimpleNamespace(secrets=None))
    with app_sessions() as session:
        row = Collection(slug="shared-picks", name="Shared picks", build="shared")
        session.add(row)
        session.commit()
        plan = adapter.prepare(session, {"action": "delete", "row_id": row.id})
        assert plan.requirements.row_ids == (row.id,)
        assert {"rows.delete", "runs.execute", "audiences.write"} <= set(plan.requirements.capabilities)
        assert [step["kind"] for step in plan.effects[0].payload["steps"]] == [
            "row.reconcile",
            "privacy.sync",
            "schedule.rebuild",
        ]


@pytest.fixture
def row_change_service(tmp_path):
    with disposing_engine(create_engine(f"sqlite:///{tmp_path / 'assistant-rows.db'}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        with sessions() as session:
            session.add_all(
                [
                    Server(machine_id="rows", url="http://unused.invalid", owner_account_id=42),
                    Collection(id=1, slug="seasonal", name="Seasonal", library_keys=["1"]),
                    Collection(id=2, slug="popular", name="Popular", library_keys=["1"]),
                ]
            )
            session.commit()
        repository = AssistantAuthRepository(sessions, CredentialHasher(b"assistant-row-change-test-key-000"))
        principal = repository.create_grant(
            owner_account_id=42,
            client_id="row-change-test",
            name="Row change test",
            access_role="manage",
        )
        service = ChangeService(sessions, {"row": RowAdapter(SimpleNamespace(secrets=SecretBox(tmp_path)))})
        yield SimpleNamespace(sessions=sessions, principal=principal, service=service)


@pytest.mark.parametrize(
    ("values", "field", "expected"),
    [
        (
            {"poster": {"mode": "text", "title": "{season_emoji} {season} Favourites", "subtitle": "", "style": ""}},
            "poster",
            {"mode": "text", "title": "{season_emoji} {season} Favourites", "subtitle": "", "style": ""},
        ),
        (
            {
                "hub_anchor": {
                    "1": {"row": "popular", "before": False, "top": False, "enabled": True},
                }
            },
            "hub_anchor",
            {"1": {"anchor": "", "row": "popular", "before": False, "top": False, "enabled": True}},
        ),
        (
            {"ai_instructions": {"mode": "add", "text": "Keep the seasonal framing."}},
            "ai_instructions",
            {"mode": "add", "text": "Keep the seasonal framing."},
        ),
    ],
)
def test_nested_row_updates_are_plannable_and_auditable_json(row_change_service, values, field, expected):
    plan = row_change_service.service.prepare(
        row_change_service.principal,
        "row",
        {"action": "update", "row_id": 1, "values": values},
    )

    assert plan["summary"]["configuration_diff"][field]["after"] == expected
    row_change_service.service.apply(row_change_service.principal, plan["change_id"], f"nested-{field}")

    with row_change_service.sessions() as session:
        event = session.query(Event).filter_by(scope="assistant.applied").one()
        assert event.message["diff"][field]["after"] == expected


@pytest.fixture
def recurring_row(app_sessions):
    from shortlist.server.settings_store import SettingsStore

    with app_sessions() as session:
        row = Collection(slug="paid-picks", name="Paid picks", enabled=True, candidate_sources=["llm_web"])
        session.add(row)
        store = SettingsStore(session)
        store.set_in_transaction("curator.provider", "openai")
        session.commit()
        yield session, row, RowAdapter(SimpleNamespace(secrets=None)), store


@pytest.mark.parametrize(
    "values",
    [
        {"schedule": "0 5 * * *"},
        {"size": 12},
        {"refresh_days": 2},
        {"ai_instructions": {"mode": "add", "text": "Prefer gentle comedy"}},
        {"poster": {"mode": "ai"}},
        {"req_auto_min_rating": 8.5},
    ],
)
def test_enabled_paid_row_input_changes_require_exact_review(recurring_row, values):
    session, row, adapter, _store = recurring_row
    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": values})
    assert plan.requirements.requires_approval
    assert {"ai.generate", "history.use", "history.providers"} <= set(plan.requirements.capabilities)
    assert "https://api.openai.com/v1" in plan.requirements.destination_ids
    assert not session.dirty


def test_a_plan_lists_the_people_the_saved_row_will_keep(recurring_row):
    """Sending only the kind of audience keeps the chosen people, so the owner's review and the limit count them."""
    session, row, adapter, _store = recurring_row
    people = [User(plex_account_id=n, username=f"viewer{n}", slug=f"viewer{n}") for n in (11, 12, 13)]
    session.add_all(people)
    session.flush()
    kept, added = {people[0].id, people[1].id}, people[2].id
    row.audience = "subset"
    session.add_all(CollectionAudience(collection_id=row.id, user_id=person) for person in kept)
    session.commit()

    def plan(values):
        return adapter.prepare(session, {"action": "update", "row_id": row.id, "values": values}).requirements

    assert set(plan({"audience": "subset"}).person_ids) == kept
    assert set(plan({"size": 12}).person_ids) == kept
    assert set(plan({"audience_user_ids": [added]}).person_ids) == {added}
    assert set(plan({"audience": "everyone"}).person_ids) == kept | {added}


@pytest.mark.parametrize("on", [True, "true", 1])
def test_switching_a_row_on_needs_permission_however_it_is_spelled(recurring_row, on):
    session, row, adapter, _store = recurring_row
    row.enabled, row.candidate_sources = False, ["tmdb_similar"]
    session.commit()

    update = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"enabled": on}})
    sending = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"req_auto_send": on}})
    create = adapter.prepare(
        session, {"action": "create", "template_id": "picked-for-you", "values": {"name": "Quiet", "enabled": on}}
    )

    assert {"rows.activate", "runs.execute"} <= set(update.requirements.capabilities)
    assert "requests.send" in sending.requirements.capabilities
    assert {"rows.activate", "runs.execute"} <= set(create.requirements.capabilities)


@pytest.mark.parametrize("mode", ["ai", "generate"])
def test_asking_for_an_ai_poster_needs_approval_under_either_name(recurring_row, mode):
    session, row, adapter, _store = recurring_row
    row.candidate_sources = ["tmdb_similar"]
    session.commit()

    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"poster": {"mode": mode}}})

    assert plan.requirements.requires_approval
    assert "ai.generate" in plan.requirements.capabilities
    assert "https://api.openai.com/v1" in plan.requirements.destination_ids


def test_recurring_request_threshold_declares_actual_destination(recurring_row):
    session, row, adapter, store = recurring_row
    row.candidate_sources = ["tmdb_similar"]
    for key, value in {
        "requests.enabled": True,
        "requests.auto_send": True,
        "requests.target": "arr",
        "requests.radarr.url": "http://radarr.test",
    }.items():
        store.set_in_transaction(key, value)
    session.commit()
    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"req_auto_min_rating": 8.5}})
    assert plan.requirements.requires_approval
    assert "requests.send" in plan.requirements.capabilities
    assert plan.requirements.destination_ids == ("http://radarr.test",)


@pytest.mark.parametrize(("target", "service"), [("arr", "radarr"), ("arr", "sonarr"), ("overseerr", "overseerr")])
def test_a_service_address_with_a_login_is_planned_without_it(recurring_row, target, service):
    session, row, adapter, store = recurring_row
    row.candidate_sources = ["tmdb_similar"]
    for key, value in {
        "requests.enabled": True,
        "requests.auto_send": True,
        "requests.target": target,
        f"requests.{service}.url": "http://sarah:hunter2@apps.test/base/",
    }.items():
        store.set_in_transaction(key, value)
    session.commit()

    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"req_auto_min_rating": 8.5}})

    assert plan.requirements.destination_ids == ("http://apps.test/base",)
    assert plan.summary["future_effects"]["destinations"] == ["http://apps.test/base"]
    assert "hunter2" not in repr(plan)


AI_ROW = {"theme_mode": "agent", "agent_prompt": "Films for a quiet evening"}


@pytest.mark.parametrize(
    ("kind", "uses_ai", "sends"),
    [
        ({}, True, True),
        ({"seasons": ["halloween"]}, False, True),
        ({"build": "shared"}, False, False),
        ({"watchlist_row": True}, False, False),
        ({"requests_row": True}, False, False),
        ({"trailer_row": True}, True, False),
        ({**AI_ROW, "agent_scope": "person"}, True, False),
        ({**AI_ROW, "agent_scope": "everyone", "build": "shared"}, True, False),
    ],
    ids=[
        "looks for titles",
        "seasonal",
        "for everyone",
        "watchlist",
        "requests",
        "titles to ask for",
        "AI row",
        "shared AI row",
    ],
)
def test_a_change_names_ai_and_downloads_only_for_a_row_that_uses_them(recurring_row, kind, uses_ai, sends):
    """With AI web search in the server's own sources and automatic requests on, which most rows never touch."""
    session, row, adapter, store = recurring_row
    for key, value in {
        "candidates.sources": ["tmdb_similar", "llm_web"],
        "requests.enabled": True,
        "requests.auto_send": True,
        "requests.target": "overseerr",
        "requests.overseerr.url": "http://apps.test",
    }.items():
        store.set_in_transaction(key, value)
    row.candidate_sources = []
    for field, value in kind.items():
        setattr(row, field, value)
    session.commit()

    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"size": 12}})

    effects = plan.summary["future_effects"]
    assert (effects["provider_generation"], effects["request_sends"]) == (uses_ai, sends)
    assert ("https://api.openai.com/v1" in effects["destinations"]) is uses_ai
    assert ("http://apps.test" in effects["destinations"]) is sends
    assert plan.requirements.requires_approval is (uses_ai or sends)


@pytest.mark.parametrize(
    ("provider", "mode", "uses_ai", "sends"),
    [("openai", "wait", True, False), ("openai", "send_suggested", True, True), ("none", "send_all", False, True)],
)
def test_a_titles_to_ask_for_row_names_what_its_nightly_job_and_the_watchlists_do(
    recurring_row, provider, mode, uses_ai, sends
):
    session, row, adapter, store = recurring_row
    for key, value in {
        "curator.provider": provider,
        "requests.enabled": True,
        "requests.auto_send": False,
        "requests.watchlist_mode": mode,
        "requests.target": "overseerr",
        "requests.overseerr.url": "http://apps.test",
    }.items():
        store.set_in_transaction(key, value)
    row.candidate_sources, row.trailer_row = [], True
    session.commit()

    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"size": 12}})

    paid = {"ai.generate", "history.use", "history.providers"}
    assert paid & set(plan.requirements.capabilities) == (paid if uses_ai else set())
    assert ("requests.send" in plan.requirements.capabilities) is sends
    sent_to = (["https://api.openai.com/v1"] if uses_ai else []) + (["http://apps.test"] if sends else [])
    assert sorted(plan.requirements.destination_ids) == sorted(sent_to)


_OPENAI, _ANTHROPIC, _HISTORY = "https://api.openai.com/v1", "https://api.anthropic.com", "history.providers"


@pytest.mark.parametrize(
    ("scheduled_ok", "fields", "sent_to", "on_plan", "on_provider"),
    [
        pytest.param(True, {}, [_OPENAI], True, False, id="the-plan-makes-it"),
        pytest.param(False, {}, [_ANTHROPIC], False, True, id="no-ok-for-scheduled-lists"),
        pytest.param(None, {}, [_ANTHROPIC], False, True, id="never-signed-in"),
        pytest.param(True, {"agent_scope": "person"}, [_ANTHROPIC], False, True, id="a-list-for-each-person"),
        pytest.param(True, {"poster": {"mode": "ai"}}, [_ANTHROPIC, _OPENAI], True, True, id="ai-poster"),
        pytest.param(
            True, {"triggers": [{"event": "finished_film"}]}, [_ANTHROPIC, _OPENAI], True, True, id="watching"
        ),
        pytest.param(True, {"provider": "none"}, [_OPENAI], True, False, id="no-key"),
        pytest.param(
            True,
            {"provider": "none", "triggers": [{"event": "finished_film"}]},
            [_OPENAI],
            True,
            False,
            id="watching-without-a-key",
        ),
        pytest.param(True, {"theme_mode": "fixed"}, [_ANTHROPIC], False, True, id="not-a-row-with-new-lists"),
        pytest.param(True, {"ai_paused": True}, [], False, False, id="paused"),
    ],
)
def test_an_ai_row_names_the_ai_that_makes_its_lists(
    recurring_row, scheduled_ok, fields, sent_to, on_plan, on_provider
):
    session, row, adapter, store = recurring_row
    fields = dict(fields)
    store.set_in_transaction("curator.provider", fields.pop("provider", "anthropic"))
    # The server's own sources, which an AI row never uses: they must not add a company or anyone's history.
    store.set_in_transaction("candidates.sources", ["tmdb_similar", "llm_web"])
    store.set_in_transaction("llm_web.search_provider", "exa")
    if scheduled_ok is not None:
        session.add(Setting(key="chatgpt.connection", value={"v": "ciphertext"}))
        store.set_in_transaction("chatgpt.consent", {"background": scheduled_ok})
    row.candidate_sources, row.build, row.theme_mode, row.agent_prompt = [], "shared", "agent", "Quick comedies"
    row.agent_scope, row.agent_tools = "everyone", ["trending"]
    if fields.get("theme_mode") == "fixed":
        session.add(Theme(id=5, slug="quick", name="Quick", brief="Quick comedies"))
        session.flush()
        row.build, row.theme_id, row.candidate_sources = "per_person", 5, ["tmdb_similar"]
    if fields.get("agent_scope") == "person":
        row.build = "per_person"
    for field, value in fields.items():
        setattr(row, field, value)
    session.commit()

    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"size": 12}})

    effects = plan.summary["future_effects"]
    assert list(plan.requirements.destination_ids) == effects["destinations"] == sent_to
    assert (effects["chatgpt_plan"], effects["provider_generation"]) == (on_plan, on_provider)
    reads_history = "agent_scope" in fields or "poster" in fields
    assert (_HISTORY in plan.requirements.capabilities) is reads_history


def test_a_search_address_with_a_login_is_planned_without_it(recurring_row):
    session, row, adapter, store = recurring_row
    store.set_in_transaction("llm_web.search_provider", "searxng")
    store.set_in_transaction("searxng.url", "http://sarah:hunter2@searx.test/")
    session.commit()

    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"size": 12}})

    assert "http://searx.test" in plan.requirements.destination_ids
    assert "hunter2" not in repr(plan)


def test_disable_paid_row_does_not_require_new_spend_approval(recurring_row):
    session, row, adapter, _store = recurring_row
    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"enabled": False}})
    assert not plan.requirements.requires_approval
    assert "ai.generate" not in plan.requirements.capabilities


def test_explicit_pause_keeps_saved_picks_and_resume_requires_review(recurring_row):
    from shortlist.server.db.models import Theme

    session, row, adapter, _store = recurring_row
    theme = Theme(slug="fixed", name="Fixed")
    session.add(theme)
    session.flush()
    row.theme_id, row.candidate_sources = theme.id, ["tmdb_similar"]
    session.commit()
    pause = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"ai_paused": True}})
    assert not pause.requirements.requires_approval and pause.effects == ()
    assert not session.dirty
    adapter.apply(session, pause.normalized_intent)
    assert row.ai_paused and row.theme_id == theme.id
    session.commit()
    cached = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"schedule": "0 5 * * *"}})
    assert not cached.requirements.requires_approval
    resume = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"ai_paused": False}})
    assert resume.requirements.requires_approval
    assert "https://api.openai.com/v1" in resume.requirements.destination_ids


def test_pause_is_strict_and_only_valid_on_themed_rows(recurring_row):
    session, row, adapter, _store = recurring_row
    with pytest.raises(ValidationError):
        RowIntent(action="update", row_id=row.id, values={"ai_paused": "false"})
    with pytest.raises(ValueError, match="Only an AI row"):
        adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"ai_paused": True}})


def test_current_libraries_are_read_before_the_write_lock_is_taken(tmp_path, monkeypatch):
    """Plex can take seconds to answer, and every other writer would wait behind BEGIN IMMEDIATE."""
    database = tmp_path / "rows-lock.db"
    with disposing_engine(create_engine(f"sqlite:///{database}")) as engine:
        create_schema(engine)
        sessions = sessionmaker(engine, expire_on_commit=False)
        secrets = SecretBox(tmp_path)
        with sessions() as session:
            session.add(Server(machine_id="lock", url="http://unused.invalid", owner_account_id=42))
            row = Collection(slug="picks", name="Picks", media="movie", library_keys=["1"])
            session.add(row)
            store = SettingsStore(session, secrets)
            store.set_in_transaction("plex.url", "http://plex.test")
            store.set_in_transaction("plex.token", "made-up-token")
            session.commit()
            row_id = row.id
        reads = []

        class Plex:
            def __init__(self, *args, **kwargs):
                pass

            def close(self):
                pass

            def sections(self):
                with closing(sqlite3.connect(database, timeout=0)) as other_writer:
                    other_writer.execute("BEGIN IMMEDIATE")
                    other_writer.rollback()
                reads.append(True)
                return [SimpleNamespace(key="1", type="movie"), SimpleNamespace(key="2", type="movie")]

        monkeypatch.setattr("shortlist.server.assistant.adapters.row.PlexClient", Plex)
        principal = AssistantAuthRepository(
            sessions, CredentialHasher(b"rows-lock-key-000000000000000000")
        ).create_grant(
            owner_account_id=42,
            client_id="rows-lock",
            name="Rows lock",
            access_role="manage",
            capabilities={Capability.CHANGES_PREPARE, Capability.ROWS_UPDATE, Capability.RUNS_EXECUTE},
        )
        service = ChangeService(sessions, {"row": RowAdapter(SimpleNamespace(secrets=secrets))})
        intent = {"action": "update", "row_id": row_id, "values": {"library_keys": ["1", "2"]}}

        change = service.prepare(principal, "row", intent)
        service.approve(change["change_id"], owner_account_id=42)
        service.apply(principal, change["change_id"], "widen")

        assert len(reads) == 2
        with sessions() as session:
            assert session.get(Collection, row_id).library_keys == ["1", "2"]


def test_renaming_an_active_paid_row_needs_no_new_approval(recurring_row):
    session, row, adapter, _store = recurring_row
    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": {"name": "Evening picks"}})
    assert not plan.requirements.requires_approval
    assert "ai.generate" not in plan.requirements.capabilities


def test_a_row_field_nobody_has_classified_is_taken_to_change_what_is_built():
    assert _affects_recurrence({"a_field_added_later"})
    assert not _affects_recurrence(set(_COSMETIC_FIELDS))
    assert set(CollectionIn.model_fields) >= _COSMETIC_FIELDS


def _saved_theme_row(session, **values):
    from shortlist.server.db.models import Theme

    theme = Theme(slug="saved", name="Saved", picks=[{"tmdb_id": 12, "media": "movie", "title": "Title"}])
    session.add(theme)
    session.commit()
    return {
        "action": "create",
        "template_id": "describe-a-row",
        "values": {"name": "Saved list", "theme_id": theme.id, "theme_mode": "fixed", **values},
    }


def test_a_paused_fixed_list_row_on_a_saved_theme_asks_for_no_ai_permission(recurring_row):
    session, _row, adapter, _store = recurring_row
    intent = _saved_theme_row(session, ai_paused=True, candidate_sources=["tmdb_similar"])

    plan = adapter.prepare(session, intent)

    assert "ai.generate" not in plan.requirements.capabilities
    assert not plan.requirements.requires_approval


@pytest.mark.parametrize(
    "values",
    [
        {"ai_paused": False, "candidate_sources": ["tmdb_similar"]},
        {"ai_paused": True, "candidate_sources": ["llm_web"]},
        {"ai_paused": True, "candidate_sources": ["tmdb_similar"], "poster": {"mode": "ai"}},
    ],
    ids=["unpaused theme", "AI web search", "AI poster"],
)
def test_a_new_row_that_uses_ai_asks_for_the_ai_permission(recurring_row, values):
    session, _row, adapter, _store = recurring_row

    plan = adapter.prepare(session, _saved_theme_row(session, **values))

    assert "ai.generate" in plan.requirements.capabilities
    assert plan.requirements.requires_approval


@pytest.mark.parametrize("change", [{"enabled": True, "ai_paused": False}, {"enabled": True}])
def test_switching_on_or_unpausing_a_saved_list_row_asks_again(recurring_row, change):
    session, row, adapter, _store = recurring_row
    intent = _saved_theme_row(session)
    row.theme_id, row.candidate_sources = intent["values"]["theme_id"], ["tmdb_similar"]
    row.enabled, row.ai_paused = False, "ai_paused" in change
    session.commit()

    plan = adapter.prepare(session, {"action": "update", "row_id": row.id, "values": change})

    assert "ai.generate" in plan.requirements.capabilities
