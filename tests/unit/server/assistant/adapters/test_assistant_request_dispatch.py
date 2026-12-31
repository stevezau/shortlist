"""Acquisition claims belong to the apply transaction and uncertain sends are never repeated."""

import pytest
from sqlalchemy import select

from shortlist.server.assistant.adapters import request as request_adapter
from shortlist.server.assistant.adapters.request import dispatch_assistant_requests
from shortlist.server.db.assistant_models import AssistantOperation, AssistantRequestDispatch
from shortlist.server.db.models import Collection, Event, Job, RequestCandidate, Server
from shortlist.server.services.requests.actions import recently_refused_requests
from shortlist.server.settings_store import SettingsStore
from tests.unit.engine.requests.requests_support import FakeArr, FakeTmdb, request_outcome
from tests.unit.server.assistant.assistant_fixtures import candidate


def prepare_send(env):
    return env.service.prepare(env.principal, "requests", {"action": "send", "candidate_ids": [1]})


def apply_send(env):
    plan = prepare_send(env)
    receipt = env.service.apply(env.principal, plan["change_id"], "send-once")
    with env.state.sessions() as session:
        job = session.scalars(select(Job).where(Job.operation_id == receipt["operation_id"])).one()
        return plan, receipt, job.id, job.payload


def dispatch(env, job_id, payload):
    import asyncio

    return asyncio.run(dispatch_assistant_requests(env.state, payload, job_id=job_id))


@pytest.mark.parametrize("action", ["reject", "restore", "archive", "delete"])
def test_local_request_decisions_resolve_the_candidate_row_and_people(request_env, action):
    env = request_env
    with env.state.sessions() as session:
        plan = env.adapter.prepare(session, {"action": action, "candidate_ids": [1]})
        assert plan.requirements.row_ids == (1,)
        assert plan.requirements.person_ids == (1,)
        assert plan.requirements.library_keys == ("1",)
        assert not session.new and not session.dirty
    # Exercise current DB authority, not the context the token was resolved with.
    from shortlist.server.assistant.changes import ChangeError
    from shortlist.server.assistant_auth.models import AssistantGrant

    with env.state.sessions() as session:
        session.get(AssistantGrant, env.principal.grant_id).access_role = "view"
        session.commit()
    with pytest.raises(ChangeError, match="Manage Shortlist"):
        env.service.prepare(env.principal, "requests", {"action": action, "candidate_ids": [1]})


def test_apply_globally_claims_candidate_with_operation_and_job(request_env):
    env = request_env
    plan, receipt, _job_id, payload = apply_send(env)
    with env.state.sessions() as session:
        claim = session.scalars(select(AssistantRequestDispatch)).one()
        assert claim.operation_id == receipt["operation_id"]
        assert claim.candidate_id == 1 and claim.status == "reserved"
        assert "private-request-key" not in str(claim.request_body)
    assert env.service.apply(env.principal, plan["change_id"], "same-plan-another-key") == receipt
    assert "private-request-key" not in str(payload)
    with pytest.raises(ValueError, match="already has a reserved"):
        prepare_send(env)


@pytest.mark.parametrize("stage", ["reserved", "external_started", "outcome_unknown", "succeeded"])
def test_a_new_plan_cannot_send_a_candidate_with_an_existing_claim(request_env, stage):
    env = request_env
    _plan, _receipt, _job_id, _payload = apply_send(env)
    with env.state.sessions() as session:
        session.scalars(select(AssistantRequestDispatch)).one().status = stage
        session.commit()
    with pytest.raises(ValueError, match="already has a reserved"):
        prepare_send(env)


def test_claim_and_configuration_roll_back_if_enqueue_fails(request_env, monkeypatch):
    env = request_env
    plan = prepare_send(env)

    def fail_enqueue(*args, **kwargs):
        raise RuntimeError("injected outbox failure")

    monkeypatch.setattr("shortlist.server.services.jobs.enqueue_in_session", fail_enqueue)
    with pytest.raises(RuntimeError, match="outbox"):
        env.service.apply(env.principal, plan["change_id"], "outbox-failure")
    with env.state.sessions() as session:
        assert list(session.scalars(select(AssistantRequestDispatch))) == []
        assert list(session.scalars(select(AssistantOperation))) == []
        assert list(session.scalars(select(Job))) == []
        assert session.get(RequestCandidate, 1).status == "pending"


