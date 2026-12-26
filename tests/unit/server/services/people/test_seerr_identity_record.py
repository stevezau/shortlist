"""A run records the identity of a chosen Overseerr account that had none (trust on first use)."""

from __future__ import annotations

from shortlist.server.db.models import User
from shortlist.server.services.runs.service import record_seerr_identities

NEW = {"created_at": "2026-12-01T09:00:00.000Z", "plex_id": None}
KEPT = {"created_at": "2026-01-01T00:00:00.000Z", "plex_id": None}


def _user(n: int, **kw) -> User:
    return User(plex_account_id=n, username=f"u{n}", slug=f"u{n}", user_type="shared", **kw)


def test_it_fills_in_only_choices_that_have_no_identity(threaded_sessions):
    with threaded_sessions() as s:
        s.add_all([_user(1, seerr_user_id=7), _user(2, seerr_user_id=8, seerr_identity=KEPT), _user(3)])
        s.commit()

    recorded = record_seerr_identities(threaded_sessions, {7: NEW, 8: NEW, 9: NEW})

    assert recorded == 1
    with threaded_sessions() as s:
        by_slug = {u.slug: u for u in s.query(User)}
        assert by_slug["u1"].seerr_identity == NEW
        assert by_slug["u2"].seerr_identity == KEPT  # never overwritten: a mismatch is judged against it
        assert by_slug["u3"].seerr_identity is None


def test_nothing_seen_touches_nothing(threaded_sessions):
    assert record_seerr_identities(threaded_sessions, {}) == 0
