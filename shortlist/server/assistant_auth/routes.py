"""FastAPI routes for browser owner management and OAuth public endpoints."""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from authlib.oauth2.rfc6749 import OAuth2Error
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from shortlist.server.assistant_auth.authlib_adapter import ASGIAuthorizationServer, PreparedOAuthRequest
from shortlist.server.assistant_auth.destinations import (
    ConfiguredDestination,
    DestinationSelection,
    DestinationSelectionConflict,
    configured_destinations,
)
from shortlist.server.assistant_auth.oauth import OAuthService
from shortlist.server.assistant_auth.policy import (
    AuthorizationDenied,
    basic_role_capabilities,
    owner_managed_capabilities,
)
from shortlist.server.assistant_auth.repository import (
    AssistantAuthRepository,
    GrantRemovalConflict,
    GrantUpdateConflict,
    GrantUpdateNotFound,
)
from shortlist.server.assistant_auth.types import (
    ASSISTANT_CAPABILITIES,
    Capability,
    GrantConstraints,
    GrantPreset,
    GrantSummary,
)
from shortlist.server.auth import BrowserOwnerDep
from shortlist.server.net_guard import has_unsafe_characters
from shortlist.server.rate_limit import SlidingWindow
from shortlist.server.schema_base import PassthroughModel, StrictRequestModel

# How long a new connection lasts when the owner does not say.
_CONNECTION_DAYS = 90


class ConstraintsIn(StrictRequestModel):
    """Strict owner-selected resource bounds for a grant."""

    row_ids: set[int] = Field(default_factory=set)
    library_keys: set[str] = Field(default_factory=set)
    setting_groups: set[str] = Field(default_factory=set)
    destination_ids: set[str] = Field(default_factory=set)
    include_future_rows: bool = True
    include_future_libraries: bool = True
    max_batch_size: int | None = Field(default=25, ge=1, le=1000)
    max_work_per_operation: int | None = Field(default=None, ge=1, le=100_000)
    max_provider_calls: int = Field(default=0, ge=0, le=100)

    def to_domain(self) -> GrantConstraints:
        has_rows = bool(self.row_ids)
        has_libraries = bool(self.library_keys)
        future_rows_supplied = "include_future_rows" in self.model_fields_set
        future_libraries_supplied = "include_future_libraries" in self.model_fields_set
        include_future_rows = self.include_future_rows if future_rows_supplied else not has_rows
        include_future_libraries = self.include_future_libraries if future_libraries_supplied else not has_libraries
        return GrantConstraints(
            row_ids=frozenset(self.row_ids),
            library_keys=frozenset(self.library_keys),
            setting_groups=frozenset(self.setting_groups),
            destination_ids=frozenset(self.destination_ids),
            include_future_rows=include_future_rows,
            include_future_libraries=include_future_libraries,
            max_batch_size=self.max_batch_size,
            max_work_per_operation=self.max_work_per_operation,
            max_provider_calls=self.max_provider_calls,
            include_future_people=True,
        )


class GrantCreateIn(StrictRequestModel):
    """Owner-approved named assistant grant."""

    client_id: str = Field(min_length=1, max_length=255)
    name: str = Field(min_length=1, max_length=255)
    preset: GrantPreset
    capabilities: set[Capability] | None = None
    constraints: ConstraintsIn = Field(default_factory=ConstraintsIn)
    selected_destinations: list[DestinationSelection] = Field(default_factory=list)
    expires_in_days: int | None = Field(default=_CONNECTION_DAYS, ge=1, le=365)
    owner_managed: bool = False
    access_role: Literal["view", "manage"] | None = None

    @model_validator(mode="after")
    def owner_profile_is_server_defined(self) -> GrantCreateIn:
        if self.access_role is not None and (
            self.preset != GrantPreset.OWNER_AUTOMATION
            or self.selected_destinations
            or self.constraints.model_fields_set
        ):
            raise ValueError("basic access uses the server profile, not selected resources")
        if self.owner_managed and (
            self.preset != GrantPreset.OWNER_AUTOMATION
            or self.selected_destinations
            or self.constraints.model_fields_set - {"max_provider_calls"}
        ):
            raise ValueError("owner-managed access uses the server profile, not selected resources")
        return self


