"""The pipeline tests' `ctx` fixture (a mocked Plex server with one Movies library), and helpers for it."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import shortlist.engine.picking.picker as picker_mod
import shortlist.engine.pipeline as pipeline_mod
from shortlist.engine.clients.plextv import FilterWriteRefused
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    ArrTarget,
    EngineConfig,
    MediaType,
    RequestConfig,
    RequestReport,
    RowSpec,
    RunReport,
    UserProfile,
    UserRunReport,
    UserType,
)
from shortlist.engine.rows.pools import RowPolicy, rating_key_resolver
from shortlist.engine.rows.requested import RequestedTitle, RequestLedger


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

    def spy(candidates, k, **kwargs):
        calls.append(list(candidates))
        return real(candidates, k, **kwargs)

    monkeypatch.setattr(picker_mod, "build_picks", spy)
    return calls


def _policy(ctx: EngineContext, user: UserProfile, *, specs: list[RowSpec] | None = None) -> RowPolicy:
    """A `RowPolicy` over an empty library, with no rows unless `specs` names them, for calling one policy
    method directly."""
    return RowPolicy(
        ctx=ctx,
        user=user,
        cfg=ctx.config,
        specs=specs or [],
        library_index={},
        report=MagicMock(),
        resolve=rating_key_resolver({}),
    )


def _serve_libraries(ctx: EngineContext, *sections: MagicMock) -> None:
    """Make these the server's libraries; the first of each type is that type's library."""
    ctx.plex.sections.return_value = list(sections)
    by_type: dict[MediaType, MagicMock] = {}
    for section in sections:
        by_type.setdefault(MediaType(section.type), section)
    ctx.plex.sections_by_type.return_value = by_type


def radarr_requests(**options) -> RequestConfig:
    """Requests switched on, sending films to a Radarr that nothing answers."""
    target = ArrTarget(url="http://radarr.test", api_key="k", quality_profile_id=1, root_folder="/m")
    return RequestConfig(enabled=True, radarr=target, **options)


def capture_demand(monkeypatch, report: RequestReport | None = None) -> dict:
    """Stand in for the request pass. The dict fills with `demand` and the keywords it was called with."""
    captured: dict = {}
    answer = report if report is not None else RequestReport()

    def request_missing(cfg, tmdb, demand, **kwargs):
        captured.update(kwargs, demand=demand)
        return answer

    monkeypatch.setattr(pipeline_mod.requests_mod, "request_missing", request_missing)
    return captured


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


def _requests_spec(slug: str = "asked", **kw) -> RowSpec:
    return RowSpec(slug=slug, name_template="{library_name} you asked for", size=5, requests_row=True, **kw)


def _ledger(
    *tmdb_ids: int, complete: bool = True, person: int = 100, media_type: MediaType = MediaType.MOVIE
) -> RequestLedger:
    at = datetime.now(UTC) - timedelta(days=1)  # inside the row's 90-day window, whatever today is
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
