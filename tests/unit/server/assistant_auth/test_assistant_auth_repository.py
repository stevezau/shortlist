from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from shortlist.server.assistant_auth import Capability, StoredGrantIdentity
from shortlist.server.assistant_auth.credentials import CredentialHasher
from shortlist.server.assistant_auth.models import (
    AssistantConsentFlow,
    AssistantGrant,
    AssistantLocalCredential,
    AssistantOAuthCode,
    AssistantOAuthToken,
)
from shortlist.server.assistant_auth.policy import basic_role_capabilities
from shortlist.server.assistant_auth.repository import (
    AssistantAuthRepository,
    GrantUpdateConflict,
    GrantUpdateNotFound,
    require_current_grant_in_session,
)
from shortlist.server.db.models import Event

NOW = datetime(2026, 10, 5, tzinfo=UTC)


@pytest.fixture
def auth_repository(app_sessions) -> AssistantAuthRepository:
    return AssistantAuthRepository(app_sessions, CredentialHasher(b"r" * 32))


def test_local_credential_authenticates_its_named_grant_and_revokes_independently(auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="codex-local",
        name="Living room Codex",
        access_role="manage",
        capabilities={Capability.INSTANCE_READ},
        expires_at=NOW + timedelta(days=90),
        now=NOW,
    )
    issued = auth_repository.issue_local_credential(grant.grant_id, expires_at=NOW + timedelta(days=90), now=NOW)
    raw = issued.take()

    authenticated = auth_repository.authenticate_local_credential(raw, now=NOW)

    assert authenticated is not None
    assert authenticated.grant_id == grant.grant_id
    assert auth_repository.authenticate_local_credential("shla_wrong", now=NOW) is None
    auth_repository.revoke_grant(grant.grant_id, now=NOW)
    assert auth_repository.authenticate_local_credential(raw, now=NOW) is None


def test_repository_persists_only_a_digest_of_the_local_credential(app_sessions, auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="claude-local",
        name="Claude",
        access_role="manage",
        now=NOW,
    )
    issued = auth_repository.issue_local_credential(grant.grant_id, now=NOW)
    raw = issued.take()

    with app_sessions() as session:
        stored = session.query(AssistantGrant).filter_by(id=grant.grant_id).one()
        serialized = repr(stored.__dict__)
        credential_rows = session.query(AssistantLocalCredential).filter_by(grant_id=grant.grant_id).all()

    assert raw not in serialized
    assert raw not in repr(credential_rows[0].__dict__)
    assert credential_rows[0].token_digest == auth_repository.hasher.digest(raw)


def test_a_role_change_keeps_identity_and_expiry_and_is_owner_scoped(app_sessions, auth_repository) -> None:
    expires_at = NOW + timedelta(days=40)
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="client",
        name="Assistant",
        access_role="manage",
        capabilities={Capability.INSTANCE_READ, Capability.CHANGES_PREPARE},
        expires_at=expires_at,
        now=NOW,
    )

    viewed = auth_repository.set_basic_access(
        grant.grant_id, owner_account_id=42, expected_revision=grant.revision, access_role="view", now=NOW
    )

    assert viewed.access_role == "view"
    assert viewed.revision == grant.revision + 1
    assert viewed.capabilities == frozenset(basic_role_capabilities("view"))
    assert (viewed.owner_account_id, viewed.client_id, viewed.name, viewed.expires_at) == (
        grant.owner_account_id,
        grant.client_id,
        grant.name,
        expires_at,
    )
    with app_sessions() as session:
        audit = session.query(Event).one()
        assert audit.scope == "assistant.grant.basic_access"
        assert audit.message == {
            "grant_id": grant.grant_id,
            "actor": {"via": "browser", "account_id": 42},
            "access_role": "view",
            "revision": 2,
        }

    with pytest.raises(GrantUpdateConflict):
        auth_repository.set_basic_access(
            grant.grant_id, owner_account_id=42, expected_revision=grant.revision, access_role="manage", now=NOW
        )
    with pytest.raises(GrantUpdateNotFound):
        auth_repository.set_basic_access(
            grant.grant_id, owner_account_id=7, expected_revision=viewed.revision, access_role="manage", now=NOW
        )
    with pytest.raises(GrantUpdateConflict):
        auth_repository.set_basic_access(
            grant.grant_id,
            owner_account_id=42,
            expected_revision=viewed.revision,
            access_role="manage",
            now=expires_at,
        )


def test_saving_manage_again_restores_a_grant_the_app_limited(auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="limited-oauth-client",
        name="Limited OAuth",
        access_role="manage",
        capabilities={Capability.INSTANCE_READ, Capability.CHANGES_PREPARE},
        now=NOW,
    )
    assert grant.capabilities == frozenset({Capability.INSTANCE_READ, Capability.CHANGES_PREPARE})

    restored = auth_repository.set_basic_access(
        grant.grant_id, owner_account_id=42, expected_revision=grant.revision, access_role="manage", now=NOW
    )

    assert restored.capabilities == frozenset(basic_role_capabilities("manage"))
    assert Capability.AI_GENERATE not in restored.capabilities
    assert restored.revision == grant.revision + 1


