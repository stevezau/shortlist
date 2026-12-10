# ruff: noqa: F811
"""Real owner routes and server acquisition guards share the same durable claims."""

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from shortlist.engine.models import MediaType, MissingTitle, RequestConfig
from shortlist.server.assistant.operation_models import AssistantRequestDispatch
from shortlist.server.db.models import RequestCandidate
from shortlist.server.services.request_actions import AutomaticRequestGuard, acquisition_review_token
from tests.integration.test_requests_api import _RADARR, FakeArr, _fake_requests_ctx, client  # noqa: F401

pytestmark = pytest.mark.integration


def _assert_skipped_claimed(response) -> None:
    assert response.status_code == 200
    body = response.json()
    assert body["sent"] == 0 and [o["status"] for o in body["outcomes"]] == ["skipped_claimed"]


def test_owner_send_has_claim_before_vendor_and_blocks_automatic(client, monkeypatch):
    cfg = RequestConfig(enabled=True, radarr=_RADARR)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
    calls = []

    class GuardedArr(FakeArr):
        def add_movie(self, tmdb_id, **kwargs):
            with client.app.state.sessions() as session:
                claim = session.scalars(select(AssistantRequestDispatch)).one()
                assert claim.origin == "manual" and claim.status == "external_started"
            title = MissingTitle(
                tmdb_id=tmdb_id, media_type=MediaType.MOVIE, title="Wanted Film", year=2024, rating=8, vote_count=1000
            )
            with AutomaticRequestGuard(client.app.state.sessions)("other", title, cfg) as record:
                assert record is None
            calls.append(tmdb_id)
            return super().add_movie(tmdb_id, **kwargs)

    monkeypatch.setattr("shortlist.engine.requests.RadarrClient", lambda *args, **kwargs: GuardedArr())
    response = client.post("/api/requests/send", json={"ids": [1]})
    assert response.status_code == 200 and response.json()["sent"] == 1
    assert calls == [10]
    with client.app.state.sessions() as session:
        assert session.scalars(select(AssistantRequestDispatch)).one().status == "succeeded"


def test_automatic_checkpoint_blocks_owner_send(client, monkeypatch):
    cfg = RequestConfig(enabled=True, radarr=_RADARR)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
    monkeypatch.setattr(
        "shortlist.engine.requests.RadarrClient", lambda *a, **k: pytest.fail("duplicate client constructed")
    )
    title = MissingTitle(
        tmdb_id=10, media_type=MediaType.MOVIE, title="Wanted Film", year=2024, rating=8, vote_count=1000
    )
    with AutomaticRequestGuard(client.app.state.sessions)("movies", title, cfg) as record:
        _assert_skipped_claimed(client.post("/api/requests/send", json={"ids": [1]}))
        record(SimpleNamespace(status="requested", detail="accepted", arr_slug=None))


def test_owner_unknown_outcome_cannot_be_sent_again(client, monkeypatch):
    cfg = RequestConfig(enabled=True, radarr=_RADARR)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
    calls = []

    class UncertainArr(FakeArr):
        def add_movie(self, tmdb_id, **kwargs):
            calls.append(tmdb_id)
            raise TimeoutError("unknown vendor acceptance")

    monkeypatch.setattr("shortlist.engine.requests.RadarrClient", lambda *args, **kwargs: UncertainArr())
    assert client.post("/api/requests/send", json={"ids": [1]}).json()["sent"] == 0
    _assert_skipped_claimed(client.post("/api/requests/send", json={"ids": [1]}))
    assert calls == [10]
    with client.app.state.sessions() as session:
        assert session.scalars(select(AssistantRequestDispatch)).one().status == "outcome_unknown"


def test_send_skips_a_claimed_title_and_sends_the_rest(client, monkeypatch):
    with client.app.state.sessions() as session:
        session.add(RequestCandidate(id=4, tmdb_id=40, media_type="movie", title="Other Film", rating=7.0))
        session.commit()
    _seed_claim(client, "outcome_unknown", tmdb_id=10, candidate_id=1)
    cfg = RequestConfig(enabled=True, radarr=_RADARR)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
    fake = FakeArr()
    monkeypatch.setattr("shortlist.engine.requests.RadarrClient", lambda *args, **kwargs: fake)

    response = client.post("/api/requests/send", json={"ids": [1, 4]})

    assert response.status_code == 200
    body = response.json()
    assert body["sent"] == 1 and fake.movie_calls == [(40, False)]
    by_id = {o["id"]: o for o in body["outcomes"]}
    assert by_id[4]["status"] == "requested"
    assert by_id[1]["status"] == "skipped_claimed" and "Allow retry" in by_id[1]["detail"]
    with client.app.state.sessions() as session:
        assert session.get(RequestCandidate, 1).status == "pending"
        assert session.get(RequestCandidate, 4).status == "sent"


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("outcome_unknown", "Allow retry"),
        ("succeeded", "already sent"),
        ("reserved", "still running"),
        ("external_started", "still running"),
    ],
)
def test_skipped_claimed_detail_follows_the_claim_status(client, monkeypatch, status, expected):
    _seed_claim(client, status, tmdb_id=10, candidate_id=1)
    cfg = RequestConfig(enabled=True, radarr=_RADARR)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
    monkeypatch.setattr(
        "shortlist.engine.requests.RadarrClient", lambda *a, **k: pytest.fail("a claimed title was dispatched")
    )
    outcome = client.post("/api/requests/send", json={"ids": [1]}).json()["outcomes"][0]
    assert outcome["status"] == "skipped_claimed" and expected in outcome["detail"]
    assert ("Allow retry" in outcome["detail"]) == (status == "outcome_unknown")