class ConstraintsPatchIn(StrictRequestModel):
    """Sparse owner-selected changes to a grant's resource bounds."""

    row_ids: set[int] = Field(default_factory=set)
    library_keys: set[str] = Field(default_factory=set)
    setting_groups: set[str] = Field(default_factory=set)
    destination_ids: set[str] = Field(default_factory=set)
    include_future_rows: bool = False
    include_future_libraries: bool = False
    max_batch_size: int | None = Field(default=None, ge=1, le=1000)
    max_work_per_operation: int | None = Field(default=None, ge=1, le=100_000)
    max_provider_calls: int = Field(default=0, ge=0, le=100)

    def explicit_values(self) -> dict[str, object]:
        """Return only fields the browser explicitly supplied, including nulls and empties."""
        return {field: getattr(self, field) for field in self.model_fields_set}


class GrantConstraintsPatchIn(StrictRequestModel):
    """Revision-guarded owner change to one grant's authority."""

    expected_revision: int = Field(gt=0)
    constraints: ConstraintsPatchIn | None = None
    capabilities: set[Capability] | None = None
    selected_destinations: list[DestinationSelection] = Field(default_factory=list)
    approve_updated_access: bool = False
    upgrade_owner_managed: bool = False
    paid_enabled: bool | None = None
    max_provider_calls: int | None = Field(default=None, ge=0, le=100)
    access_role: Literal["view", "manage"] | None = None

    @model_validator(mode="after")
    def require_one_change(self) -> GrantConstraintsPatchIn:
        """Keep legacy approval separate from ordinary resource edits."""
        if self.access_role is not None:
            if (
                self.approve_updated_access
                or self.upgrade_owner_managed
                or self.paid_enabled is not None
                or self.max_provider_calls is not None
                or self.constraints is not None
                or self.capabilities is not None
                or self.selected_destinations
            ):
                raise ValueError("access role cannot be combined with other changes")
            return self
        if self.approve_updated_access and (
            self.constraints is not None
            or self.capabilities is not None
            or self.selected_destinations
            or self.upgrade_owner_managed
            or self.paid_enabled is not None
            or self.max_provider_calls is not None
        ):
            raise ValueError("approve_updated_access cannot be combined with other changes")
        if (self.upgrade_owner_managed or self.paid_enabled is not None) and (
            self.constraints is not None or self.capabilities is not None or self.selected_destinations
        ):
            raise ValueError("owner-managed updates cannot be combined with granular changes")
        if self.paid_enabled is None and self.max_provider_calls is not None:
            raise ValueError("paid_enabled is required with max_provider_calls")
        if (
            not self.approve_updated_access
            and not self.upgrade_owner_managed
            and self.paid_enabled is None
            and self.constraints is None
            and self.capabilities is None
        ):
            raise ValueError("constraints or capabilities are required unless approving updated access")
        return self


class ProviderCallQuotaOut(PassthroughModel):
    """Current conservative lifetime call accounting."""

    lifetime_limit: int
    reserved: int
    remaining: int


class GrantConstraintsOut(PassthroughModel):
    """Publicly effective resource and work bounds."""

    row_ids: list[int]
    library_keys: list[str]
    setting_groups: list[str]
    destination_ids: list[str]
    include_future_rows: bool
    include_future_libraries: bool
    max_batch_size: int | None
    max_work_per_operation: int | None
    max_provider_calls: int
    owner_managed: bool


class GrantOut(PassthroughModel):
    """Safe browser-facing named grant authority."""

    id: str
    owner_account_id: int
    client_id: str
    name: str
    preset: GrantPreset
    capabilities: list[Capability]
    constraints: GrantConstraintsOut
    requires_access_approval: bool
    full_management: bool
    access_role: Literal["view", "manage"] | None
    revision: int
    expires_at: datetime | None


class GrantSummaryOut(GrantOut):
    """Grant authority plus owner-visible activity and call accounting."""

    created_at: datetime
    updated_at: datetime
    revoked_at: datetime | None
    last_used_at: datetime | None
    local_credential_count: int
    provider_call_quota: ProviderCallQuotaOut