@pytest.mark.parametrize("utc_offset_hours", [10, -7])
def test_grant_contexts_normalize_expiry_to_aware_utc(utc_offset_hours: int, auth_repository) -> None:
    original_expiry = datetime(2027, 1, 3, 15, 0, tzinfo=timezone(timedelta(hours=utc_offset_hours)))
    expires_at = original_expiry.astimezone(UTC)
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="client",
        name="Assistant",
        access_role="manage",
        expires_at=original_expiry,
        now=NOW,
    )

    fresh = auth_repository.get_grant_context(grant.grant_id, now=NOW)
    changed = auth_repository.set_basic_access(
        grant.grant_id, owner_account_id=42, expected_revision=grant.revision, access_role="view", now=NOW
    )

    assert fresh is not None
    assert (grant.expires_at, fresh.expires_at, changed.expires_at) == (expires_at, expires_at, expires_at)


def test_grant_context_preserves_no_expiry(auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42, client_id="client", name="Assistant", access_role="view", now=NOW
    )

    fresh = auth_repository.get_grant_context(grant.grant_id, now=NOW)

    assert grant.expires_at is None
    assert fresh is not None
    assert fresh.expires_at is None


def test_a_role_change_rolls_back_when_its_audit_cannot_be_written(app_sessions, auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42, client_id="client", name="Assistant", access_role="view", now=NOW
    )

    def reject_audit(session, _flush_context, _instances) -> None:
        if any(isinstance(row, Event) for row in session.new):
            raise RuntimeError("audit storage failed")

    event.listen(app_sessions.class_, "before_flush", reject_audit)
    try:
        with pytest.raises(RuntimeError, match="audit storage failed"):
            auth_repository.set_basic_access(
                grant.grant_id, owner_account_id=42, expected_revision=grant.revision, access_role="manage", now=NOW
            )
    finally:
        event.remove(app_sessions.class_, "before_flush", reject_audit)

    with app_sessions() as session:
        stored = session.get(AssistantGrant, grant.grant_id)
        assert stored.access_role == "view"
        assert stored.revision == grant.revision
        assert session.query(Event).count() == 0


def test_removing_a_revoked_grant_cascades_credentials_and_retains_audit_history(app_sessions, auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="removed-client",
        name="Old connection",
        access_role="manage",
        now=NOW,
    )
    auth_repository.issue_local_credential(grant.grant_id, now=NOW)
    auth_repository.register_oauth_client(
        client_id=grant.client_id,
        client_name="Removed client",
        redirect_uris=["http://127.0.0.1:49152/callback"],
        now=NOW,
    )
    auth_repository.revoke_grant(grant.grant_id, now=NOW)
    with app_sessions() as session:
        session.add_all(
            [
                AssistantOAuthCode(
                    code_digest="c" * 64,
                    grant_id=grant.grant_id,
                    owner_account_id=42,
                    client_id=grant.client_id,
                    redirect_uri="http://127.0.0.1:49152/callback",
                    resource="https://shortlist.example/mcp",
                    scope="instance.read",
                    code_challenge="c" * 64,
                    code_challenge_method="S256",
                    created_at=NOW,
                    expires_at=NOW + timedelta(minutes=10),
                ),
                AssistantOAuthToken(
                    grant_id=grant.grant_id,
                    client_id=grant.client_id,
                    issuer="https://shortlist.example/assistant/oauth",
                    resource="https://shortlist.example/mcp",
                    scope="instance.read",
                    access_digest="a" * 64,
                    access_prefix="mcp_access",
                    access_expires_at=NOW + timedelta(minutes=10),
                    refresh_digest="r" * 64,
                    refresh_prefix="mcp_refresh",
                    refresh_expires_at=NOW + timedelta(days=1),
                    refresh_family_id="family-removed",
                    issued_at=NOW,
                ),
                AssistantConsentFlow(
                    id="flow-removed",
                    owner_account_id=42,
                    client_id=grant.client_id,
                    grant_id=grant.grant_id,
                    redirect_uri="http://127.0.0.1:49152/callback",
                    resource="https://shortlist.example/mcp",
                    scope="instance.read",
                    client_state="state",
                    code_challenge="p" * 64,
                    code_challenge_method="S256",
                    csrf_digest="s" * 64,
                    created_at=NOW,
                    expires_at=NOW + timedelta(minutes=10),
                ),
                Event(scope="assistant.history", message={"grant_id": grant.grant_id}),
            ]
        )
        session.commit()

    assert auth_repository.remove_revoked_grant(grant.grant_id, owner_account_id=42, now=NOW) is True

    with app_sessions() as session:
        assert session.get(AssistantGrant, grant.grant_id) is None
        assert session.query(AssistantLocalCredential).filter_by(grant_id=grant.grant_id).count() == 0
        assert session.query(AssistantOAuthCode).filter_by(grant_id=grant.grant_id).count() == 0
        assert session.query(AssistantOAuthToken).filter_by(grant_id=grant.grant_id).count() == 0
        assert session.query(AssistantConsentFlow).filter_by(grant_id=grant.grant_id).count() == 0
        assert session.query(Event).filter_by(scope="assistant.history").count() == 1
        removed = session.query(Event).filter_by(scope="assistant.grant.removed").one()
        assert removed.message == {
            "grant_id": grant.grant_id,
            "actor": {"via": "browser", "account_id": 42},
        }


