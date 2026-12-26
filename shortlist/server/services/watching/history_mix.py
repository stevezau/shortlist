"""What one row's AI web search is told of one person's history this week (#152)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from shortlist.engine.models import EngineConfig, RowSpec, Seed, TitleKey, UserProfile
from shortlist.engine.rows.seeds import PreviewSeeds, RowSeeds
from shortlist.engine.rows.targets import target_sections
from shortlist.engine.watching.history import WatchKey, group_watches
from shortlist.server.db.models import Collection, User
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.settings_store import SettingsStore


class NotFoundError(LookupError):
    """The row or the person asked about does not exist."""


def _item(seed: Seed, years: dict[WatchKey, int | None]) -> dict:
    return {
        "title": seed.title,
        "year": years.get(TitleKey(seed.tmdb_id, seed.media_type)),
        "media_type": seed.media_type.value,
        "tmdb_id": seed.tmdb_id,
    }


def _library_spec(seeds: RowSeeds, spec: RowSpec, sections: list, section_key: str) -> RowSpec:
    """The spec a run picks ``section_key``'s copy of the row from (`RowSeeds.library_groups`), else ``spec``."""
    for part, targets in seeds.library_groups(spec, target_sections(sections, spec)):
        if any(str(section.key) == section_key for section in targets):
            return part
    return spec


def row_history_mix(
    session: Session,
    secrets,
    *,
    profile_for: Callable[[Session, int], UserProfile],
    config_for: Callable[..., EngineConfig],
    libraries_for: Callable[[], list],
    user_id: int,
    collection_id: int,
    section_key: str = "",
    now: datetime | None = None,
) -> dict:
    """The recent, favourite and older titles a row's web search would use for this person this week.

    Read through the run's own rules (`RowSeeds`) over the row and settings a run would build
    (`config_for`), from a live history read. With ``section_key``, the titles that library's copy of the
    row searches: a row filling several libraries of one type seeds each from its own watches (#162). A row
    that would not widen (no AI web search, a single-title seed budget, or a shared row) reports no
    favourites or older titles.

    Raises:
        NotFoundError: The row or the person does not exist.
        RuntimeError: Plex is not configured, or the history could not be read.
    """
    row = session.get(Collection, collection_id)
    user = session.get(User, user_id)
    if row is None:
        raise NotFoundError("row not found")
    if user is None:
        raise NotFoundError("user not found")
    slug = row.slug
    # A dry run naming the row, so a switched-off row has a spec too. Nothing is run.
    cfg = config_for(session, SettingsStore(session, secrets), dry_run=True, collection_ids=[collection_id])
    spec = next(s for s in cfg.rows if s.slug == slug)

    profile = profile_for(session, user_id)
    # The history read carries none, and a person's own counts for this row beat the row's.
    profile.row_overrides = ContextBuilder.row_overrides(session).get(user_id, {})
    seeds = PreviewSeeds(user=profile, cfg=cfg, resolve=lambda item: item.tmdb_id, moment=now or datetime.now(UTC))
    if section_key:
        spec = _library_spec(seeds, spec, libraries_for(), section_key)
    wide = not spec.shared and seeds.uses_wide_taste(spec)
    favourites = seeds.effective_favourite_count(spec) if wide else 0
    older = seeds.effective_older_count(spec) if wide else 0
    recent = seeds.seeds_for(spec)[: seeds.effective_recent_count(spec)]
    mix = seeds.taste_for(spec) if wide else None
    years = {
        key: next((w.year for w in copies if w.year is not None), None)
        for key, copies in group_watches(profile.history).items()
    }
    return {
        "recent": [_item(s, years) for s in recent],
        "favourites": [_item(s, years) for s in mix.favourite_seeds[:favourites]] if mix else [],
        "older": [_item(s, years) for s in mix.older_seeds[:older]] if mix else [],
        "favourite_count": favourites,
        "older_count": older,
    }
