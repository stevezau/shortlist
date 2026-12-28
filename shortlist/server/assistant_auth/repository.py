"""SQLAlchemy persistence for assistant grants and opaque credentials."""

from __future__ import annotations

import secrets
from collections.abc import Iterable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from shortlist.engine.timestamps import as_utc
from shortlist.server.assistant_auth.credentials import CredentialHasher, IssuedSecret, credential_is_active
from shortlist.server.assistant_auth.destinations import configured_destinations
from shortlist.server.assistant_auth.models import (
    AssistantConsentFlow,
    AssistantGrant,
    AssistantLocalCredential,
    AssistantOAuthClient,
    AssistantOAuthCode,
    AssistantOAuthRevokedFamily,
    AssistantOAuthToken,
)
from shortlist.server.assistant_auth.policy import AuthorizationDenied, basic_role_capabilities
from shortlist.server.assistant_auth.retention import evict_oldest_unused_oauth_clients, prune_unused_oauth_clients
from shortlist.server.assistant_auth.types import (
    ASK_CLIENT_ID,
    Capability,
    GrantContext,
    GrantSummary,
    StoredGrantIdentity,
    VerifiedOAuthToken,
)
from shortlist.server.services.audit import add_audit


class OAuthTokenIssuanceDenied(ValueError):
    """A grant or token family was revoked while issuance was in flight."""


class GrantUpdateNotFound(LookupError):
    """The requested grant does not belong to the browser owner."""


class GrantUpdateConflict(RuntimeError):
    """The requested grant is inactive or changed since it was displayed."""


class GrantRemovalConflict(ValueError):
    """A connection must be revoked before its record can be removed."""


def _now(value: datetime | None) -> datetime:
    return value or datetime.now(UTC)


# A minute is enough to show when a connection was last used, and it keeps a busy client's reads from each taking
# SQLite's write lock.
_LAST_USED_RESOLUTION = timedelta(minutes=1)


def _note_use(now: datetime, *records) -> None:
    for record in records:
        if record.last_used_at is None or now - record.last_used_at >= _LAST_USED_RESOLUTION:
            record.last_used_at = now


def _opaque_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_urlsafe(18)}"


def _grant_context(row: AssistantGrant) -> GrantContext:
    capabilities = frozenset(Capability(value) for value in row.capabilities)
    return GrantContext(
        grant_id=row.id,
        owner_account_id=row.owner_account_id,
        client_id=row.client_id,
        name=row.name,
        access_role=row.access_role,
        capabilities=capabilities & frozenset(basic_role_capabilities(row.access_role)),
        revision=row.revision,
        expires_at=row.expires_at,
    )


def _apply_revisioned_update(
    session: Session,
    *,
    grant_id: str,
    owner_account_id: int,
    expected_revision: int,
    timestamp: datetime,
    event_scope: str,
    values: dict[str, object],
    event_details: dict[str, object] | None = None,
) -> None:
    """Update one active owner-scoped grant by revision CAS, audit it, and commit as one transaction.

    The audit event is committed with the grant update, so a failed audit cannot leave changed
    authority without its durable record. A CAS miss rolls back and raises ``GrantUpdateConflict``.
    ``event_details`` sit between the actor and the new revision in the event message.
    """
    changed = session.execute(
        update(AssistantGrant)
        .execution_options(synchronize_session=False)
        .where(
            AssistantGrant.id == grant_id,
            AssistantGrant.owner_account_id == owner_account_id,
            AssistantGrant.revision == expected_revision,
            AssistantGrant.revoked_at.is_(None),
            or_(AssistantGrant.expires_at.is_(None), AssistantGrant.expires_at > timestamp),
        )
        .values(**values, revision=AssistantGrant.revision + 1, updated_at=timestamp)
    ).rowcount
    if changed != 1:
        session.rollback()
        raise GrantUpdateConflict("assistant grant changed, expired, or was revoked")
    add_audit(
        session,
        event_scope,
        "info",
        grant_id=grant_id,
        actor={"via": "browser", "account_id": owner_account_id},
        **(event_details or {}),
        revision=expected_revision + 1,
    )
    session.commit()


def _effective_grant_context(session: Session, row: AssistantGrant) -> GrantContext:
    """The grant, limited to the services configured in this transaction."""
    return replace(_grant_context(row), destination_ids=configured_destinations(session))