def test_send_of_only_claimed_titles_reports_them_all_skipped(client, monkeypatch):
    _seed_claim(client, "reserved", tmdb_id=10, candidate_id=1)
    cfg = RequestConfig(enabled=True, radarr=_RADARR)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
    monkeypatch.setattr(
        "shortlist.engine.requests.RadarrClient", lambda *a, **k: pytest.fail("a claimed title was dispatched")
    )
    body = client.post("/api/requests/send", json={"ids": [1]}).json()
    assert body["sent"] == 0 and [o["status"] for o in body["outcomes"]] == ["skipped_claimed"]


def test_owner_recovery_requires_exact_review_and_releases_only_terminal_claim(client):
    with client.app.state.sessions() as session:
        claim = AssistantRequestDispatch(
            origin="manual",
            candidate_id=1,
            destination="http://radarr",
            status="outcome_unknown",
            request_body={"title": {"tmdb_id": 10, "media_type": "movie", "title": "Wanted Film"}},
        )
        session.add(claim)
        session.commit()
    listed = client.get("/api/requests/acquisition-claims").json()["items"][0]
    endpoint = f"/api/requests/acquisition-claims/{listed['id']}/release"
    body = {"review_token": listed["review_token"], "expected_status": "outcome_unknown", "checked_destination": True}
    assert client.post(endpoint, json={**body, "checked_destination": False}).status_code == 422
    assert client.post(endpoint, json={**body, "review_token": "0" * 64}).status_code == 409
    assert client.post(endpoint, json=body).json()["status"] == "released"
    assert client.post(endpoint, json=body).status_code == 409
    assert client.get("/api/requests/acquisition-claims").json()["items"] == []


def _seed_claim(client, status: str, tmdb_id: int = 10, candidate_id: int = 1) -> dict:
    with client.app.state.sessions() as session:
        claim = AssistantRequestDispatch(
            origin="manual",
            candidate_id=candidate_id,
            destination="http://radarr",
            status=status,
            request_body={"title": {"tmdb_id": tmdb_id, "media_type": "movie", "title": f"Film {tmdb_id}"}},
        )
        session.add(claim)
        session.commit()
        return {"id": claim.id, "review_token": acquisition_review_token(claim)}


def _release_body(claim: dict, expected_status: str = "outcome_unknown") -> dict:
    return {"review_token": claim["review_token"], "expected_status": expected_status, "checked_destination": True}


def test_owner_recovery_rejects_bearer_auth(client):
    claim = _seed_claim(client, "outcome_unknown")
    client.headers["Authorization"] = "Bearer any-token"
    assert client.get("/api/requests/acquisition-claims").status_code in {401, 403}
    endpoint = f"/api/requests/acquisition-claims/{claim['id']}/release"
    assert client.post(endpoint, json=_release_body(claim)).status_code in {401, 403}


def test_release_refuses_a_claim_that_is_not_in_the_expected_status(client):
    claim = _seed_claim(client, "external_started")
    endpoint = f"/api/requests/acquisition-claims/{claim['id']}/release"
    assert client.post(endpoint, json=_release_body(claim)).status_code == 409


def test_only_uncertain_claims_are_listed(client):
    """Claims that are in flight, finished, refused or released need nothing from the owner."""
    for tmdb_id, status in enumerate(("reserved", "external_started", "succeeded", "refused", "released"), start=20):
        _seed_claim(client, status, tmdb_id=tmdb_id, candidate_id=tmdb_id)
    unknown = _seed_claim(client, "outcome_unknown", tmdb_id=30, candidate_id=30)

    items = client.get("/api/requests/acquisition-claims").json()["items"]

    assert [item["id"] for item in items] == [unknown["id"]]
    assert items[0]["status"] == "outcome_unknown"


def test_a_succeeded_claim_is_not_listed_and_still_blocks_a_second_send(client, monkeypatch):
    cfg = RequestConfig(enabled=True, radarr=_RADARR)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
    monkeypatch.setattr(
        "shortlist.engine.requests.RadarrClient", lambda *a, **k: pytest.fail("duplicate client constructed")
    )
    with client.app.state.sessions() as session:
        session.add(
            AssistantRequestDispatch(
                origin="manual",
                candidate_id=1,
                destination="http://radarr",
                status="succeeded",
                request_body={"title": {"tmdb_id": 10, "media_type": "movie", "title": "Wanted Film"}},
            )
        )
        session.commit()

    assert client.get("/api/requests/acquisition-claims").json()["items"] == []
    _assert_skipped_claimed(client.post("/api/requests/send", json={"ids": [1]}))