class CredentialOut(PassthroughModel):
    """A local credential, shown once."""

    credential: str
    expires_at: str


class ConsentClientOut(PassthroughModel):
    id: str
    name: str


class ConsentRedirectOut(PassthroughModel):
    """Where approving sends the access."""

    host: str
    loopback: bool


class ConsentFlowOut(PassthroughModel):
    flow_id: str
    csrf_token: str
    client: ConsentClientOut
    redirect: ConsentRedirectOut
    requested_scopes: list[Capability]
    read_only_scopes: list[Capability]
    manage_scopes: list[Capability]
    resource: str
    expires_at: str


class GrantRevokedOut(PassthroughModel):
    revoked: bool


class ConsentDecisionOut(PassthroughModel):
    redirect_to: str


class NewConnectionIn(StrictRequestModel):
    """The connection to create while approving a sign-in that reuses none."""

    name: str = Field(min_length=1, max_length=255)
    access_role: Literal["view", "manage"]


class ConsentDecisionIn(StrictRequestModel):
    """One exact browser consent decision protected by an independent CSRF token."""

    flow_id: str
    csrf_token: str
    approved: bool
    grant_id: str | None = None
    new_connection: NewConnectionIn | None = None


class OAuthAuthorizeIn(StrictRequestModel):
    """Bounded authorization request copied from the browser URL by the SPA."""

    response_type: str = "code"
    client_id: str = Field(min_length=1, max_length=255)
    redirect_uri: str = Field(min_length=1, max_length=2048)
    resource: str = Field(min_length=1, max_length=2048)
    scope: str = Field(default=Capability.INSTANCE_READ.value, max_length=2048)
    state: str = Field(min_length=1, max_length=2048)
    code_challenge: str = Field(min_length=43, max_length=128)
    code_challenge_method: str = "S256"


class LocalCredentialIn(StrictRequestModel):
    """Lifetime for a one-time local credential handoff."""

    expires_in_days: int = Field(default=90, ge=1, le=365)


class DynamicClientRegistrationIn(BaseModel):
    """RFC 7591 subset for public authorization-code clients."""

    # RFC 7591 §2 requires servers to ignore unrecognized client metadata.
    model_config = ConfigDict(extra="ignore")

    client_name: str = Field(min_length=1, max_length=255)
    redirect_uris: list[Annotated[str, Field(min_length=1, max_length=2048)]] = Field(min_length=1, max_length=10)
    token_endpoint_auth_method: str = "none"
    grant_types: list[str] = Field(default_factory=lambda: ["authorization_code", "refresh_token"])
    response_types: list[str] = Field(default_factory=lambda: ["code"])


class ClientRegistrationOut(PassthroughModel):
    """The public client that was registered (RFC 7591)."""

    client_id: str
    client_name: str
    redirect_uris: list[str]
    grant_types: list[str]
    response_types: list[str]
    token_endpoint_auth_method: str
    #: Unix time in seconds.
    client_id_issued_at: int


def _runtime(request: Request):
    runtime = getattr(request.app.state, "assistant_auth", None)
    if runtime is None:
        raise HTTPException(status_code=404, detail="assistant access is disabled")
    return runtime


def _refused_sign_in(reason: str) -> HTTPException:
    """The consent page's answer to an authorization request OAuth will not accept."""
    return HTTPException(
        status_code=400, detail=f"This sign-in request was refused ({reason}). Start again from the app."
    )


def _consent_grant(server: ASGIAuthorizationServer, prepared: PreparedOAuthRequest, owner):
    """Authlib's own check of an authorization request, as a readable HTTP error."""
    try:
        return server.get_consent_grant(prepared, end_user=owner)
    except OAuth2Error as error:
        raise _refused_sign_in(error.error) from error


def _callback_destination(redirect_uri: str) -> dict[str, Any]:
    """Where approving sends the access, for the consent page to show.

    The app chooses its own name, so this is what tells the owner apart from an impostor. Letters outside
    ASCII are escaped, so a lookalike host cannot pass for a familiar one.
    """
    host = urlsplit(redirect_uri).hostname or ""
    if not host.isascii():
        host = host.encode("unicode_escape").decode("ascii")
    return {"host": host, "loopback": host in _LOOPBACK_HOSTS}