def require_current_grant_in_session(
    session: Session,
    principal: GrantContext | StoredGrantIdentity,
    *,
    now: datetime | None = None,
    check_revision: bool = True,
    current_owner_account_id: int | None = None,
) -> GrantContext:
    """Reload a principal within the caller's transaction and fail if stale.

    This is the apply-time identity check. Supplemental approval can add authority
    for an exact plan, but cannot bypass identity, owner, client, revocation,
    expiry, or grant-revision checks.
    """
    row = session.get(AssistantGrant, principal.grant_id)
    current = _now(now)
    if row is None or row.revoked_at is not None:
        raise AuthorizationDenied("assistant grant is revoked or missing")
    if row.expires_at is not None and row.expires_at <= current:
        raise AuthorizationDenied("assistant grant has expired")
    if row.owner_account_id != principal.owner_account_id or row.client_id != principal.client_id:
        raise AuthorizationDenied("assistant grant identity changed")
    if current_owner_account_id is not None and row.owner_account_id != current_owner_account_id:
        raise AuthorizationDenied("assistant grant belongs to a previous installation owner")
    if check_revision and row.revision != principal.revision:
        raise AuthorizationDenied("assistant grant changed; re-authorize the operation")
    current_context = _effective_grant_context(session, row)
    if isinstance(principal, GrantContext):
        return replace(current_context, capabilities=current_context.capabilities & principal.capabilities)
    if isinstance(principal, StoredGrantIdentity):
        return current_context
    raise TypeError("principal must be a GrantContext or StoredGrantIdentity")


def _new_grant_row(
    *,
    owner_account_id: int,
    client_id: str,
    name: str,
    access_role: str,
    capabilities: Iterable[Capability] | None,
    expires_at: datetime | None,
    timestamp: datetime,
) -> AssistantGrant:
    """An unsaved grant, held to the ceiling its access role allows."""
    values = basic_role_capabilities(access_role)
    if capabilities is not None:
        values &= set(capabilities)
    return AssistantGrant(
        id=_opaque_id("grt"),
        owner_account_id=owner_account_id,
        client_id=client_id,
        name=name,
        access_role=access_role,
        capabilities=sorted(capability.value for capability in values),
        revision=1,
        created_at=timestamp,
        updated_at=timestamp,
        expires_at=as_utc(expires_at).astimezone(UTC) if expires_at is not None else None,
    )


def ask_grant_id(owner_account_id: int) -> str:
    return f"grt_ask_{owner_account_id}"


def ensure_ask_grant(sessions: sessionmaker, owner_account_id: int) -> GrantContext:
    """The built-in grant the Ask panel works through, created or put back to Manage with no expiry.

    Needs no hasher or MCP URL: it never has a credential. The caller must have verified the browser owner.
    """
    wanted = sorted(capability.value for capability in basic_role_capabilities("manage"))
    timestamp = datetime.now(UTC)
    with sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        row = session.get(AssistantGrant, ask_grant_id(owner_account_id))
        if row is None:
            row = _new_grant_row(
                owner_account_id=owner_account_id,
                client_id=ASK_CLIENT_ID,
                name="Ask Shortlist",
                access_role="manage",
                capabilities=None,
                expires_at=None,
                timestamp=timestamp,
            )
            row.id = ask_grant_id(owner_account_id)
            session.add(row)
        elif (
            row.client_id != ASK_CLIENT_ID
            or row.access_role != "manage"
            or sorted(row.capabilities) != wanted
            or row.revoked_at is not None
            or row.expires_at is not None
        ):
            row.client_id, row.access_role, row.capabilities = ASK_CLIENT_ID, "manage", wanted
            row.revoked_at = row.expires_at = None
            row.revision += 1
            row.updated_at = timestamp
        session.commit()
        return _effective_grant_context(session, row)


