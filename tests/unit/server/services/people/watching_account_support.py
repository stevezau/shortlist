"""A fake Plex with watch state, for the watching account tests."""

from __future__ import annotations

from dataclasses import replace

import pytest

from shortlist.engine.watching.replica import ItemState, OpKind, WatchState
from shortlist.server.db.models import Server, User
from shortlist.server.db.session import make_session_factory
from shortlist.server.services.people.watching_account import transfer_watch_history, undo_transfer


@pytest.fixture
def session(seeded_sessions):
    with seeded_sessions() as db:
        db.add(User(id=1, plex_account_id=10, username="owner", slug="owner", user_type="owner"))
        db.add(User(id=2, plex_account_id=20, username="steve", slug="steve", user_type="managed"))
        db.add(Server(machine_id="made-up-machine", url="http://plex.invalid", owner_account_id=10))
        db.commit()
        yield db


class FakeSection:
    def __init__(self, key: str, type_: str) -> None:
        self.key = key
        self.type = type_


class FakePlex:
    """A PMS that behaves the way the real one was measured to behave.

    Deliberately no easier than the server (testing rules): a scrobble ADDS one rather than setting a
    total, an un-scrobble zeroes the count AND the offset (they are one call — `/:/unscrobble`), and a
    read returns only leaves. Getting any of those wrong here hides the bug it models — this fake used
    to zero only one field per op, which made `test_it_puts_the_account_back_exactly` pass for the
    wrong reason and hid an undo that silently dropped view offsets.
    """

    def __init__(self, accounts: dict[str, dict[int, ItemState]] | None = None, history=()) -> None:
        self.state: dict[str, dict[int, ItemState]] = accounts or {}
        self.token = "ADMIN"
        self.machine_id = "made-up-machine"
        self._history = list(history)
        self.writes: list[tuple] = []

    def sections(self, types=("movie", "show")):
        return [FakeSection("1", "movie"), FakeSection("2", "show")]

    def read_watch_state(self, sections, token):
        return WatchState(items=dict(self.state.get(token, {})))

    def play_history(self, since=None):
        return list(self._history)

    def unscrobble_as(self, rating_key, token, *, dry_run=False):
        """The show-key clear. Same call the real client makes, recorded like any other write."""
        self.writes.append((OpKind.UNMARK, rating_key, 0, 0, dry_run))
        if dry_run:
            return True
        account = self.state.setdefault(token, {})
        for leaf_state in self.episodes_of(rating_key):
            account.pop(leaf_state, None)
        account.pop(rating_key, None)
        return True

    def episodes_of(self, show_rating_key):
        return [k for k, v in self.state.get("TARGET", {}).items() if v.show_rating_key == show_rating_key]

    def apply_watch_op(self, op, token, *, dry_run=False):
        self.writes.append((op.kind, op.rating_key, op.scrobbles, op.offset_ms, dry_run))
        if dry_run:
            return True
        account = self.state.setdefault(token, {})
        current = account.get(
            op.rating_key,
            ItemState(rating_key=op.rating_key, media_type=op.media_type, show_rating_key=op.show_rating_key),
        )
        if op.kind is OpKind.MARK:
            # ADDS, and CLEARS any existing offset — both measured on a real server. A scrobble
            # cannot set a total (hence `scrobbles`), and it wipes the position (hence the
            # reposition the planner emits after every mark).
            current = replace(current, view_count=current.view_count + max(1, op.scrobbles), view_offset_ms=0)
        elif op.kind is OpKind.SET_OFFSET:
            current = replace(current, view_offset_ms=op.offset_ms)
        else:
            # UNMARK and CLEAR_OFFSET are the SAME call and it zeroes both fields. Modelling them as
            # touching one field each let a plan that reset an item keep an offset it had really lost.
            current = replace(current, view_count=0, view_offset_ms=0)
        if current.view_count or current.view_offset_ms:
            account[op.rating_key] = current
        else:
            account.pop(op.rating_key, None)
        return True


def leaf(key: int, *, count=0, offset=0, at=0, show=None, kind="movie", title="") -> ItemState:
    return ItemState(
        rating_key=key,
        media_type=kind,
        view_count=count,
        view_offset_ms=offset,
        last_viewed_at=at,
        show_rating_key=show,
        title=title or f"title {key}",
    )


def replicate(session, plex, **kw):
    """The service under test, with a REAL session factory.

    The factory is not decoration: the snapshot has to commit in its own transaction before the first
    Plex write, so passing a stub here would test a path production does not take.
    """
    return transfer_watch_history(
        session,
        sessions=_factory_for(session),
        from_user_id=1,
        to_user_id=2,
        plex=plex,
        source_token="ADMIN",
        target_token="TARGET",
        **kw,
    )


def _factory_for(session):
    """A REAL factory over the same database file, so the snapshot commits independently.

    Handing back the caller's own session was the easy version and it tested nothing: `take_snapshot`
    committing the caller's transaction would have passed identically, which is precisely the bug the
    parameter exists to prevent. The "it would deadlock" justification was also wrong — measured, a
    separate connection committing while the caller holds an open read completes in about a
    millisecond, because WAL plus `busy_timeout` (`db/session.py`) is what makes it safe.
    """
    return make_session_factory(session.get_bind())


def undo(session, plex, snapshot_id: int, **kw):
    """`undo_transfer` of one snapshot on the target account, with the same real factory as `replicate`, committed."""
    report = undo_transfer(
        session,
        sessions=_factory_for(session),
        snapshot_id=snapshot_id,
        plex=plex,
        target_token="TARGET",
        **kw,
    )
    session.commit()
    return report