def create_owner_grant_router(repository: AssistantAuthRepository | None = None) -> APIRouter:
    """Create explicit browser-only grant list/create/revoke routes."""
    router = APIRouter(prefix="/assistant/grants", tags=["assistant-access"])

    @router.get("", response_model=list[GrantSummaryOut])
    def list_grants(request: Request, owner: BrowserOwnerDep) -> list[dict[str, Any]]:
        current_repository = repository or _runtime(request).repository
        return [_serialize_grant_summary(grant) for grant in current_repository.list_grant_summaries(owner.account_id)]

    @router.post("", status_code=201, response_model=GrantOut)
    def create_grant(request: Request, body: GrantCreateIn, owner: BrowserOwnerDep) -> dict[str, Any]:
        current_repository = repository or _runtime(request).repository
        expires_at = (
            datetime.now(UTC) + timedelta(days=body.expires_in_days) if body.expires_in_days is not None else None
        )
        try:
            constraints = body.constraints.to_domain()
            # create_grant opens an owner-managed grant to every resource itself.
            if body.access_role is not None:
                constraints = GrantConstraints(owner_managed=True, basic_access_v1=body.access_role)
            elif body.owner_managed:
                constraints = GrantConstraints(owner_managed=True, max_provider_calls=constraints.max_provider_calls)
            grant = current_repository.create_grant(
                owner_account_id=owner.account_id,
                client_id=body.client_id,
                name=body.name,
                preset=body.preset,
                capabilities=body.capabilities,
                constraints=constraints,
                selected_destinations=body.selected_destinations,
                expires_at=expires_at,
            )
        except DestinationSelectionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except AuthorizationDenied as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        return _serialize_grant(grant)

    @router.patch("/{grant_id}", response_model=GrantOut)
    def patch_grant_constraints(
        request: Request,
        grant_id: str,
        body: GrantConstraintsPatchIn,
        owner: BrowserOwnerDep,
    ) -> dict[str, Any]:
        """Apply explicit constraint changes without expanding grant administration."""
        current_repository = repository or _runtime(request).repository
        try:
            if body.access_role is not None:
                grant = current_repository.set_basic_access(
                    grant_id,
                    owner_account_id=owner.account_id,
                    expected_revision=body.expected_revision,
                    access_role=body.access_role,
                )
            elif body.approve_updated_access:
                grant = current_repository.approve_updated_access(
                    grant_id,
                    owner_account_id=owner.account_id,
                    expected_revision=body.expected_revision,
                )
            elif body.upgrade_owner_managed or body.paid_enabled is not None:
                grant = current_repository.update_owner_managed(
                    grant_id,
                    owner_account_id=owner.account_id,
                    expected_revision=body.expected_revision,
                    upgrade=body.upgrade_owner_managed,
                    paid_enabled=body.paid_enabled,
                    max_provider_calls=body.max_provider_calls,
                )
            else:
                grant = current_repository.patch_grant_constraints(
                    grant_id,
                    owner_account_id=owner.account_id,
                    expected_revision=body.expected_revision,
                    constraints_patch=body.constraints.explicit_values() if body.constraints else {},
                    capabilities=body.capabilities,
                    selected_destinations=body.selected_destinations,
                )
        except GrantUpdateNotFound as error:
            raise HTTPException(status_code=404, detail="assistant grant not found") from error
        except GrantUpdateConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except DestinationSelectionConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from None
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        return _serialize_grant(grant)

    @router.post("/{grant_id}/credentials", status_code=201, response_model=CredentialOut)
    def issue_credential(
        request: Request,
        grant_id: str,
        body: LocalCredentialIn,
        owner: BrowserOwnerDep,
    ) -> dict[str, Any]:
        current_repository = repository or _runtime(request).repository
        grant = current_repository.get_grant_context(grant_id)
        if grant is None or grant.owner_account_id != owner.account_id:
            raise HTTPException(status_code=404, detail="assistant grant not found")
        expires_at = datetime.now(UTC) + timedelta(days=body.expires_in_days)
        if grant.expires_at is not None:  # the credential stops working when its connection does
            expires_at = min(expires_at, grant.expires_at)
        credential = current_repository.issue_local_credential(grant_id, expires_at=expires_at).take()
        return {"credential": credential, "expires_at": expires_at.isoformat()}

    @router.post("/{grant_id}/revoke", response_model=GrantRevokedOut)
    def revoke_grant(request: Request, grant_id: str, owner: BrowserOwnerDep) -> dict[str, bool]:
        current_repository = repository or _runtime(request).repository
        # Not `get_grant_context`: an expired connection must still be disconnectable, so it can be removed.
        if not current_repository.has_unrevoked_grant(grant_id, owner_account_id=owner.account_id):
            raise HTTPException(status_code=404, detail="assistant grant not found")
        return {"revoked": current_repository.revoke_grant(grant_id, owner_account_id=owner.account_id)}

    @router.delete("/{grant_id}", status_code=204)
    def remove_revoked_grant(request: Request, grant_id: str, owner: BrowserOwnerDep) -> None:
        """Forget an inactive connection record without deleting its audit history."""
        current_repository = repository or _runtime(request).repository
        try:
            current_repository.remove_revoked_grant(grant_id, owner_account_id=owner.account_id)
        except GrantRemovalConflict as error:
            raise HTTPException(status_code=409, detail=str(error)) from error

    return router


