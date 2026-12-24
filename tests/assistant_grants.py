"""Grant lookups and authority swaps that only tests need, built on the repository's own internals."""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import select, update

from shortlist.server.assistant_auth.models import AssistantGrant
from shortlist.server.assistant_auth.policy import AuthorizationDenied
from shortlist.server.assistant_auth.repository import AssistantAuthRepository, _grant_context, _now
from shortlist.server.assistant_auth.types import Capability, GrantConstraints, GrantContext


def find_grant_for_client(repository: AssistantAuthRepository, client_id: str) -> GrantContext | None:
    """Find the newest active grant for an OAuth client."""
    with repository.sessions() as session:
        statement = select(AssistantGrant).where(AssistantGrant.client_id == client_id)
        rows = session.scalars(statement.order_by(AssistantGrant.created_at.desc())).all()
        for row in rows:
            if context := repository._active_context(session, row, _now(None)):
                return context
    return None


def replace_grant_authority(
    repository: AssistantAuthRepository,
    grant_id: str,
    *,
    capabilities: Iterable[Capability],
    constraints: GrantConstraints,
    expected_revision: int,
) -> GrantContext:
    """Replace authority using a revision compare-and-swap."""
    timestamp = _now(None)
    values = sorted({capability.value for capability in capabilities})
    with repository.sessions() as session:
        changed = session.execute(
            update(AssistantGrant)
            .where(
                AssistantGrant.id == grant_id,
                AssistantGrant.revision == expected_revision,
                AssistantGrant.revoked_at.is_(None),
            )
            .values(
                capabilities=values,
                constraints=constraints.as_dict(),
                revision=AssistantGrant.revision + 1,
                updated_at=timestamp,
            )
        ).rowcount
        if changed != 1:
            session.rollback()
            raise AuthorizationDenied("assistant grant changed or was revoked")
        session.commit()
        return _grant_context(session.get(AssistantGrant, grant_id))