@pytest.mark.parametrize(
    "change", ["revoked", "owner", "token_scope", "target_url", "target_key", "safe_mode", "candidate", "row_target"]
)
def test_dispatch_rechecks_identity_scope_and_frozen_credentials_before_io(request_env, monkeypatch, change):
    from datetime import UTC, datetime

    from shortlist.server.assistant_auth.models import AssistantGrant

    env = request_env
    _plan, receipt, job_id, payload = apply_send(env)
    with env.state.sessions() as session:
        if change == "revoked":
            session.get(AssistantGrant, env.principal.grant_id).revoked_at = datetime.now(UTC)
        elif change == "owner":
            session.scalars(select(Server)).one().owner_account_id = 99
        elif change == "token_scope":
            operation = session.get(AssistantOperation, receipt["operation_id"])
            operation.result = {**operation.result, "_effective_capabilities": ["changes.prepare", "requests.read"]}
        elif change == "safe_mode":
            monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")
        elif change == "candidate":
            session.get(RequestCandidate, 1).rating = 2.0
        elif change == "row_target":
            session.get(Collection, 1).req_radarr_root_folder = "/elsewhere"
        else:
            key = "requests.radarr.url" if change == "target_url" else "requests.radarr.apikey"
            SettingsStore(session, env.state.secrets).set_in_transaction(
                key, "http://changed.test" if change == "target_url" else "changed-key"
            )
        session.commit()
    calls = []
    monkeypatch.setattr("shortlist.server.assistant.adapters.request._send_once", lambda *args: calls.append(args))
    dispatch(env, job_id, payload)
    assert calls == []
    with env.state.sessions() as session:
        claim = session.scalars(select(AssistantRequestDispatch)).one()
        assert claim.status == "refused"


def test_unknown_external_outcome_is_not_replayed_or_replanned(request_env, monkeypatch):
    env = request_env
    _plan, receipt, job_id, payload = apply_send(env)
    calls = []

    def uncertain(cfg, tmdb, entry, batch=None):
        calls.append(entry)
        assert entry["candidate_id"] == 1
        assert entry["title"]["tmdb_id"] == 101
        assert cfg.radarr.url == "http://radarr.test"
        assert cfg.radarr.api_key == "private-request-key"
        raise TimeoutError("vendor may have accepted the request")

    monkeypatch.setattr("shortlist.server.assistant.adapters.request._send_once", uncertain)
    dispatch(env, job_id, payload)
    dispatch(env, job_id, payload)
    assert len(calls) == 1
    with env.state.sessions() as session:
        assert session.scalars(select(AssistantRequestDispatch)).one().status == "outcome_unknown"
    assert env.service.get_operation(env.principal, receipt["operation_id"])["status"] == "outcome_unknown"
    with pytest.raises(ValueError, match="already has a reserved"):
        prepare_send(env)


def test_archiving_and_recreating_candidate_cannot_bypass_unknown_claim(request_env, monkeypatch):
    env = request_env
    _plan, _receipt, job_id, payload = apply_send(env)

    def uncertain(*args):
        raise TimeoutError("unknown acceptance")

    monkeypatch.setattr("shortlist.server.assistant.adapters.request._send_once", uncertain)
    dispatch(env, job_id, payload)
    with env.state.sessions() as session:
        old = session.get(RequestCandidate, 1)
        tmdb_id, media_type = old.tmdb_id, old.media_type
        session.delete(old)
        session.flush()
        replacement = candidate(2)
        replacement.tmdb_id, replacement.media_type, replacement.row_slug = tmdb_id, media_type, "movies"
        session.add(replacement)
        session.commit()
    with pytest.raises(ValueError, match="already has a reserved"):
        env.service.prepare(env.principal, "requests", {"action": "send", "candidate_ids": [2]})


def test_disabling_assistant_stops_reserved_outbound_work(request_env, monkeypatch):
    env = request_env
    _plan, _receipt, job_id, payload = apply_send(env)
    env.state.assistant_auth = None
    monkeypatch.setattr(
        "shortlist.server.assistant.adapters.request._send_once", lambda *args: pytest.fail("disabled send")
    )
    dispatch(env, job_id, payload)
    with env.state.sessions() as session:
        assert session.scalars(select(AssistantRequestDispatch)).one().status == "refused"