def create_oauth_router(
    repository: AssistantAuthRepository | None = None,
    oauth: OAuthService | None = None,
) -> APIRouter:
    """Create discovery, consent, token, and revocation endpoints."""
    router = APIRouter(prefix="/assistant/oauth", tags=["assistant-oauth"])

    @router.get("/authorize")
    def open_consent(request: Request) -> RedirectResponse:
        """Hand the browser to the SPA; it initializes state after owner login."""
        if len(str(request.url.query)) > 8_192:
            raise HTTPException(status_code=414, detail="OAuth authorization request is too large")
        # Resolve from .../assistant/oauth/authorize to .../assistant/consent. Keep this
        # relative so an externally mounted base path remains part of the browser URL.
        target = "../consent"
        if request.url.query:
            target = f"{target}?{request.url.query}"
        return RedirectResponse(target, status_code=303, headers={"Cache-Control": "no-store"})

    @router.post("/authorize", response_model=ConsentFlowOut)
    def begin_consent(request: Request, body: OAuthAuthorizeIn, owner: BrowserOwnerDep) -> dict[str, Any]:
        current_runtime = None if repository is not None and oauth is not None else _runtime(request)
        current_repository = repository or current_runtime.repository
        current_oauth = oauth or current_runtime.oauth
        authorization_server = ASGIAuthorizationServer(current_oauth)
        if body.response_type != "code":
            raise HTTPException(status_code=400, detail="invalid OAuth authorization request")
        scopes = set(body.scope.split()) or {Capability.INSTANCE_READ.value}
        validation = current_oauth.validate_authorization_request(
            client_id=body.client_id,
            redirect_uri=body.redirect_uri,
            resource=body.resource,
            scopes=scopes,
            code_challenge=body.code_challenge,
            code_challenge_method=body.code_challenge_method,
        )
        if not validation.is_valid:
            raise _refused_sign_in(validation.error)
        prepared = PreparedOAuthRequest.authorization(
            canonical_url=f"{current_oauth.issuer}/authorize",
            client_id=body.client_id,
            redirect_uri=body.redirect_uri,
            resource=body.resource,
            scope=" ".join(sorted(scopes)),
            state=body.state,
            code_challenge=body.code_challenge,
            code_challenge_method=body.code_challenge_method,
        )
        _consent_grant(authorization_server, prepared, owner)
        client = current_repository.get_oauth_client(body.client_id)
        now = datetime.now(UTC)
        flow_id, csrf_secret = current_repository.create_consent_flow(
            owner_account_id=owner.account_id,
            client_id=body.client_id,
            redirect_uri=body.redirect_uri,
            resource=body.resource,
            scope=" ".join(sorted(scopes)),
            client_state=body.state,
            code_challenge=body.code_challenge,
            code_challenge_method=body.code_challenge_method,
            expires_at=now + timedelta(minutes=10),
            now=now,
        )
        return {
            "flow_id": flow_id,
            "csrf_token": csrf_secret.take(),
            "client": {"id": client.client_id, "name": client.client_name},
            "redirect": _callback_destination(body.redirect_uri),
            "requested_scopes": sorted(scopes),
            # Each role's ceiling, so the consent page does not keep its own copy of the lists.
            "read_only_scopes": sorted(capability.value for capability in basic_role_capabilities("view")),
            "manage_scopes": sorted(capability.value for capability in basic_role_capabilities("manage")),
            "resource": body.resource,
            "expires_at": (now + timedelta(minutes=10)).isoformat(),
        }

    @router.post("/consent", response_model=ConsentDecisionOut)
    def decide_consent(request: Request, body: ConsentDecisionIn, owner: BrowserOwnerDep) -> dict[str, str]:
        current_runtime = None if repository is not None and oauth is not None else _runtime(request)
        current_repository = repository or current_runtime.repository
        current_oauth = oauth or current_runtime.oauth
        authorization_server = ASGIAuthorizationServer(current_oauth)
        # Everything that can refuse an approval is checked before anything is written, so a refusal
        # leaves the owner's sign-in pending and they can choose again.
        if body.approved and bool(body.grant_id) == (body.new_connection is not None):
            raise HTTPException(status_code=400, detail="Choose a connection before allowing access.")
        new_connection = body.new_connection if body.approved else None
        now = datetime.now(UTC)
        expired = HTTPException(
            status_code=400, detail="This sign-in has expired or was already used. Start again from the app."
        )
        pending = current_repository.get_pending_consent_flow(
            body.flow_id, owner_account_id=owner.account_id, csrf_token=body.csrf_token, now=now
        )
        if pending is None:
            raise expired
        requested_scopes = frozenset(pending.scope.split())
        approved_scopes = requested_scopes
        grant_context = None
        if new_connection is not None:
            approved_scopes = requested_scopes & frozenset(
                capability.value for capability in basic_role_capabilities(new_connection.access_role)
            )
            if not approved_scopes:
                raise HTTPException(
                    status_code=400,
                    detail="That access has none of the permissions this app asked for. Choose another.",
                )
        elif body.approved:
            grant_context = current_repository.get_grant_context(body.grant_id, now=now)
            if (
                grant_context is None
                or grant_context.owner_account_id != owner.account_id
                or grant_context.client_id != pending.client_id
            ):
                raise HTTPException(
                    status_code=400,
                    detail="That connection is no longer available for this app. Reload the page and choose another.",
                )
            approved_scopes = requested_scopes & frozenset(
                capability.value for capability in grant_context.capabilities
            )
            if not approved_scopes:
                raise HTTPException(
                    status_code=400,
                    detail="That connection has none of the permissions this app asked for. Choose another.",
                )
        prepared = PreparedOAuthRequest.authorization(
            canonical_url=f"{current_oauth.issuer}/authorize",
            client_id=pending.client_id,
            redirect_uri=pending.redirect_uri,
            resource=pending.resource,
            scope=" ".join(sorted(approved_scopes)),
            state=pending.client_state,
            code_challenge=pending.code_challenge,
            code_challenge_method=pending.code_challenge_method,
        )
        consent_grant = _consent_grant(authorization_server, prepared, owner)
        if new_connection is not None:
            grant_context = current_repository.approve_consent_with_new_grant(
                body.flow_id,
                owner_account_id=owner.account_id,
                csrf_token=body.csrf_token,
                name=new_connection.name,
                access_role=new_connection.access_role,
                expires_at=now + timedelta(days=_CONNECTION_DAYS),
                now=now,
            )
            if grant_context is None:
                raise expired
        elif (
            current_repository.consume_consent_flow(
                body.flow_id,
                owner_account_id=owner.account_id,
                csrf_token=body.csrf_token,
                approved=body.approved,
                grant_id=body.grant_id,
                now=now,
            )
            is None
        ):
            raise expired
        response = authorization_server.create_authorization_response(
            prepared,
            grant_user=grant_context,
            grant=consent_grant,
        )
        location = response.headers.get("location")
        if location is None:
            raise HTTPException(
                status_code=400, detail="Shortlist could not finish signing in. Start again from the app."
            )
        if body.approved and approved_scopes != requested_scopes:
            parsed = urlsplit(location)
            query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key != "scope"]
            query.append(("scope", " ".join(sorted(approved_scopes))))
            location = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))
        return {"redirect_to": location}

    async def answer_form(
        request: Request,
        endpoint: str,
        respond: Callable[[ASGIAuthorizationServer, PreparedOAuthRequest], Response],
    ) -> Response:
        current_oauth = oauth or _runtime(request).oauth
        authorization_server = ASGIAuthorizationServer(current_oauth)
        try:
            prepared = await PreparedOAuthRequest.from_starlette(
                request, canonical_url=f"{current_oauth.issuer}/{endpoint}"
            )
        except OAuth2Error as error:
            # Raised before Authlib's own error handling starts, which would otherwise make this a 500.
            return authorization_server.handle_response(*error())
        return await run_in_threadpool(respond, authorization_server, prepared)

    @router.post("/token")
    async def token(request: Request) -> JSONResponse:
        return await answer_form(request, "token", lambda server, form: server.create_token_response(form))

    @router.post("/revoke")
    async def revoke(request: Request) -> JSONResponse:
        return await answer_form(
            request, "revoke", lambda server, form: server.create_endpoint_response("revocation", form)
        )

    @router.post("/register", status_code=201, response_model=ClientRegistrationOut)
    def register(request: Request, body: DynamicClientRegistrationIn) -> dict[str, Any]:
        """Register a bounded public PKCE client; this grants no Shortlist access."""
        _rate_limit_registration()
        if body.token_endpoint_auth_method != "none":
            raise HTTPException(status_code=400, detail="only public OAuth clients are supported")
        if set(body.grant_types) != {"authorization_code", "refresh_token"} or body.response_types != ["code"]:
            raise HTTPException(status_code=400, detail="unsupported OAuth client metadata")
        if any(not _safe_redirect_uri(uri) for uri in body.redirect_uris):
            raise HTTPException(status_code=400, detail="redirect URIs must be exact HTTPS or loopback HTTP URLs")
        if len(set(body.redirect_uris)) != len(body.redirect_uris):
            raise HTTPException(status_code=400, detail="redirect URIs must be unique")
        current_repository = repository or _runtime(request).repository
        if current_repository.oauth_client_count() >= _MAX_OAUTH_CLIENTS:
            # Free the slots held by clients that never authorized before refusing a new one.
            current_repository.expire_unused_oauth_clients()
        excess = current_repository.oauth_client_count() - _MAX_OAUTH_CLIENTS + 1
        if excess > 0:
            current_repository.evict_unused_oauth_clients(excess)
        if current_repository.oauth_client_count() >= _MAX_OAUTH_CLIENTS:
            raise HTTPException(status_code=429, detail="OAuth client registration capacity reached")
        client_id = f"client_{secrets.token_urlsafe(18)}"
        current_repository.register_oauth_client(
            client_id=client_id,
            client_name=body.client_name,
            redirect_uris=body.redirect_uris,
        )
        return {
            "client_id": client_id,
            "client_name": body.client_name,
            "redirect_uris": body.redirect_uris,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "client_id_issued_at": int(time.time()),
        }

    return router


