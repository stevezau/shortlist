"""A world of rows and shares on the fake Plex, and the run step the group label tests drive it with."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from unittest.mock import MagicMock

import pytest

from shortlist.engine import group_labels
from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.engine.context import EngineContext, MemoryFlushDebt
from shortlist.engine.delivery import row_marker
from shortlist.engine.models import FLUSH_GAP_S, EngineConfig, RunReport, UserProfile, UserType
from shortlist.engine.privacy import group_excludes, row_group_labels, row_groups_of
from tests.fakes.fake_plex import (
    FakeCollection,
    FakePlexState,
    make_fake_plex,
    make_fake_plextv,
    redirect_plextv,
    seed_state,
)
from tests.fakes.file_stores import FileSnapshotStore
from tests.uvicorn_thread import UvicornThread

CODES = {201: 1, 202: 2, 203: 3}


NAMES = {201: "sarah", 202: "mike", 203: "jess"}


ROW_KEYS = {201: 9001, 202: 9002, 203: 9003}


class World:
    def __init__(self, state: FakePlexState, pms_url: str, clock: list[float], tmp_path):
        self.state, self.url, self.clock, self.tmp_path = state, pms_url, clock, tmp_path

    def ctx(
        self,
        *,
        dry_run: bool = False,
        flush: bool = True,
        verified: tuple[int, ...] = (),
        debt: MemoryFlushDebt | None = None,
    ) -> EngineContext:
        plex = PlexClient(self.url, self.state.owner_token)
        ctx = EngineContext(
            config=EngineConfig(
                dry_run=dry_run,
                group_labels=True,
                filter_flush_gap_s=FLUSH_GAP_S if flush else 0.0,
                filter_apply_wait_s=10.0,
            ),
            plex=plex,
            plextv=PlexTvClient(self.state.owner_token, plex.machine_id, min_write_interval=0.0),
            tmdb=MagicMock(),
            history_source=MagicMock(),
            curator=MagicMock(),
            snapshots=FileSnapshotStore(self.tmp_path / "snapshots"),
            flush_debt=debt or MemoryFlushDebt(),
        )
        ctx.known_slugs = dict(NAMES)
        ctx.group_codes = dict(CODES)
        ctx.group_verified = {a: CODES[a] for a in verified}
        ctx.pms_for_user = lambda user: PlexClient(self.url, f"server-{user.plex_account_id}")
        ctx.clock = lambda: self.clock[0]
        ctx.sleep = lambda seconds: self.clock.__setitem__(0, self.clock[0] + seconds)
        return ctx

    def profile(self, account_id: int) -> UserProfile:
        code = CODES[account_id]
        return UserProfile(
            username=NAMES[account_id],
            plex_account_id=account_id,
            user_type=UserType.SHARED,
            group_code=code,
        )

    def filter_of(self, account_id: int, name: str = "filterMovies") -> str:
        return self.state.users[account_id].filters[name]

    def foreign_rows_visible_to(self, viewer: int, *, lists_own_row: bool = True) -> set[int]:
        """What the account lists on the fake PMS right now. An absence is only evidence when the read ran, so it
        must at least list its own row (an account with no code excludes the pair, which hides its own row too:
        then the libraries it can list stand in)."""
        client = PlexClient(self.url, f"server-{viewer}")
        seen = client.visible_collection_keys()
        if lists_own_row:
            assert ROW_KEYS[viewer] in seen, f"the read as account {viewer} listed nothing of its own: {seen}"
        else:
            assert client.sections(), "the read as the account listed no library"
        return {owner for owner in NAMES if owner != viewer and ROW_KEYS[owner] in seen}

    def titles(self) -> list[str]:
        return [c.title for c in self.state.collections.values()]


@pytest.fixture(scope="module")
def _fake_servers():
    """The fake PMS and plex.tv for the whole module. They read `state` on every request, so `world` resets it in
    place rather than paying two server start-ups and shutdowns per test."""
    state = seed_state()
    servers = [UvicornThread(make_fake_plex(state)).start(), UvicornThread(make_fake_plextv(state)).start()]
    patches = pytest.MonkeyPatch()
    redirect_plextv(patches, servers[1].url)
    # The waits between two trims (45 s for the canary) are faked here, so a list read before them would still count
    # as fresh.
    patches.setattr("shortlist.engine.clients.plextv.CURRENT_USERS_REUSE_S", 0.0)
    yield state, servers[0].url
    patches.undo()
    for server in servers:
        server.stop()


@pytest.fixture
def world(_fake_servers, tmp_path):
    state, pms_url = _fake_servers
    state.__dict__.clear()
    state.__dict__.update(seed_state().__dict__)
    state.users.pop(204)
    clock = [1000.0]
    state.clock = lambda: clock[0]
    state.write_gap_s = FLUSH_GAP_S
    for account_id, code in CODES.items():
        state.collections[ROW_KEYS[account_id]] = FakeCollection(
            rating_key=ROW_KEYS[account_id],
            title=f"Row of {NAMES[account_id]}" + row_marker(account_id),
            section_id=1,
            labels=["Shortlist", f"Shortlist_{NAMES[account_id]}", *(x.capitalize() for x in row_group_labels(code))],
        )
        others = {f"Shortlist_{n}" for a, n in NAMES.items() if a != account_id}
        excludes = f"label!={','.join(sorted(group_excludes(code) | others))}"
        state.users[account_id].filters.update({"filterMovies": excludes, "filterTelevision": excludes})
    return World(state, pms_url, clock, tmp_path)


def _run_step(
    world: World,
    ctx: EngineContext,
    profiles: list[UserProfile],
    report: RunReport,
    *,
    after_read: Callable[[], None] | None = None,
) -> bool:
    """Verify and trim as a run does. `after_read` changes the server once the engine has read its rows."""
    roster = {u.id: u for u in ctx.plextv.list_users()}
    ctx.plex.invalidate_collections_cache()
    owned = ctx.plex.owned_collections()
    if after_read is not None:
        after_read()
    return group_labels.verify_and_trim(ctx, profiles, roster, owned, row_groups_of(owned.values()), report)


def _report() -> RunReport:
    return RunReport(started_at=datetime.now(UTC))