def _mark_sent(client, candidate_id: int = 1) -> None:
    with client.app.state.sessions() as session:
        row = session.get(RequestCandidate, candidate_id)
        row.status = "sent"
        row.hidden = True
        session.commit()


def _candidate(client, candidate_id: int = 1) -> tuple[str, bool]:
    with client.app.state.sessions() as session:
        row = session.get(RequestCandidate, candidate_id)
        return row.status, row.hidden


def _claim_status(client, claim_id: int) -> str:
    with client.app.state.sessions() as session:
        return session.get(AssistantRequestDispatch, claim_id).status


def test_request_again_releases_succeeded_claim_and_requeues(client):
    _mark_sent(client)
    claim = _seed_claim(client, "succeeded")

    response = client.post("/api/requests/1/request-again")

    assert response.status_code == 200
    assert _claim_status(client, claim["id"]) == "released"
    assert _candidate(client) == ("pending", False)
    with client.app.state.sessions() as session:
        result = session.get(AssistantRequestDispatch, claim["id"]).result
    assert result["released_by_owner"] and result["released_at"]


def test_request_again_matches_a_claim_by_title_when_the_candidate_id_differs(client):
    _mark_sent(client)
    claim = _seed_claim(client, "succeeded", tmdb_id=10, candidate_id=999)

    assert client.post("/api/requests/1/request-again").status_code == 200
    assert _claim_status(client, claim["id"]) == "released"


def test_request_again_for_a_sent_title_with_no_claim_just_requeues(client):
    _mark_sent(client)

    assert client.post("/api/requests/1/request-again").status_code == 200
    assert _candidate(client) == ("pending", False)


@pytest.mark.parametrize("status", ["reserved", "external_started", "outcome_unknown"])
def test_request_again_refuses_unconfirmed_claim(client, status):
    _mark_sent(client)
    unconfirmed = _seed_claim(client, status)
    succeeded = _seed_claim(client, "succeeded")

    response = client.post("/api/requests/1/request-again")

    assert response.status_code == 409
    assert _claim_status(client, unconfirmed["id"]) == status
    assert _claim_status(client, succeeded["id"]) == "succeeded"  # nothing is half released
    assert _candidate(client) == ("sent", True)


def test_request_again_refuses_pending_candidate(client):
    assert client.post("/api/requests/1/request-again").status_code == 409


def test_request_again_refuses_a_rejected_candidate(client):
    with client.app.state.sessions() as session:
        session.get(RequestCandidate, 1).status = "rejected"
        session.commit()

    assert client.post("/api/requests/1/request-again").status_code == 409
    assert _candidate(client)[0] == "rejected"


def test_request_again_for_a_missing_candidate_is_404(client):
    assert client.post("/api/requests/999/request-again").status_code == 404


def test_request_again_needs_owner_browser_and_csrf(client):
    _mark_sent(client)
    claim = _seed_claim(client, "succeeded")
    csrf = client.headers.pop("x-shortlist-csrf")
    assert client.post("/api/requests/1/request-again").status_code == 403
    client.headers["x-shortlist-csrf"] = csrf
    client.headers["Authorization"] = "Bearer any-token"
    assert client.post("/api/requests/1/request-again").status_code in {401, 403}
    del client.headers["Authorization"]
    client.cookies.clear()
    assert client.post("/api/requests/1/request-again").status_code == 401

    assert _claim_status(client, claim["id"]) == "succeeded"
    assert _candidate(client) == ("sent", True)


def test_request_again_logs_an_event(client):
    from shortlist.server.db.models import Event

    _mark_sent(client)
    claim = _seed_claim(client, "succeeded")

    client.post("/api/requests/1/request-again")

    with client.app.state.sessions() as session:
        event = session.scalars(select(Event).where(Event.scope == "requests.request_again")).one()
    assert event.level == "warning"
    assert event.message["candidate_id"] == 1
    assert event.message["claim_ids"] == [claim["id"]]
    assert event.message["tmdb_id"] == 10 and event.message["media_type"] == "movie"
    assert isinstance(event.message["owner_account_id"], int)


def test_resend_after_request_again_is_accepted(client, monkeypatch):
    cfg = RequestConfig(enabled=True, radarr=_RADARR)
    monkeypatch.setattr(client.app.state.run_service, "build_requests_context", lambda: _fake_requests_ctx(cfg))
    monkeypatch.setattr("shortlist.engine.requests.RadarrClient", lambda *args, **kwargs: FakeArr())
    _mark_sent(client)
    _seed_claim(client, "succeeded")
    assert client.post("/api/requests/send", json={"ids": [1]}).json().get("sent", 0) == 0  # sent: not accepted

    assert client.post("/api/requests/1/request-again").status_code == 200
    response = client.post("/api/requests/send", json={"ids": [1]})

    assert response.status_code == 200 and response.json()["sent"] == 1
    assert _candidate(client)[0] == "sent"
