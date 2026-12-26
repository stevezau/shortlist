"""What the `test_engine_vs_fake_*.py` files share: the fake servers, clients for them, the engine context and
the roster."""

from __future__ import annotations

import re

import pytest

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.context import EngineContext
from shortlist.engine.curator import NullCurator
from shortlist.engine.models import EngineConfig as _EngineConfig
from shortlist.engine.models import UserProfile, UserType
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.watching.history import ShareTokenWatchSource
from tests.conftest import MemorySnapshotStore
from tests.fakes.fake_plex import (
    FakeHistoryEntry,
    FakePlexState,
    make_fake_plex,
    make_fake_plextv,
    redirect_plextv,
    seed_state,
)
from tests.fakes.fake_tmdb import make_fake_tmdb
from tests.uvicorn_thread import UvicornThread


def EngineConfig(**kwargs) -> _EngineConfig:
    """The engine config with no share-filter waits: the engine defaults are a real server's 30 s and 45 s."""
    return _EngineConfig(filter_flush_gap_s=0.0, filter_apply_wait_s=0.0, **kwargs)


def clients(state: FakePlexState, pms_url: str) -> tuple[PlexClient, PlexTvClient]:
    """The owner's clients for the fake PMS and plex.tv."""
    plex = PlexClient(pms_url, state.owner_token)
    return plex, PlexTvClient(state.owner_token, plex.machine_id, min_write_interval=0.0)


def engine_ctx(
    state: FakePlexState,
    plex: PlexClient,
    plextv: PlexTvClient,
    config: _EngineConfig,
    **collaborators,
) -> EngineContext:
    """A context as the server wires one; `collaborators` adds to or replaces the `EngineContext` fields."""
    defaults = {
        "tmdb": TmdbClient("test-key"),
        "history_source": ShareTokenWatchSource(plex, plextv, owner_token=state.owner_token),
        "curator": NullCurator(),
        "snapshots": MemorySnapshotStore(),
    }
    return EngineContext(config=config, plex=plex, plextv=plextv, **defaults | collaborators)


def roster(plextv: PlexTvClient, *, home_as: UserType = UserType.SHARED, **profile_fields) -> list[UserProfile]:
    """Everyone plex.tv lists, as the server hands them to the engine: in account order, without accounts that
    have a restriction profile.

    `home_as` is the type a Home account gets; `profile_fields` are set on every profile.
    """
    return [
        UserProfile(
            username=u.username,
            plex_account_id=u.id,
            user_type=home_as if u.home else UserType.SHARED,
            **profile_fields,
        )
        for u in sorted(plextv.list_users(), key=lambda u: u.id)
        if not u.restriction_profile
    ]


_COLLECTION_KEY = re.compile(r"/library/collections/(\d+)")


def collection_id_from_hub(hub: dict) -> int | None:
    """Collection id behind a Home hub, or None for non-collection hubs — so a test can assert which
    of a user's rows are (in)visible on their own Home."""
    match = _COLLECTION_KEY.search(str(hub.get("key") or hub.get("hubKey") or ""))
    return int(match.group(1)) if match else None


@pytest.fixture(scope="module")
def _fake_servers():
    """Three live fake servers for the whole module, with the engine's absolute URLs pointed at them.

    The servers read `state` on every request, so `fakes` resets it in place rather than paying
    three server start-ups and shutdowns per test.
    """
    state = seed_state()
    tmdb_app = make_fake_tmdb(state)
    servers = [
        UvicornThread(make_fake_plex(state)).start(),
        UvicornThread(make_fake_plextv(state)).start(),
        UvicornThread(tmdb_app).start(),
    ]
    pms, plextv, tmdb = servers
    patches = pytest.MonkeyPatch()
    redirect_plextv(patches, plextv.url)
    patches.setattr("shortlist.engine.clients.tmdb.API", tmdb.url)
    yield state, pms.url, tmdb_app
    patches.undo()
    for server in servers:
        server.stop()


@pytest.fixture
def fakes(_fake_servers):
    """The seeded state, as `seed_state` builds it, behind the module's fake servers."""
    state, pms_url, tmdb_app = _fake_servers
    state.__dict__.clear()
    state.__dict__.update(seed_state().__dict__)
    tmdb_app.state.tv_status = "ok"
    return state, pms_url, tmdb_app


def _watch(state: FakePlexState, account_id: int, rating_key: int) -> None:
    """Record that an account watched a title (used to create shared-history overlap in tests)."""
    state.history.append(FakeHistoryEntry(account_id=account_id, rating_key=rating_key, viewed_at=1_752_100_000))


def _run(state, plex, plextv, rows) -> tuple:
    ctx = engine_ctx(
        state,
        plex,
        plextv,
        EngineConfig(row_size=12, min_history=5, candidates_pre_rank=40, max_seeds=12, rows=rows),
    )
    users = roster(plextv)
    return ctx, users, engine_run(ctx, users)