def create_assistant_auth_router() -> APIRouter:
    """Create static routes that resolve the lifespan-built runtime per request."""
    router = APIRouter()
    router.include_router(create_owner_grant_router())
    router.include_router(create_oauth_router())

    @router.get("/assistant/destinations", response_model=list[ConfiguredDestination], tags=["assistant-access"])
    def list_configured_destinations(request: Request, owner: BrowserOwnerDep) -> list[ConfiguredDestination]:
        current_repository = _runtime(request).repository
        with current_repository.sessions() as session:
            return configured_destinations(session)

    @router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
    def authorization_metadata(request: Request) -> dict[str, Any]:
        return authorization_server_metadata(_runtime(request).oauth)

    @router.get("/.well-known/oauth-authorization-server/{issuer_path:path}", include_in_schema=False)
    def authorization_metadata_for_issuer(request: Request, issuer_path: str) -> dict[str, Any]:
        oauth = _runtime(request).oauth
        if f"/{issuer_path}" != urlsplit(oauth.issuer).path:
            raise HTTPException(status_code=404, detail="authorization server metadata not found")
        return authorization_server_metadata(oauth)

    @router.get("/.well-known/oauth-protected-resource/mcp", include_in_schema=False)
    def resource_metadata(request: Request) -> dict[str, Any]:
        return protected_resource_metadata(_runtime(request).oauth)

    @router.get("/.well-known/oauth-protected-resource/{resource_path:path}", include_in_schema=False)
    def resource_metadata_for_path(request: Request, resource_path: str) -> dict[str, Any]:
        oauth = _runtime(request).oauth
        if f"/{resource_path}" != urlsplit(oauth.resource).path:
            raise HTTPException(status_code=404, detail="protected resource metadata not found")
        return protected_resource_metadata(oauth)

    return router