def _send_to_fake_radarr(env, monkeypatch, candidate_ids, **radarr):
    """Apply and dispatch a send with the engine's real send path, stubbing only Radarr and TMDB."""
    fake = FakeArr(**radarr)
    monkeypatch.setattr("shortlist.engine.requests.missing.RadarrClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr("shortlist.engine.clients.tmdb.TmdbClient", lambda *args, **kwargs: FakeTmdb())
    with env.state.sessions() as session:
        for candidate_id in candidate_ids[1:]:
            extra = candidate(candidate_id)
            extra.row_slug = "movies"
            session.add(extra)
        session.commit()
    plan = env.service.prepare(env.principal, "requests", {"action": "send", "candidate_ids": candidate_ids})
    receipt = env.service.apply(env.principal, plan["change_id"], "send")
    with env.state.sessions() as session:
        job = session.scalars(select(Job).where(Job.operation_id == receipt["operation_id"])).one()
        job_id, payload = job.id, job.payload
    dispatch(env, job_id, payload)
    return fake, receipt["operation_id"]


@pytest.mark.parametrize(
    ("candidate_ids", "present", "claims", "candidates", "operation_status"),
    [
        ([1], set(), ["succeeded"], ["sent"], "completed"),
        ([1], {101}, ["refused"], ["pending"], "failed"),
        ([1, 2], {102}, ["succeeded", "refused"], ["sent", "pending"], "failed"),
    ],
    ids=["accepted", "skipped", "mixed"],
)
def test_a_send_records_each_titles_outcome(
    request_env, monkeypatch, candidate_ids, present, claims, candidates, operation_status
):
    env = request_env

    fake, operation_id = _send_to_fake_radarr(env, monkeypatch, candidate_ids, skip_present=present)

    assert [call[0] for call in fake.movie_calls] == [100 + n for n in candidate_ids]
    with env.state.sessions() as session:
        stored = list(session.scalars(select(AssistantRequestDispatch).order_by(AssistantRequestDispatch.candidate_id)))
        assert [claim.status for claim in stored] == claims
        assert [session.get(RequestCandidate, n).status for n in candidate_ids] == candidates
        operation = session.get(AssistantOperation, operation_id)
        assert operation.status == operation_status
        assert operation.result["request_outcomes"] == [
            {"candidate_id": n, "status": status} for n, status in zip(candidate_ids, claims, strict=True)
        ]
        events = session.scalars(select(Event).where(Event.scope == "assistant.requests.send").order_by(Event.id))
        assert [event.message["status"] for event in events] == claims


def test_a_sent_titles_stand_in_clip_goes_and_overseerr_is_put_right_first(request_env, monkeypatch):
    done = []
    monkeypatch.setattr(request_adapter.overseerr, "put_right", lambda _state, only: done.append(("right", set(only))))
    monkeypatch.setattr(request_adapter.overseerr, "drop_clips", lambda _state, asked: done.append(("drop", asked)))

    _send_to_fake_radarr(request_env, monkeypatch, [1, 2], skip_present={102})

    assert done == [("right", {("movie", 101), ("movie", 102)}), ("drop", [("movie", 101)])]


def test_a_sent_title_keeps_its_arr_link(request_env, monkeypatch):
    _send_to_fake_radarr(request_env, monkeypatch, [1])

    with request_env.state.sessions() as session:
        assert session.get(RequestCandidate, 1).arr_slug == "movie-101"


def test_a_lasting_refusal_is_held_for_the_week_with_its_real_reason(request_env, monkeypatch):
    reason = "Radarr could not find this title"
    monkeypatch.setattr(FakeArr, "add_movie", lambda self, tmdb_id, **kwargs: ("skipped_not_found", reason, None))

    _send_to_fake_radarr(request_env, monkeypatch, [1])

    with request_env.state.sessions() as session:
        assert session.get(RequestCandidate, 1).detail == reason
        assert recently_refused_requests(session)[(101, "movie")].detail == reason


def test_a_job_that_fails_between_titles_frees_the_ones_it_never_reached(request_env, monkeypatch):
    env = request_env
    with env.state.sessions() as session:
        for candidate_id in (2, 3):
            extra = candidate(candidate_id)
            extra.row_slug = "movies"
            session.add(extra)
        session.commit()
    plan = env.service.prepare(env.principal, "requests", {"action": "send", "candidate_ids": [1, 2, 3]})
    receipt = env.service.apply(env.principal, plan["change_id"], "send")
    with env.state.sessions() as session:
        job = session.scalars(select(Job).where(Job.operation_id == receipt["operation_id"])).one()
        job_id, payload = job.id, job.payload
    begin = request_adapter._begin_dispatch

    def locked_on_the_second(state, job_id, entry, planned_settings):
        if entry["candidate_id"] == 2:
            raise RuntimeError("database is locked")
        return begin(state, job_id, entry, planned_settings)

    monkeypatch.setattr(request_adapter, "_begin_dispatch", locked_on_the_second)
    monkeypatch.setattr(
        request_adapter,
        "_send_once",
        lambda *args: request_outcome("requested", "accepted"),
    )

    with pytest.raises(RuntimeError, match="locked"):
        dispatch(env, job_id, payload)

    with env.state.sessions() as session:
        claims = session.scalars(select(AssistantRequestDispatch).order_by(AssistantRequestDispatch.candidate_id))
        assert [claim.status for claim in claims] == ["succeeded", "refused", "refused"]
