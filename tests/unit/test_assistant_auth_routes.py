"""Browser-facing assistant auth route behavior."""

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from urllib.parse import urljoin

import pytest
from authlib.oauth2.rfc6749 import InvalidRequestError
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker
from starlette.requests import Request

from shortlist.server.assistant.routes import approve_change
from shortlist.server.assistant_auth.authlib_adapter import PreparedOAuthRequest
from shortlist.server.assistant_auth.credentials import CredentialHasher
from shortlist.server.assistant_auth.models import AssistantGrant, AssistantOAuthToken
from shortlist.server.assistant_auth.repository import AssistantAuthRepository
from shortlist.server.assistant_auth.routes import ConstraintsIn, ConstraintsPatchIn, create_oauth_router
from shortlist.server.assistant_auth.types import ASSISTANT_CAPABILITIES


@pytest.fixture
def oauth_registration_client(app_sessions) -> Iterator[tuple[TestClient, AssistantAuthRepository, sessionmaker]]:
    """Build the real registration router against a disposable repository."""
    repository = AssistantAuthRepository(app_sessions, CredentialHasher(b"r" * 32))
    app = FastAPI()
    app.include_router(create_oauth_router(repository=repository))
    with TestClient(app) as client:
        yield client, repository, app_sessions


def _registration_payload(**metadata: object) -> dict[str, object]:
    return {
        "client_name": "Codex",
        "redirect_uris": ["http://127.0.0.1:43219/callback/test"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        **metadata,
    }


@pytest.mark.parametrize("model", [ConstraintsIn, ConstraintsPatchIn])
@pytest.mark.parametrize("field", ["person_ids", "include_future_people", "access_version"])
def test_public_grant_constraints_reject_private_people_compatibility_fields(model, field: str) -> None:
    with pytest.raises(ValueError, match="Extra inputs are not permitted"):
        model.model_validate({field: [] if field == "person_ids" else True})


def test_owner_create_constraint_defaults_distinguish_empty_and_selected_resources() -> None:
    assert ConstraintsIn().to_domain().include_future_rows is True
    assert ConstraintsIn().to_domain().include_future_libraries is True
    assert ConstraintsIn(row_ids={7}).to_domain().include_future_rows is False
    assert ConstraintsIn(library_keys={"7"}).to_domain().include_future_libraries is False
    assert ConstraintsIn(row_ids={7}, include_future_rows=True).to_domain().include_future_rows is True
    assert ConstraintsIn(library_keys={"7"}, include_future_libraries=True).to_domain().include_future_libraries is True


@pytest.mark.parametrize(
    "metadata",
    [
        {},
        {
            "scope": " ".join(sorted(capability.value for capability in ASSISTANT_CAPABILITIES)),
            "application_type": "native",
        },
        {"future_extension": {"capabilities": ["secrets.read"], "approved": True}},
    ],
)
def test_registration_ignores_rfc7591_extension_metadata_without_granting_access(
    oauth_registration_client, metadata
) -> None:
    client, repository, sessions = oauth_registration_client

    response = client.post("/assistant/oauth/register", json=_registration_payload(**metadata))

    assert response.status_code == 201, response.json()
    assert set(response.json()).isdisjoint(metadata)
    assert repository.oauth_client_count() == 1
    with sessions() as session:
        assert session.query(AssistantGrant).count() == 0
        assert session.query(AssistantOAuthToken).count() == 0


@pytest.mark.parametrize(
    "metadata,status_code",
    [
        ({"client_name": ""}, 422),
        ({"client_name": []}, 422),
        ({"redirect_uris": []}, 422),
        ({"redirect_uris": "http://127.0.0.1:43219/callback"}, 422),
        ({"redirect_uris": ["http://example.invalid/callback"]}, 400),
        ({"redirect_uris": ["https://user@example.invalid/callback"]}, 400),
        ({"redirect_uris": ["https://example.invalid/callback#fragment"]}, 400),
        ({"redirect_uris": ["com.example:/callback"]}, 400),
        # A browser reads the backslash as `/`, so it goes to another host than the consent page names.
        ({"redirect_uris": ["https://evil.invalid\\@good.invalid/callback"]}, 400),
        ({"redirect_uris": ["https://good.invalid\\.evil.invalid/callback"]}, 400),
        ({"redirect_uris": ["https://example.invalid/call back"]}, 400),
        ({"redirect_uris": ["https://exam\tple.invalid/callback"]}, 400),
        ({"redirect_uris": ["https://example.invalid/callback\n"]}, 400),
        ({"redirect_uris": ["https://example.invalid/callback"] * 2}, 400),
        ({"token_endpoint_auth_method": "client_secret_post"}, 400),
        ({"grant_types": ["authorization_code"]}, 400),
        ({"response_types": ["token"]}, 400),
    ],
)
def test_registration_rejects_invalid_known_metadata_without_creating_a_client(
    oauth_registration_client, metadata, status_code
) -> None:
    client, repository, _sessions = oauth_registration_client

    response = client.post("/assistant/oauth/register", json=_registration_payload(**metadata))

    assert response.status_code == status_code, response.json()
    assert repository.oauth_client_count() == 0


@pytest.mark.parametrize("base_path", ["", "/shortlist"])
def test_authorize_redirect_resolves_to_spa_consent_under_the_same_base_path(base_path: str) -> None:
    oauth_app = FastAPI()
    oauth_app.include_router(create_oauth_router())
    app = oauth_app
    if base_path:
        app = FastAPI()
        app.mount(base_path, oauth_app)

    query = "client_id=public-client&state=opaque-state"
    with TestClient(app, base_url="https://media.example") as client:
        response = client.get(
            f"{base_path}/assistant/oauth/authorize?{query}",
            follow_redirects=False,
        )

    assert response.status_code == 303
    resolved = urljoin(str(response.request.url), response.headers["location"])
    assert resolved == f"https://media.example{base_path}/assistant/consent?{query}"


@pytest.mark.parametrize("path", ["/assistant/oauth/token", "/assistant/oauth/revoke"])
@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b"grant_type=" + b"a" * 17_000, id="too-large"),
        pytest.param("grant_type=caf\u00e9".encode(), id="not-ascii"),
        pytest.param("&".join(f"field{n}=1" for n in range(21)).encode(), id="too-many-fields"),
    ],
)
def test_a_form_that_cannot_be_read_is_an_oauth_error(path: str, body: bytes) -> None:
    app = FastAPI()
    app.include_router(create_oauth_router(oauth=SimpleNamespace(issuer="http://testserver/assistant/oauth")))
    with TestClient(app) as client:
        response = client.post(path, content=body, headers={"content-type": "application/x-www-form-urlencoded"})

    assert response.status_code == 400
    assert response.json()["error"] == "invalid_request"


def test_an_oversized_form_is_refused_without_reading_the_rest_of_it() -> None:
    chunks_read = 0

    async def receive() -> dict[str, object]:
        nonlocal chunks_read
        chunks_read += 1
        return {"type": "http.request", "body": b"a" * 8_000, "more_body": chunks_read < 100}

    request = Request({"type": "http", "method": "POST", "headers": [], "query_string": b""}, receive)

    with pytest.raises(InvalidRequestError):
        asyncio.run(PreparedOAuthRequest.from_starlette(request, canonical_url="http://testserver/token"))

    assert chunks_read == 3  # 24,000 bytes: the first read that passes the 16,384 limit


def test_approving_a_change_while_assistant_access_is_off_answers_like_the_grant_routes() -> None:
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))

    with pytest.raises(HTTPException) as refused:
        approve_change("change", request, SimpleNamespace(account_id=42))

    assert (refused.value.status_code, refused.value.detail) == (404, "assistant access is disabled")