def authorization_server_metadata(oauth: OAuthService) -> dict[str, Any]:
    """Public RFC 8414-compatible metadata without instance-private state."""
    return {
        "issuer": oauth.issuer,
        "authorization_endpoint": f"{oauth.issuer}/authorize",
        "token_endpoint": f"{oauth.issuer}/token",
        "revocation_endpoint": f"{oauth.issuer}/revoke",
        "registration_endpoint": f"{oauth.issuer}/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "revocation_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": sorted(capability.value for capability in ASSISTANT_CAPABILITIES),
    }


def protected_resource_metadata(oauth: OAuthService) -> dict[str, Any]:
    """Public RFC 9728-style metadata for the configured MCP audience."""
    return {
        "resource": oauth.resource,
        "authorization_servers": [oauth.issuer],
        "scopes_supported": sorted(capability.value for capability in ASSISTANT_CAPABILITIES),
        "bearer_methods_supported": ["header"],
    }


def _serialize_grant(grant) -> dict[str, Any]:
    return {
        "id": grant.grant_id,
        "owner_account_id": grant.owner_account_id,
        "client_id": grant.client_id,
        "name": grant.name,
        "preset": grant.preset.value,
        "capabilities": sorted(capability.value for capability in grant.capabilities),
        "constraints": grant.constraints.public_dict(),
        "requires_access_approval": grant.constraints.requires_access_approval,
        "full_management": grant.constraints.owner_managed
        and owner_managed_capabilities().issubset(grant.capabilities),
        "access_role": grant.constraints.basic_access_v1,
        "revision": grant.revision,
        "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
    }


