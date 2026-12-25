"""The pipeline tests' `ctx` fixture (a mocked Plex server with one Movies library), and helpers for it."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import shortlist.engine.picker as picker_mod
from shortlist.engine.clients.plextv import FilterWriteRefused
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    EngineConfig,
    MediaType,
    RowSpec,
    RunReport,
    UserProfile,
    UserRunReport,
    UserType,
)
from shortlist.engine.requests_row import RequestedTitle, RequestLedger
from tests.conftest import MemorySnapshotStore, fake_media_item, make_watched


def _ranked(items: list[dict], affinity: float = 1.0) -> list[tuple[dict, float]]:
    """`TmdbClient.suggestions` returns (item, affinity) pairs. Tests using this don't exercise
    affinity, so everything sits at the neutral top-of-list 1.0."""
    return [(item, affinity) for item in items]


def spy_build_picks(monkeypatch) -> list[list]:
    """Record the candidate pools handed to ``picker.build_picks`` — the code-based pick-selection
    step. Returns one entry per call: the candidate list
    that row+library was offered. ``build_picks`` still runs for real, so the picks are unchanged.
    """
    calls: list[list] = []
    real = picker_mod.build_picks

    def spy(candidates, k):
        calls.append(list(candidates))
        return real(candidates, k)

    monkeypatch.setattr(picker_mod, "build_picks", spy)
    return calls


def label_collections(ctx: EngineContext) -> None:
    """Make the fake server remember the labels each new collection is stored under, so promotion and the
    privacy sync — which enumerate a person's rows by label — find the rows a run creates."""
    by_label: dict[str, object] = {}

    def stored_label(collection, label, *, extra=None, required=()):
        by_label[label.lower()] = collection
        if extra is not None:
            # The constant label goes on in the same write on a new row; dropping it would show fewer
            # labelled rows than the real client produces.
            by_label[extra.lower()] = collection
        return label.replace("shortlist", "Shortlist", 1)

    ctx.plex.stored_label.side_effect = stored_label
    ctx.plex.create_collection.side_effect = lambda section, title, items: MagicMock(items=items, title=title)
    ctx.plex.find_owned_collections.side_effect = lambda section, label: (
        [by_label[label.lower()]] if label.lower() in by_label else []
    )


def own_one_row(ctx: EngineContext) -> None:
    """Give the server one existing collection. Without it promotion has nothing to promote, and
    `promote.assert_not_called()` passes however broken the gate is."""
    existing = MagicMock()
    existing.title = "✨ Picked for You"
    existing.items.return_value = []
    ctx.plex.find_owned_collections.return_value = [existing]


def refuse_writes_for(mock_plextv, account_id: int) -> None:
    """plex.tv answers 422 for this account and keeps every other account's write."""
    keep = mock_plextv.update_user_filters.side_effect

    def write(target, fields):
        if target == account_id:
            raise FilterWriteRefused(f"plex.tv rejected the share-filter update for account {target}: HTTP 422")
        keep(target, fields)

    mock_plextv.update_user_filters.side_effect = write


def shared_sarah() -> UserProfile:
    return UserProfile(username="sarah", plex_account_id=100, user_type=UserType.SHARED, slug="sarah")


def run_report(*users: UserRunReport) -> RunReport:
    """The report of a run in progress, holding these people (none by default)."""
    return RunReport(started_at=datetime.now(UTC), users=list(users))


def sarah_run_report() -> RunReport:
    return run_report(UserRunReport(username="sarah", slug="sarah"))


def placement_ctx(place_rows) -> SimpleNamespace:
    """The little of the engine context `_apply_placement` reads, with ``place_rows`` as the shelf write."""
    return SimpleNamespace(
        plex=SimpleNamespace(place_rows=place_rows), config=EngineConfig(dry_run=False), write_lock=threading.Lock()
    )


@pytest.fixture
def ctx(engine_config: EngineConfig, mock_plextv, mock_tmdb, mock_curator) -> EngineContext:
    plex = MagicMock()
    movie_section = MagicMock()
    movie_section.type = "movie"
    movie_section.title = "Movies"  # fills {library_name} in the default row title
    plex.sections.return_value = [movie_section]
    plex.sections_by_type.return_value = {MediaType.MOVIE: movie_section}
    movie_section.collections.return_value = []
    # Library: watched item 900 (ratingKey 999) + candidates 10 and 20.
    plex.build_library_index.return_value = {900: 999, 10: 1010, 20: 1020}
    plex.owned_collections.return_value = {}
    plex.find_owned_collections.return_value = []  # delivery finds by title; promotion enumerates rows
    # `extra` is the constant `shortlist` label, which now rides along in the SAME write on a
    # newly created row (one PUT instead of two).
    plex.stored_label.side_effect = lambda collection, label, *, extra=None, required=(): label.replace(
        "shortlist", "Shortlist", 1
    )
    # (items, missing) — the real client reports what Plex no longer has, because a partial batch
    # omits dead keys silently and delivery must not claim it delivered them.
    plex.fetch_items.side_effect = lambda keys: ([fake_media_item(k, f"item{k}") for k in keys], [])

    history = MagicMock()
    history.fetch.return_value = [make_watched("Fargo", days_ago=i, rating_key=999) for i in range(1, 5)]

    # (item, affinity) pairs — see TmdbClient.suggestions. Affinity is not exercised here, so both sit at
    # the neutral top-of-list 1.0.
    mock_tmdb.suggestions.return_value = [
        ({"id": 10, "title": "Candidate Ten", "genre_ids": [], "vote_average": 8.0}, 1.0),
        ({"id": 20, "title": "Candidate Twenty", "genre_ids": [], "vote_average": 7.0}, 1.0),
    ]
    mock_tmdb.genre_names.return_value = {}

    def put(account_id, fields):
        for u in mock_plextv.users:
            if u.id == account_id:
                u.filters.update(fields)

    mock_plextv.update_user_filters.side_effect = put

    return EngineContext(
        config=engine_config,
        plex=plex,
        plextv=mock_plextv,
        tmdb=mock_tmdb,
        history_source=history,
        curator=mock_curator,
        snapshots=MemorySnapshotStore(),
    )


def _requests_spec(slug: str = "asked", **kw) -> RowSpec:
    return RowSpec(slug=slug, name_template="{library_name} you asked for", size=5, requests_row=True, **kw)


def _ledger(
    *tmdb_ids: int, complete: bool = True, person: int = 100, media_type: MediaType = MediaType.MOVIE
) -> RequestLedger:
    at = datetime(2026, 9, 27, tzinfo=UTC)
    return RequestLedger(
        titles=[
            RequestedTitle(
                tmdb_id=t,
                media_type=media_type,
                plex_account_id=person,
                requested_at=at,
                landed_at=at,
                on_disk=True,
                seasons_landed=True,
                found_in=("overseerr",),
            )
            for t in tmdb_ids
        ],
        complete=complete,
    )
