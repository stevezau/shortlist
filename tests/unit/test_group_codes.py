"""Claiming a group code for an account: lowest free, never reused while held, reclaimed only on exhaustion."""

from datetime import UTC, datetime

import pytest

from shortlist.server.db.models import Event, User
from shortlist.server.services.group_codes import claim_group_code


def _user(session, account_id: int, **fields) -> User:
    user = User(plex_account_id=account_id, username=f"u{account_id}", slug=f"u{account_id}", **fields)
    session.add(user)
    session.commit()
    return user


def _fill(session, count: int, **fields) -> None:
    """Accounts 1000.. holding codes 0..count-1."""
    for code in range(count):
        _user(session, 1000 + code, group_code=code, **fields)


class TestClaimGroupCode:
    def test_lowest_free_code_skips_db_and_taken(self, sessions):
        with sessions() as session:
            _user(session, 1, group_code=0)
            _user(session, 2, group_code=2)
            _user(session, 3)

        assert claim_group_code(sessions, 3, frozenset({1, 4})) == 3

        with sessions() as session:
            assert session.query(User).filter_by(plex_account_id=3).one().group_code == 3

    def test_an_existing_code_is_returned_unchanged(self, sessions):
        with sessions() as session:
            _user(session, 1, group_code=42)

        assert claim_group_code(sessions, 1, frozenset({42})) == 42

    def test_an_account_with_no_users_row_gets_nothing(self, sessions):
        assert claim_group_code(sessions, 99, frozenset()) is None

    def test_a_new_code_clears_a_verification_recorded_for_the_pair(self, sessions):
        with sessions() as session:
            _user(session, 1, group_verified_code=-1)

        code = claim_group_code(sessions, 1, frozenset())

        with sessions() as session:
            user = session.query(User).filter_by(plex_account_id=1).one()
            assert (user.group_code, user.group_verified_code) == (code, None)

    def test_a_disabled_or_removed_holders_code_is_never_offered_while_a_code_is_free(self, sessions):
        with sessions() as session:
            _user(session, 1, group_code=0, enabled=False)
            _user(session, 2, group_code=1, removed_at=datetime.now(UTC))
            _user(session, 3)

        assert claim_group_code(sessions, 3, frozenset()) == 2

    @pytest.mark.parametrize(
        "gone",
        [
            pytest.param({"removed_at": datetime(2026, 9, 1, tzinfo=UTC)}, id="removed"),
            pytest.param({"departed_at": datetime(2026, 9, 1, tzinfo=UTC)}, id="departed"),
            pytest.param({"enabled": False}, id="disabled"),
        ],
    )
    def test_exhaustion_reclaims_only_a_gone_or_disabled_holder_no_row_carries(self, sessions, gone):
        with sessions() as session:
            _fill(session, 128, enabled=True)
            for code in (5, 17):
                holder = session.query(User).filter_by(group_code=code).one()
                for field, value in gone.items():
                    setattr(holder, field, value)
            session.add(User(plex_account_id=7, username="new", slug="new", enabled=True))
            session.commit()

        # code 5 is on a row, so only 17 may be taken
        assert claim_group_code(sessions, 7, frozenset({5})) == 17

        with sessions() as session:
            assert session.query(User).filter_by(plex_account_id=1017).one().group_code is None
            assert session.query(User).filter_by(plex_account_id=1005).one().group_code == 5
            assert session.query(User).filter_by(plex_account_id=7).one().group_code == 17
            event = session.query(Event).filter_by(scope="user.group_code").one()
        assert event.message["reclaimed_from"] == "u1017"

    def test_exhaustion_never_takes_an_enabled_holders_code(self, sessions):
        with sessions() as session:
            _fill(session, 128, enabled=True)
            session.add(User(plex_account_id=7, username="new", slug="new", enabled=True))
            session.commit()

        assert claim_group_code(sessions, 7, frozenset()) is None

    def test_no_code_when_all_128_are_held(self, sessions):
        with sessions() as session:
            _fill(session, 128, enabled=True)
            session.add(User(plex_account_id=7, username="new", slug="new"))
            session.commit()

        assert claim_group_code(sessions, 7, frozenset(range(128))) is None
        with sessions() as session:
            assert session.query(User).filter_by(plex_account_id=7).one().group_code is None

    def test_a_claim_is_audited(self, sessions):
        with sessions() as session:
            _user(session, 3)

        code = claim_group_code(sessions, 3, frozenset())

        with sessions() as session:
            event = session.query(Event).filter_by(scope="user.group_code").one()
        assert event.level == "info"
        assert event.message == {"plex_account_id": 3, "username": "u3", "group_code": code, "reclaimed_from": None}
