"""What `test_engine_vs_fake.py` builds over and over: clients for the fake servers, the engine context and
the roster."""

from __future__ import annotations

from pathlib import Path

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.plextv import PlexTvClient
from shortlist.engine.clients.tmdb import TmdbClient
from shortlist.engine.context import EngineContext
from shortlist.engine.curator import NullCurator
from shortlist.engine.history import ShareTokenWatchSource
from shortlist.engine.models import EngineConfig as _EngineConfig
from shortlist.engine.models import UserProfile, UserType
from tests.fakes.fake_plex import FakePlexState
from tests.fakes.file_stores import FileSnapshotStore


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
    tmp_path: Path,
    config: _EngineConfig,
    **collaborators,
) -> EngineContext:
    """A context as the server wires one; `collaborators` adds to or replaces the `EngineContext` fields."""
    defaults = {
        "tmdb": TmdbClient("test-key"),
        "history_source": ShareTokenWatchSource(plex, plextv, owner_token=state.owner_token),
        "curator": NullCurator(),
        "snapshots": FileSnapshotStore(tmp_path / "snapshots"),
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