def test_removing_a_grant_is_owner_scoped_idempotent_and_requires_prior_revocation(
    app_sessions, auth_repository
) -> None:
    active = auth_repository.create_grant(
        owner_account_id=42,
        client_id="active-client",
        name="Active",
        access_role="manage",
        now=NOW,
    )
    foreign = auth_repository.create_grant(
        owner_account_id=7,
        client_id="foreign-client",
        name="Foreign",
        access_role="manage",
        now=NOW,
    )
    auth_repository.revoke_grant(foreign.grant_id, now=NOW)

    with pytest.raises(ValueError, match="revoke"):
        auth_repository.remove_revoked_grant(active.grant_id, owner_account_id=42, now=NOW)
    assert auth_repository.remove_revoked_grant(foreign.grant_id, owner_account_id=42, now=NOW) is False
    with app_sessions() as session:
        assert session.get(AssistantGrant, foreign.grant_id) is not None
    assert auth_repository.remove_revoked_grant("grt_missing", owner_account_id=42, now=NOW) is False
    with app_sessions() as session:
        assert session.query(Event).filter_by(scope="assistant.grant.removed").count() == 0


def test_reserved_owner_permissions_cannot_be_persisted_in_an_assistant_grant(auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="client",
        name="Assistant",
        access_role="manage",
        capabilities={Capability.INSTANCE_READ, Capability.SECRETS_READ, Capability.GRANTS_MANAGE},
        now=NOW,
    )

    assert grant.capabilities == frozenset({Capability.INSTANCE_READ})


def test_transactional_recheck_preserves_the_token_capability_subset(app_sessions, auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="client",
        name="Assistant",
        access_role="manage",
        now=NOW,
    )
    token_principal = type(grant)(
        grant_id=grant.grant_id,
        owner_account_id=grant.owner_account_id,
        client_id=grant.client_id,
        name=grant.name,
        access_role=grant.access_role,
        capabilities=frozenset({Capability.INSTANCE_READ}),
        revision=grant.revision,
        expires_at=grant.expires_at,
    )

    with app_sessions() as session:
        current = require_current_grant_in_session(session, token_principal, now=NOW)

    assert current.capabilities == frozenset({Capability.INSTANCE_READ})

    stored_identity = StoredGrantIdentity(
        grant_id=grant.grant_id,
        owner_account_id=grant.owner_account_id,
        client_id=grant.client_id,
        revision=grant.revision,
    )
    with app_sessions() as session:
        approved = require_current_grant_in_session(session, stored_identity, now=NOW)
    assert approved.capabilities == grant.capabilities


def test_revoking_a_grant_writes_an_audit_event_naming_the_owner_once(app_sessions, auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="client",
        name="Assistant",
        access_role="manage",
        capabilities={Capability.INSTANCE_READ},
        now=NOW,
    )

    assert auth_repository.revoke_grant(grant.grant_id, owner_account_id=42, now=NOW) is True
    assert auth_repository.revoke_grant(grant.grant_id, owner_account_id=42, now=NOW) is False

    with app_sessions() as session:
        event = session.query(Event).filter_by(scope="assistant.grant.revoked").one()
        assert event.message == {"grant_id": grant.grant_id, "actor": {"via": "browser", "account_id": 42}}


def test_last_use_is_saved_at_most_once_a_minute(auth_repository) -> None:
    grant = auth_repository.create_grant(
        owner_account_id=42,
        client_id="codex-local",
        name="Living room Codex",
        access_role="manage",
        capabilities={Capability.INSTANCE_READ},
        now=NOW,
    )
    raw = auth_repository.issue_local_credential(grant.grant_id, now=NOW).take()

    def used_at(seconds: int) -> datetime:
        assert auth_repository.authenticate_local_credential(raw, now=NOW + timedelta(seconds=seconds)) is not None
        [summary] = auth_repository.list_grant_summaries(42)
        return summary.last_used_at

    assert used_at(0) == NOW
    assert used_at(59) == NOW
    assert used_at(60) == NOW + timedelta(seconds=60)
