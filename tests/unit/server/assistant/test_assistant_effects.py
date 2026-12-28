"""The assistant's declared effects and runtime configuration."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from shortlist.engine.curator import make_curator
from shortlist.engine.models import RowSpec
from shortlist.server.assistant import run_effects
from shortlist.server.assistant.changes import convergence_effect
from shortlist.server.assistant.policy import ChangeError
from shortlist.server.assistant.run_effects import paid_effect_contract
from shortlist.server.assistant.runtime import settings_from_environment
from shortlist.server.assistant_auth.destinations import provider_destination
from shortlist.server.db.models import Collection, Job
from shortlist.server.services import jobs
from shortlist.server.services.convergence import (
    nickname_rename_step,
    poster_reset_step,
    privacy_sync_step,
    queue_convergence_in_session,
    row_rename_step,
    validate_convergence_steps,
    visibility_step,
)
from shortlist.server.services.people import user_sync
from shortlist.server.services.rows import collection_reconcile
from shortlist.server.services.runs.context_builder import curator_kwargs


def _contract(settings: dict):
    row = RowSpec(slug="r", name_template="", size=10, candidate_sources=["llm_web"])
    config = SimpleNamespace(
        rows=[row], should_build=lambda _row: True, candidate_sources=["llm_web"], dry_run=True, requests=None
    )
    store = SimpleNamespace(get=settings.get)
    return paid_effect_contract(config, store, config_hash=lambda _cfg: "hash")


@pytest.mark.parametrize("kind", [{"shared": True}, {"watchlist_row": True}, {"requests_row": True}])
def test_a_row_that_never_looks_for_titles_needs_no_ai_and_asks_for_nothing(kind):
    row = RowSpec(slug="r", name_template="", size=10, **kind)
    requests = SimpleNamespace(enabled=True)
    config = SimpleNamespace(
        rows=[row],
        should_build=lambda _row: True,
        candidate_sources=["llm_web", "ai_similar"],
        dry_run=False,
        requests=requests,
    )

    contract = paid_effect_contract(config, SimpleNamespace(get=_OPENAI.get), config_hash=lambda _cfg: "hash")

    assert (contract["providers"], contract["acquisitions"], contract["queue_requests"]) == ([], [], False)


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


@pytest.mark.parametrize("provider", ["anthropic", "openai", "google"])
@pytest.mark.parametrize("chosen", [{}, {"curator.model": "main"}, {"curator.agent_model": "agent"}])
def test_an_agent_rows_declared_model_is_the_one_its_client_asks(provider, chosen):
    settings = {"curator.provider": provider, "curator.api_key": "key", "llm_web.search_provider": "keenable", **chosen}
    row = RowSpec(slug="r", name_template="", size=10, agent="everyone", agent_tools=("web",))
    config = SimpleNamespace(
        rows=[row], should_build=lambda _row: True, candidate_sources=[], dry_run=True, requests=None
    )

    out = paid_effect_contract(config, SimpleNamespace(get=settings.get), config_hash=lambda _cfg: "hash")

    turn, search = out["providers"]
    assert (turn["kind"], search["kind"]) == ("agent_turn", "external_search")
    assert turn["model"] == make_curator(provider, **curator_kwargs(settings.get, agent=True))._model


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


def _plex_titles(monkeypatch, *, title: str) -> tuple[list[str], list[tuple[str, str]]]:
    """A stub Plex holding the row under one title, which a rename changes only when it asked for that title."""
    titles, asked = [title], []

    async def rename(state, **payload):
        asked.append((payload["old_template"], payload["new_template"]))
        if titles[0] == payload["old_template"]:
            titles[0] = payload["new_template"]
        return collection_reconcile.RenameResult([])

    monkeypatch.setattr(collection_reconcile, "run_row_rename_from_plex", rename)
    return titles, asked


def _renames(app_sessions, *renames: tuple[str, str], name_now: str | None) -> list[tuple[int, dict]]:
    """One queued job per rename of the row "quiet", which is now called `name_now`; None means it was deleted."""
    if name_now is not None:
        with app_sessions() as session:
            session.add(Collection(slug="quiet", name=name_now, name_template=name_now))
            session.commit()
    return [
        _queued_convergence(
            app_sessions,
            [
                row_rename_step(
                    "quiet", build="per_person", new_template=new, old_template=old, scope="collection.rename"
                )
            ],
        )
        for old, new in renames
    ]


def test_two_renames_queued_together_end_at_the_last_name(monkeypatch, app_sessions):
    titles, asked = _plex_titles(monkeypatch, title="Gems")

    for job_id, payload in _renames(app_sessions, ("Gems", "Jewels"), ("Jewels", "Treasures"), name_now="Treasures"):
        _converge(app_sessions, job_id, payload)

    assert titles == ["Treasures"]
    assert asked == [("Gems", "Treasures"), ("Jewels", "Treasures")]


def test_an_older_rename_retried_after_a_later_one_does_not_bring_back_its_name(monkeypatch, app_sessions):
    titles, _asked = _plex_titles(monkeypatch, title="Gems")
    older, later = _renames(app_sessions, ("Gems", "Jewels"), ("Jewels", "Treasures"), name_now="Treasures")

    _converge(app_sessions, *later)
    _converge(app_sessions, *older)

    assert titles == ["Treasures"]


def test_a_rename_of_a_deleted_row_leaves_plex_alone(monkeypatch, app_sessions):
    _titles, asked = _plex_titles(monkeypatch, title="Gems")
    [job] = _renames(app_sessions, ("Gems", "Jewels"), name_now=None)

    assert _converge(app_sessions, *job)["completed_steps"] == 1
    assert asked == []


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
