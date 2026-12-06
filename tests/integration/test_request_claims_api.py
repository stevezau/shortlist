# ruff: noqa: F811
"""Real owner routes and server acquisition guards share the same durable claims."""

from types import SimpleNamespace

import pytest
from sqlalchemy import select

from shortlist.engine.models import MediaType, MissingTitle, RequestConfig
from shortlist.server.assistant.operation_models import AssistantRequestDispatch
from shortlist.server.services.request_actions import AutomaticRequestGuard, acquisition_review_token
from tests.integration.test_requests_api import _RADARR, FakeArr, _fake_requests_ctx, client  # noqa: F401

pytestmark = pytest.mark.integration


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
        assert client.post("/api/requests/send", json={"ids": [1]}).status_code == 409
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
    assert client.post("/api/requests/send", json={"ids": [1]}).status_code == 409
    assert calls == [10]
    with client.app.state.sessions() as session:
        assert session.scalars(select(AssistantRequestDispatch)).one().status == "outcome_unknown"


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
    assert client.post("/api/requests/send", json={"ids": [1]}).status_code == 409
