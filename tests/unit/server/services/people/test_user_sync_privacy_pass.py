"""Which roster changes queue a share-filter pass, and where the sync's database work runs."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from shortlist.engine.clients.plextv import PlexTvUser
from shortlist.engine.models import FilterSnapshot, UserType
from shortlist.server.db.adapters import DbSnapshotStore
from shortlist.server.db.models import Event, Job, Server, User
from shortlist.server.services import jobs
from shortlist.server.services.people import user_sync
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.sse import EventBus
from shortlist.server.settings_store import PEOPLE_JOINED_KEY, SettingsStore

OWNER_ID = 900
SARAH_ID = 901
OLD_ADMIN_ID = 902


def _account(plex_id: int, name: str, **fields) -> PlexTvUser:
    account = PlexTvUser(
        id=plex_id,
        username=name,
        user_type=UserType.SHARED,
        home=False,
        restricted=False,
        protected=False,
        on_server=True,
    )
    return replace(account, **fields)


@pytest.fixture
def world(threaded_sessions, tmp_path, monkeypatch):
    """A linked server whose plex.tv roster is whatever the test puts in `roster`."""
    secrets = SecretBox(tmp_path)
    with threaded_sessions() as session:
        SettingsStore(session, secrets).set("plex.token", "owner-token")
        session.add(Server(machine_id="m1", url="http://plex:32400", owner_account_id=OWNER_ID))
        session.commit()
    roster: list[PlexTvUser] = []
    unread_profiles: set[int] = set()

    class FakePlexTv:
        def __init__(self, token, machine_id):
            pass

        def list_users(self):
            return list(roster)

        def home_profile_known(self, plex_account_id):
            return plex_account_id not in unread_profiles

    drained: list[bool] = []

    async def fake_run_pending(state, *, leave):
        drained.append(True)
        return 0

    monkeypatch.setattr(user_sync, "PlexTvClient", FakePlexTv)
    monkeypatch.setattr(user_sync, "plextv_account", lambda token, client_id: {"id": OWNER_ID, "username": "admin"})
    monkeypatch.setattr(jobs, "run_pending", fake_run_pending)
    state = SimpleNamespace(sessions=threaded_sessions, secrets=secrets, bus=EventBus(), client_id="c1")
    return SimpleNamespace(
        state=state, roster=roster, sessions=threaded_sessions, drained=drained, unread_profiles=unread_profiles
    )


def _person(sessions, plex_id: int, name: str, **fields) -> None:
    with sessions() as session:
        session.add(User(plex_account_id=plex_id, username=name, slug=name, **fields))
        session.commit()


def _queued(sessions) -> list[str]:
    with sessions() as session:
        return [job.kind for job in session.query(Job).order_by(Job.id)]


def _known_owner(sessions) -> None:
    _person(sessions, OWNER_ID, "admin", user_type=UserType.OWNER.value)


def _sync(world) -> dict:
    return asyncio.run(user_sync.sync_users_from_state(world.state))


@pytest.mark.parametrize(
    "gone",
    [{"departed_at": datetime(2026, 1, 1, tzinfo=UTC)}, {"removed_at": datetime(2026, 1, 2, tzinfo=UTC)}],
    ids=["marked-gone", "filed-away"],
)
def test_someone_who_comes_back_gets_a_filter_pass_at_once(world, gone):
    _known_owner(world.sessions)
    _person(world.sessions, SARAH_ID, "sarah", **gone)
    world.roster.append(_account(SARAH_ID, "sarah"))

    _sync(world)

    assert _queued(world.sessions) == ["privacy.sync"]
    assert world.drained == [True]


def test_a_previous_owner_still_on_the_share_gets_a_filter_pass_at_once(world):
    _known_owner(world.sessions)
    _person(world.sessions, OLD_ADMIN_ID, "old-admin", user_type=UserType.OWNER.value)
    world.roster.append(_account(OLD_ADMIN_ID, "old-admin"))

    _sync(world)

    assert _queued(world.sessions) == ["privacy.sync"]


def test_someone_leaving_and_someone_joining_cost_one_pass_after_the_cleanup(world):
    _known_owner(world.sessions)
    _person(world.sessions, SARAH_ID, "sarah", enabled=True)
    world.roster.append(_account(903, "newcomer"))

    _sync(world)

    assert _queued(world.sessions) == ["user.cleanup", "privacy.sync"]
    with world.sessions() as session:
        reason = session.query(Job).filter_by(kind="privacy.sync").one().payload["reason"]
    assert "sarah" in reason
    assert "1 account" in reason


def test_a_roster_with_nothing_new_queues_nothing(world):
    _known_owner(world.sessions)
    _person(world.sessions, SARAH_ID, "sarah")
    world.roster.append(_account(SARAH_ID, "sarah"))

    _sync(world)

    assert _queued(world.sessions) == []


def test_the_roster_is_saved_off_the_event_loop(world, monkeypatch):
    threads: list[int] = []
    real = user_sync._sync_owner

    def spy(*args, **kwargs):
        threads.append(threading.get_ident())
        return real(*args, **kwargs)

    monkeypatch.setattr(user_sync, "_sync_owner", spy)

    _sync(world)

    assert threads and threads[0] != threading.get_ident()


def _auto_enable(world, on: bool) -> None:
    with world.sessions() as session:
        SettingsStore(session, world.state.secrets).set("users.auto_enable", on)


def _saved(world, plex_id: int) -> tuple[bool, list[dict]]:
    """Whether that account is switched on, and the hand-switch audit rows written for anyone."""
    with world.sessions() as session:
        enabled = session.query(User).filter_by(plex_account_id=plex_id).one().enabled
        return enabled, [event.message for event in session.query(Event).filter_by(scope="users.update")]


def _snapshot(world, plex_id: int, name: str, *, can_have_rows: bool = True) -> None:
    """What a privacy pass does for an account it has not seen, before writing its share filter."""
    DbSnapshotStore(world.sessions).save(
        FilterSnapshot(
            plex_account_id=plex_id,
            username=name,
            taken_at=datetime(2026, 1, 1, tzinfo=UTC),
            filters={},
            can_have_rows=can_have_rows,
        )
    )


def _joined(world) -> dict:
    """The new people counted for the `person.joined` alert."""
    with world.sessions() as session:
        return SettingsStore(session).get(PEOPLE_JOINED_KEY) or {}


@pytest.mark.parametrize("on", [True, False])
def test_an_account_first_seen_by_a_privacy_pass_follows_the_setting_and_keeps_it_through_the_sync(world, on):
    _known_owner(world.sessions)
    _auto_enable(world, on)
    world.roster.append(_account(SARAH_ID, "sarah"))

    _snapshot(world, SARAH_ID, "sarah")
    enabled, audit = _saved(world, SARAH_ID)

    assert enabled is on
    assert [(row["field"], row["before"], row["after"], row["actor"]) for row in audit] == (
        [("enabled", False, True, {"via": "users.auto_enable"})] if on else []
    )

    _sync(world)

    assert _saved(world, SARAH_ID) == (on, audit)
    assert _joined(world) == {"on" if on else "off": 1}


def test_an_account_first_seen_by_the_sync_is_switched_on_but_the_owner_is_not(world):
    _auto_enable(world, True)
    world.roster.append(_account(SARAH_ID, "sarah"))

    _sync(world)

    enabled, audit = _saved(world, SARAH_ID)
    assert enabled is True
    assert [row["slug"] for row in audit] == ["sarah"]
    assert _saved(world, OWNER_ID)[0] is False
    assert _joined(world) == {"on": 1}


KID = {"user_type": UserType.MANAGED, "home": True, "restricted": True}


@pytest.mark.parametrize(
    ("fields", "profile_known", "on"),
    [
        ({"on_server": False}, True, False),
        ({**KID, "restriction_profile": "older_kid"}, True, False),
        (KID, False, False),
        (KID, True, True),
    ],
    ids=["friend-without-this-server", "restriction-profile", "profile-not-read", "managed-without-a-profile"],
)
def test_the_sync_switches_on_only_someone_who_can_have_rows(world, fields, profile_known, on):
    _known_owner(world.sessions)
    _auto_enable(world, True)
    world.roster.append(_account(SARAH_ID, "sarah", **fields))
    if not profile_known:
        world.unread_profiles.add(SARAH_ID)

    _sync(world)

    assert _saved(world, SARAH_ID)[0] is on
    assert _joined(world) == ({"on": 1} if on else {})


def test_a_privacy_pass_leaves_off_someone_who_cannot_have_rows(world):
    _auto_enable(world, True)

    _snapshot(world, SARAH_ID, "sarah", can_have_rows=False)

    assert _saved(world, SARAH_ID) == (False, [])
    assert _joined(world) == {}


@pytest.mark.parametrize(
    "before",
    [{}, {"departed_at": datetime(2026, 1, 1, tzinfo=UTC)}, {"removed_at": datetime(2026, 1, 2, tzinfo=UTC)}],
    ids=["switched-off", "came-back", "removed-and-came-back"],
)
def test_someone_already_saved_as_off_stays_off(world, before):
    _known_owner(world.sessions)
    _person(world.sessions, SARAH_ID, "sarah", enabled=False, **before)
    _auto_enable(world, True)
    world.roster.append(_account(SARAH_ID, "sarah"))

    _snapshot(world, SARAH_ID, "sarah")
    _sync(world)

    assert _saved(world, SARAH_ID) == (False, [])
