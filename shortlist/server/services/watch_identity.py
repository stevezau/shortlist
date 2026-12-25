"""Resolve PMS's local owner alias without guessing from display names or row settings."""

from sqlalchemy.orm import Session

from shortlist.server.db.models import Server

#: The PMS files the server owner's plays under this id of its own, not their plex.tv account id.
LOCAL_OWNER_ACCOUNT_ID = 1


def canonical_account_id(account_id: int, owner_account_id: int | None) -> int:
    """The plex.tv account behind a PMS account id. The owner alias stays as it is when the owner is unverified."""
    return owner_account_id if account_id == LOCAL_OWNER_ACCOUNT_ID and owner_account_id else account_id


def verified_owner_account_id(session: Session, plex) -> int | None:
    """Canonical owner only for the actual authenticated PMS linked during verified setup."""
    machine_id = plex.machine_id
    if not isinstance(machine_id, str) or not machine_id:
        return None
    server = session.query(Server).filter(Server.machine_id == machine_id).one_or_none()
    if server is None:
        return None
    # Setup verified ownership through plex.tv. The client's machine ID comes from the
    # authenticated PMS response, independently of this stored ownership record.
    owner = server.owner_account_id
    return owner if type(owner) is int and owner > 0 else None