def _serialize_grant_summary(summary: GrantSummary) -> dict[str, Any]:
    serialized = _serialize_grant(summary.context)
    serialized.update(
        created_at=summary.created_at.isoformat(),
        updated_at=summary.updated_at.isoformat(),
        revoked_at=summary.revoked_at.isoformat() if summary.revoked_at else None,
        last_used_at=summary.last_used_at.isoformat() if summary.last_used_at else None,
        local_credential_count=summary.local_credential_count,
        provider_call_quota={
            "lifetime_limit": summary.context.constraints.max_provider_calls,
            "reserved": summary.provider_calls_reserved,
            "remaining": max(0, summary.context.constraints.max_provider_calls - summary.provider_calls_reserved),
        },
    )
    return serialized


_MAX_OAUTH_CLIENTS = 1_000
# Registration is open to anyone, so it is bounded per minute across all callers.
_REGISTRATION_HITS = SlidingWindow(limit=30, seconds=60)


def _rate_limit_registration() -> None:
    if not _REGISTRATION_HITS.try_record():
        raise HTTPException(status_code=429, detail="too many OAuth client registrations")


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def _safe_redirect_uri(value: str) -> bool:
    if has_unsafe_characters(value):
        return False
    try:
        parsed = urlsplit(value)
        if parsed.fragment or parsed.username or parsed.password or not parsed.hostname:
            return False
        if parsed.scheme == "https":
            return True
        return parsed.scheme == "http" and parsed.hostname in _LOOPBACK_HOSTS
    except ValueError:
        return False