class AssistantAuthRepository:
    """Persist assistant identity without storing bearer credential bodies."""

    def __init__(self, sessions: sessionmaker, hasher: CredentialHasher) -> None:
        self.sessions = sessions
        self.hasher = hasher

    def create_grant(
        self,
        *,
        owner_account_id: int,
        client_id: str,
        name: str,
        access_role: str,
        capabilities: Iterable[Capability] | None = None,
        expires_at: datetime | None = None,
        now: datetime | None = None,
    ) -> GrantContext:
        """Create a named grant; callers must already have browser owner consent."""
        row = _new_grant_row(
            owner_account_id=owner_account_id,
            client_id=client_id,
            name=name,
            access_role=access_role,
            capabilities=capabilities,
            expires_at=expires_at,
            timestamp=_now(now),
        )
        with self.sessions() as session:
            session.add(row)
            session.commit()
            return _effective_grant_context(session, row)

    def get_grant_context(self, grant_id: str, *, now: datetime | None = None) -> GrantContext | None:
        """Load an active grant."""
        with self.sessions() as session:
            return self._active_context(session, session.get(AssistantGrant, grant_id), _now(now))

    def list_grant_summaries(self, owner_account_id: int) -> list[GrantSummary]:
        """List owner-visible status without returning credential bodies or digests."""
        with self.sessions() as session:
            counts = (
                select(AssistantLocalCredential.grant_id, func.count(AssistantLocalCredential.id).label("count"))
                .where(AssistantLocalCredential.revoked_at.is_(None))
                .group_by(AssistantLocalCredential.grant_id)
                .subquery()
            )
            statement = (
                select(AssistantGrant, func.coalesce(counts.c.count, 0))
                .outerjoin(counts, counts.c.grant_id == AssistantGrant.id)
                .where(AssistantGrant.owner_account_id == owner_account_id, AssistantGrant.client_id != ASK_CLIENT_ID)
                .order_by(AssistantGrant.created_at.desc())
            )
            return [
                GrantSummary(
                    context=_grant_context(row),
                    created_at=row.created_at,
                    updated_at=row.updated_at,
                    revoked_at=row.revoked_at,
                    last_used_at=row.last_used_at,
                    local_credential_count=count,
                )
                for row, count in session.execute(statement)
            ]

    def set_basic_access(
        self,
        grant_id: str,
        *,
        owner_account_id: int,
        expected_revision: int,
        access_role: str,
        now: datetime | None = None,
    ) -> GrantContext:
        """Apply one explicit owner role decision, with that role's full capabilities."""
        values = basic_role_capabilities(access_role)
        if expected_revision <= 0:
            raise ValueError("expected revision must be positive")
        timestamp = _now(now)
        with self.sessions() as session:
            self._owned_active_grant(session, grant_id, owner_account_id, expected_revision, timestamp)
            _apply_revisioned_update(
                session,
                grant_id=grant_id,
                owner_account_id=owner_account_id,
                expected_revision=expected_revision,
                timestamp=timestamp,
                event_scope="assistant.grant.basic_access",
                event_details={
                    "access_role": access_role,
                },
                values=dict(
                    access_role=access_role,
                    capabilities=sorted(capability.value for capability in values),
                ),
            )
            row = session.get(AssistantGrant, grant_id, populate_existing=True)
            return _effective_grant_context(session, row)

    def revoke_grant(self, grant_id: str, *, owner_account_id: int | None = None, now: datetime | None = None) -> bool:
        """Immediately revoke a grant and all authentication through it, and audit who did it."""
        timestamp = _now(now)
        with self.sessions() as session:
            changed = session.execute(
                update(AssistantGrant)
                .where(AssistantGrant.id == grant_id, AssistantGrant.revoked_at.is_(None))
                .values(revoked_at=timestamp, revision=AssistantGrant.revision + 1, updated_at=timestamp)
            ).rowcount
            session.execute(
                update(AssistantLocalCredential)
                .where(
                    AssistantLocalCredential.grant_id == grant_id,
                    AssistantLocalCredential.revoked_at.is_(None),
                )
                .values(revoked_at=timestamp)
            )
            session.execute(
                update(AssistantOAuthToken)
                .where(AssistantOAuthToken.grant_id == grant_id)
                .values(access_revoked_at=timestamp, refresh_revoked_at=timestamp)
            )
            if changed == 1:
                actor = {"via": "browser", "account_id": owner_account_id} if owner_account_id else {"via": "system"}
                add_audit(session, "assistant.grant.revoked", "info", grant_id=grant_id, actor=actor)
            session.commit()
            return changed == 1

    def has_unrevoked_grant(self, grant_id: str, *, owner_account_id: int) -> bool:
        """Whether this owner has a connection still to disconnect, expired or not."""
        with self.sessions() as session:
            row = session.get(AssistantGrant, grant_id)
            return row is not None and row.owner_account_id == owner_account_id and row.revoked_at is None

    def remove_revoked_grant(
        self,
        grant_id: str,
        *,
        owner_account_id: int,
        now: datetime | None = None,
    ) -> bool:
        """Remove an already-revoked owner connection while retaining its audit history."""
        timestamp = _now(now)
        with self.sessions() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            row = session.get(AssistantGrant, grant_id)
            if row is None or row.owner_account_id != owner_account_id:
                session.rollback()
                return False
            if row.revoked_at is None:
                session.rollback()
                raise GrantRemovalConflict("revoke the connection before removing it")
            add_audit(
                session,
                "assistant.grant.removed",
                "info",
                ts=timestamp,
                grant_id=grant_id,
                actor={"via": "browser", "account_id": owner_account_id},
            )
            session.delete(row)
            session.commit()
            return True

    def issue_local_credential(
        self,
        grant_id: str,
        *,
        expires_at: datetime | None = None,
        now: datetime | None = None,
    ) -> IssuedSecret:
        """Issue one local bearer credential and persist only its digest."""
        timestamp = _now(now)
        raw = self.hasher.issue("shla").take()
        with self.sessions() as session:
            context = self._active_context(session, session.get(AssistantGrant, grant_id), timestamp)
            if context is None:
                raise AuthorizationDenied("cannot issue a credential for an inactive grant")
            if context.client_id == ASK_CLIENT_ID:
                raise AuthorizationDenied("the built-in Ask grant never has a credential")
            session.add(
                AssistantLocalCredential(
                    id=_opaque_id("cred"),
                    grant_id=grant_id,
                    token_digest=self.hasher.digest(raw),
                    token_prefix=raw[:12],
                    created_at=timestamp,
                    expires_at=expires_at,
                )
            )
            session.commit()
        return IssuedSecret(raw)

    def authenticate_local_credential(
        self,
        credential: str,
        *,
        now: datetime | None = None,
    ) -> GrantContext | None:
        """Authenticate a local credential without granting legacy owner access."""
        timestamp = _now(now)
        digest = self.hasher.digest(credential)
        with self.sessions() as session:
            row = session.scalar(
                select(AssistantLocalCredential).where(AssistantLocalCredential.token_digest == digest)
            )
            if row is None or not credential_is_active(row.expires_at, row.revoked_at, now=timestamp):
                return None
            context = self._active_context(session, session.get(AssistantGrant, row.grant_id), timestamp)
            if context is None:
                return None
            _note_use(timestamp, row, session.get(AssistantGrant, row.grant_id))
            session.commit()
            return context

    def register_oauth_client(
        self,
        *,
        client_id: str,
        client_name: str,
        redirect_uris: list[str],
        token_endpoint_auth_method: str = "none",
        now: datetime | None = None,
    ) -> AssistantOAuthClient:
        """Register exact redirect URIs for an OAuth client."""
        if not redirect_uris or len(set(redirect_uris)) != len(redirect_uris):
            raise ValueError("OAuth clients need unique redirect URIs")
        if token_endpoint_auth_method != "none":
            raise ValueError("only public PKCE clients are supported by this foundation")
        timestamp = _now(now)
        row = AssistantOAuthClient(
            client_id=client_id,
            client_name=client_name,
            redirect_uris=list(redirect_uris),
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            token_endpoint_auth_method=token_endpoint_auth_method,
            created_at=timestamp,
            updated_at=timestamp,
        )
        with self.sessions() as session:
            session.add(row)
            session.commit()
        return row

    def expire_unused_oauth_clients(self, *, now: datetime | None = None) -> int:
        """Delete never-used dynamic clients so spam cannot hold the registration cap."""
        with self.sessions() as session:
            removed = prune_unused_oauth_clients(session, now=_now(now))
            session.commit()
            return removed

    def evict_unused_oauth_clients(self, count: int) -> int:
        """Delete the oldest never-used dynamic clients to make room under the registration cap."""
        with self.sessions() as session:
            removed = evict_oldest_unused_oauth_clients(session, count=count)
            session.commit()
            return removed

    def oauth_client_count(self) -> int:
        """Return the persisted public-client count for registration capacity control."""
        with self.sessions() as session:
            return session.scalar(select(func.count()).select_from(AssistantOAuthClient)) or 0

    def create_consent_flow(
        self,
        *,
        owner_account_id: int,
        client_id: str,
        redirect_uri: str,
        resource: str,
        scope: str,
        client_state: str,
        code_challenge: str,
        code_challenge_method: str,
        expires_at: datetime,
        now: datetime,
    ) -> tuple[str, IssuedSecret]:
        """Persist browser consent and return its independent CSRF token once."""
        csrf = self.hasher.issue("csrf").take()
        flow_id = _opaque_id("consent")
        with self.sessions() as session:
            session.add(
                AssistantConsentFlow(
                    id=flow_id,
                    owner_account_id=owner_account_id,
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    resource=resource,
                    scope=scope,
                    client_state=client_state,
                    code_challenge=code_challenge,
                    code_challenge_method=code_challenge_method,
                    csrf_digest=self.hasher.digest(csrf),
                    status="pending",
                    created_at=now,
                    expires_at=expires_at,
                )
            )
            session.commit()
        return flow_id, IssuedSecret(csrf)

    def get_pending_consent_flow(
        self, flow_id: str, *, owner_account_id: int, csrf_token: str, now: datetime
    ) -> AssistantConsentFlow | None:
        """This owner's undecided, unexpired flow, when the CSRF token matches it. Consumes nothing."""
        with self.sessions() as session:
            return self._pending_consent_flow(
                session, flow_id, owner_account_id=owner_account_id, csrf_token=csrf_token, now=now
            )

    def _pending_consent_flow(
        self, session: Session, flow_id: str, *, owner_account_id: int, csrf_token: str, now: datetime
    ) -> AssistantConsentFlow | None:
        row = session.get(AssistantConsentFlow, flow_id)
        if (
            row is None
            or row.owner_account_id != owner_account_id
            or row.status != "pending"
            or row.consumed_at is not None
            or row.expires_at <= now
            or not self.hasher.matches(csrf_token, row.csrf_digest)
        ):
            return None
        return row

    def consume_consent_flow(
        self,
        flow_id: str,
        *,
        owner_account_id: int,
        csrf_token: str,
        approved: bool,
        grant_id: str | None,
        now: datetime,
    ) -> AssistantConsentFlow | None:
        """Validate browser CSRF and atomically consume a consent decision."""
        pending = self.get_pending_consent_flow(
            flow_id, owner_account_id=owner_account_id, csrf_token=csrf_token, now=now
        )
        if pending is None:
            return None
        with self.sessions() as session:
            changed = session.execute(
                update(AssistantConsentFlow)
                .where(
                    AssistantConsentFlow.id == flow_id,
                    AssistantConsentFlow.status == "pending",
                    AssistantConsentFlow.consumed_at.is_(None),
                )
                .values(
                    status="approved" if approved else "denied",
                    grant_id=grant_id if approved else None,
                    consumed_at=now,
                )
            ).rowcount
            if changed != 1:
                session.rollback()
                return None
            session.commit()
            consumed = session.get(AssistantConsentFlow, flow_id)
            session.expunge(consumed)
            return consumed

    def approve_consent_with_new_grant(
        self,
        flow_id: str,
        *,
        owner_account_id: int,
        csrf_token: str,
        name: str,
        access_role: str,
        expires_at: datetime,
        now: datetime,
    ) -> GrantContext | None:
        """Create the connection a pending sign-in asked for and approve the sign-in, in one commit.

        The client and the scopes come from the flow, so a failure leaves no unused connection behind.

        Returns:
            The new grant, or None when the sign-in is no longer pending, in which case nothing is written.
        """
        with self.sessions() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            flow = self._pending_consent_flow(
                session, flow_id, owner_account_id=owner_account_id, csrf_token=csrf_token, now=now
            )
            if flow is None:
                return None
            row = _new_grant_row(
                owner_account_id=owner_account_id,
                client_id=flow.client_id,
                name=name,
                access_role=access_role,
                capabilities={Capability(scope) for scope in flow.scope.split()},
                expires_at=expires_at,
                timestamp=now,
            )
            session.add(row)
            session.flush()  # the flow's foreign key needs the grant to exist first
            flow.status = "approved"
            flow.grant_id = row.id
            flow.consumed_at = now
            session.commit()
            return _effective_grant_context(session, row)

    def get_oauth_client(self, client_id: str) -> AssistantOAuthClient | None:
        """Load a registered OAuth client."""
        with self.sessions() as session:
            row = session.get(AssistantOAuthClient, client_id)
            if row is None:
                return None
            session.expunge(row)
            return row

    def save_authorization_code(
        self,
        *,
        raw_code: str,
        grant_id: str,
        owner_account_id: int,
        client_id: str,
        redirect_uri: str,
        resource: str,
        scope: str,
        code_challenge: str,
        code_challenge_method: str,
        expires_at: datetime,
        now: datetime,
    ) -> None:
        with self.sessions() as session:
            session.add(
                AssistantOAuthCode(
                    code_digest=self.hasher.digest(raw_code),
                    grant_id=grant_id,
                    owner_account_id=owner_account_id,
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                    resource=resource,
                    scope=scope,
                    code_challenge=code_challenge,
                    code_challenge_method=code_challenge_method,
                    created_at=now,
                    expires_at=expires_at,
                )
            )
            session.commit()

    def get_authorization_code(self, raw_code: str) -> AssistantOAuthCode | None:
        """Load an unconsumed code for validation without consuming it."""
        with self.sessions() as session:
            row = session.scalar(
                select(AssistantOAuthCode).where(
                    AssistantOAuthCode.code_digest == self.hasher.digest(raw_code),
                    AssistantOAuthCode.consumed_at.is_(None),
                )
            )
            if row is not None:
                session.expunge(row)
            return row

    def consume_authorization_code(self, code_id: int, *, now: datetime) -> bool:
        """Atomically consume a code once, including under concurrent redemption."""
        with self.sessions() as session:
            changed = session.execute(
                update(AssistantOAuthCode)
                .where(AssistantOAuthCode.id == code_id, AssistantOAuthCode.consumed_at.is_(None))
                .values(consumed_at=now)
            ).rowcount
            session.commit()
            return changed == 1

    def save_oauth_token_pair(
        self,
        *,
        grant_id: str,
        client_id: str,
        issuer: str,
        resource: str,
        scope: str,
        raw_access: str,
        access_expires_at: datetime,
        raw_refresh: str,
        refresh_expires_at: datetime,
        refresh_family_id: str,
        previous_token_id: int | None,
        now: datetime,
    ) -> int:
        with self.sessions() as session:
            # Rotation validation and Authlib's save hook are separate calls. Serialize issuance
            # with the revocation tombstone so a replay cannot resurrect a revoked family.
            session.execute(text("BEGIN IMMEDIATE"))
            grant = self._active_context(session, session.get(AssistantGrant, grant_id), now)
            if (
                session.get(AssistantOAuthRevokedFamily, refresh_family_id) is not None
                or grant is None
                or grant.client_id != client_id
                or not {cap.value for cap in grant.capabilities}.issuperset(scope.split())
            ):
                raise OAuthTokenIssuanceDenied("The grant or refresh family no longer permits token issuance.")
            row = AssistantOAuthToken(
                grant_id=grant_id,
                client_id=client_id,
                issuer=issuer,
                resource=resource,
                scope=scope,
                access_digest=self.hasher.digest(raw_access),
                access_prefix=raw_access[:12],
                access_expires_at=access_expires_at,
                refresh_digest=self.hasher.digest(raw_refresh),
                refresh_prefix=raw_refresh[:12],
                refresh_expires_at=refresh_expires_at,
                refresh_family_id=refresh_family_id,
                previous_token_id=previous_token_id,
                issued_at=now,
            )
            session.add(row)
            session.commit()
            return row.id

    def verify_access_token(self, raw_token: str, *, now: datetime) -> VerifiedOAuthToken | None:
        """Resolve an opaque access token and its still-current grant."""
        with self.sessions() as session:
            token = session.scalar(
                select(AssistantOAuthToken).where(AssistantOAuthToken.access_digest == self.hasher.digest(raw_token))
            )
            if token is None or not credential_is_active(token.access_expires_at, token.access_revoked_at, now=now):
                return None
            grant = self._active_context(session, session.get(AssistantGrant, token.grant_id), now)
            if grant is None or token.client_id != grant.client_id:
                return None
            _note_use(now, token, session.get(AssistantGrant, token.grant_id))
            session.commit()
            return VerifiedOAuthToken(
                grant=grant,
                token_id=token.id,
                issuer=token.issuer,
                client_id=token.client_id,
                scopes=frozenset(token.scope.split()),
                resource=token.resource,
                expires_at=token.access_expires_at,
                issued_at=token.issued_at,
                claims={"grant_id": grant.grant_id, "grant_revision": grant.revision},
            )

    def get_refresh_token(self, raw_token: str) -> AssistantOAuthToken | None:
        """Load a refresh credential, including revoked rows for replay detection."""
        with self.sessions() as session:
            row = session.scalar(
                select(AssistantOAuthToken).where(AssistantOAuthToken.refresh_digest == self.hasher.digest(raw_token))
            )
            if row is not None:
                session.expunge(row)
            return row

    def find_oauth_token(self, raw_token: str) -> AssistantOAuthToken | None:
        """Load either token kind for Authlib's revocation endpoint."""
        digest = self.hasher.digest(raw_token)
        with self.sessions() as session:
            statement = select(AssistantOAuthToken).where(
                or_(AssistantOAuthToken.access_digest == digest, AssistantOAuthToken.refresh_digest == digest)
            )
            row = session.scalar(statement)
            if row is not None:
                session.expunge(row)
            return row

    def rotate_refresh_token(self, token_id: int, *, now: datetime) -> bool:
        """Atomically claim a refresh token for rotation."""
        with self.sessions() as session:
            changed = session.execute(
                update(AssistantOAuthToken)
                .where(
                    AssistantOAuthToken.id == token_id,
                    AssistantOAuthToken.refresh_revoked_at.is_(None),
                    AssistantOAuthToken.refresh_expires_at > now,
                )
                .values(refresh_revoked_at=now, last_used_at=now)
            ).rowcount
            session.commit()
            return changed == 1

    def revoke_refresh_family(self, family_id: str, *, now: datetime) -> None:
        """Revoke every access and refresh credential in a rotation family."""
        with self.sessions() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            self._revoke_refresh_family_in_session(session, family_id, now=now)
            session.commit()

    @staticmethod
    def _revoke_refresh_family_in_session(session: Session, family_id: str, *, now: datetime) -> None:
        if session.get(AssistantOAuthRevokedFamily, family_id) is None:
            session.add(AssistantOAuthRevokedFamily(family_id=family_id, revoked_at=now))
        session.execute(
            update(AssistantOAuthToken)
            .where(AssistantOAuthToken.refresh_family_id == family_id)
            .values(access_revoked_at=now, refresh_revoked_at=now)
        )

    def revoke_oauth_token(self, raw_token: str, *, token_type_hint: str | None, now: datetime) -> bool:
        """Revoke an access token or a whole refresh family without deleting history."""
        digest = self.hasher.digest(raw_token)
        with self.sessions() as session:
            session.execute(text("BEGIN IMMEDIATE"))
            token = session.scalar(
                select(AssistantOAuthToken).where(
                    or_(AssistantOAuthToken.access_digest == digest, AssistantOAuthToken.refresh_digest == digest)
                )
            )
            if token is None:
                return False
            is_refresh = token.refresh_digest == digest or token_type_hint == "refresh_token"
            if is_refresh:
                self._revoke_refresh_family_in_session(session, token.refresh_family_id, now=now)
            else:
                token.access_revoked_at = now
            session.commit()
            return True

    def _owned_active_grant(
        self, session: Session, grant_id: str, owner_account_id: int, expected_revision: int, now: datetime
    ) -> AssistantGrant:
        """The grant an owner is editing: theirs, still active, and unchanged since they read it."""
        row = session.get(AssistantGrant, grant_id)
        if row is None or row.owner_account_id != owner_account_id:
            raise GrantUpdateNotFound("assistant grant not found")
        if self._active_context(session, row, now) is None or row.revision != expected_revision:
            raise GrantUpdateConflict("assistant grant changed, expired, or was revoked")
        return row

    @staticmethod
    def _active_context(session: Session, row: AssistantGrant | None, now: datetime) -> GrantContext | None:
        if row is None or row.revoked_at is not None:
            return None
        if row.expires_at is not None and row.expires_at <= now:
            return None
        return _effective_grant_context(session, row)
