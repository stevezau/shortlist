"""A stored row as the API reports it."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from sqlalchemy import func
from sqlalchemy.orm import Session

import shortlist.server.services.runs.context_builder as context_builder
from shortlist.engine.models import (
    row_language_mode_or_inherit,
    row_languages_or_inherit,
    row_monitor_or_inherit,
    row_season_count_or_inherit,
)
from shortlist.engine.rows.settings import row_shown_today
from shortlist.engine.themes import seasons as seasons_mod
from shortlist.server.db.models import (
    DEFAULT_SLUG,
    Collection,
    CollectionAudience,
    Delivery,
    PickRow,
    Theme,
    iso_utc,
)
from shortlist.server.services.agents.records import saved_film_titles
from shortlist.server.services.report_service import last_delivered
from shortlist.server.services.rows import poster_service
from shortlist.server.services.rows.views import ai_instructions_view, live_avoid_rows, row_display_name


def poster_view(session: Session, collection: Collection) -> dict:
    """The row's poster config for the editor — never the image bytes, just what's set plus whether an
    image is viewable (so the editor/row card can show a thumbnail via the image endpoint).

    A "text" poster is always renderable; "upload"/"ai" report an image only when one is stored/cached.
    """
    cfg = collection.poster or {}
    mode = (cfg.get("mode") or "").strip()
    image_version = None
    if mode == "upload":
        image_version = poster_service.upload_version(session, collection.id)
        has_image = image_version is not None
    elif mode == "text":
        has_image = not poster_service.title_unreadable(cfg.get("title") or "")
    elif mode == "ai":
        has_image = poster_service.has_preview(
            session, mode, cfg.get("title") or "", cfg.get("subtitle") or "", cfg.get("style") or ""
        )
    else:
        has_image = False
    return {
        "mode": mode,
        "title": cfg.get("title") or "",
        "subtitle": cfg.get("subtitle") or "",
        "style": cfg.get("style") or "",
        "has_image": has_image,
        "image_version": image_version,
    }


def season_window_view(window: seasons_mod.SeasonWindow | None) -> dict | None:
    if window is None:
        return None
    return {
        "slug": window.season.slug,
        "name": window.season.name,
        "emoji": window.season.emoji,
        "starts": window.starts.isoformat(),
        "ends": window.ends.isoformat(),
    }


def season_status(collection: Collection, now: datetime, *, catalogue: seasons_mod.Catalogue) -> dict | None:
    """Which season a seasonal row shows today and which comes next, on the server's clock; None if not seasonal."""
    if not collection.seasons:
        return None
    args = (list(collection.seasons), collection.season_lead_days, collection.season_after_days, now.date())
    showing = seasons_mod.shown_on(*args, catalogue=catalogue)
    if showing is not None:
        # Its last day on screen, which is not its window's end when a following season takes over first.
        showing = replace(showing, ends=seasons_mod.last_shown_day(*args, catalogue=catalogue))
    upcoming = seasons_mod.next_after(*args, catalogue=catalogue)
    return {"showing": season_window_view(showing), "next": season_window_view(upcoming)}


#: How many titles the Rows list's collage shows for a row.
PREVIEW_TITLE_COUNT = 4


def preview_titles(session: Session, slugs: list[str]) -> dict[str, list[dict]]:
    """Up to four titles from each row's most recent delivery, keyed by slug, for the Rows list.

    Read confirmed current delivery snapshots, independently of diagnostic run history. Personal
    titles are deduplicated at their best rank; shared titles retain their delivered order. Picks
    without a matched Plex rating key have no artwork to show and are left out.

    Args:
        session: An open database session.
        slugs: The rows to read.

    Returns:
        slug -> `{"rating_key", "title"}` dicts, best ranked first. A row that never built is absent.
    """
    from shortlist.server.services.rows.delivery_snapshots import current_pick_ids, current_snapshots

    snapshots = current_snapshots(session)
    ids = {pick_id for picks in current_pick_ids(session, snapshots=snapshots).values() for pick_id in picks}
    best_rank = func.min(PickRow.rank)
    per_person = (
        session.query(PickRow.collection_slug, PickRow.rating_key, func.min(PickRow.title), best_rank)
        .filter(PickRow.id.in_(ids), PickRow.collection_slug.in_(slugs), PickRow.rating_key > 0)
        .group_by(PickRow.collection_slug, PickRow.rating_key)
        .order_by(PickRow.collection_slug, best_rank, PickRow.rating_key)
        .all()
    )
    previews: dict[str, list[dict]] = {}
    for slug, rating_key, title, _rank in per_person:
        titles = previews.setdefault(slug, [])
        if len(titles) < PREVIEW_TITLE_COUNT:
            titles.append({"rating_key": rating_key, "title": title})

    for snapshot in snapshots:
        if not snapshot.shared or snapshot.collection_slug not in slugs:
            continue
        titles = previews.setdefault(snapshot.collection_slug, [])
        seen = {pick["rating_key"] for pick in titles}
        for pick in snapshot.picks:
            rating_key = pick.get("rating_key") or 0
            if rating_key <= 0 or rating_key in seen or len(titles) >= PREVIEW_TITLE_COUNT:
                continue
            seen.add(rating_key)
            titles.append({"rating_key": rating_key, "title": pick.get("title") or ""})

    return previews


def rows_on_plex(session: Session, slugs: list[str]) -> set[str]:
    """The rows with a collection on the server now, by the delivery ledger. Switching a row off empties its part."""
    found = session.query(Delivery.collection_slug).filter(
        Delivery.collection_slug.in_(slugs), Delivery.rating_key != 0
    )
    return {slug for (slug,) in found.distinct()}


def serialize_row(
    session: Session,
    collection: Collection,
    now: datetime | None = None,
    *,
    catalogue: seasons_mod.Catalogue,
    previews: dict[str, list[dict]] | None = None,
    delivered: dict[str, datetime] | None = None,
    on_plex: set[str] | None = None,
) -> dict:
    """One row as the API renders it.

    Args:
        session: An open database session.
        collection: The row.
        now: The one clock read for the whole response; read here when omitted.
        catalogue: The season catalogue, for the season status.
        previews: `preview_titles` for a whole list, read once by the caller; read here for this one
            row when omitted.
        delivered: `report_service.last_delivered` for a whole list, read and omitted like `previews`.
        on_plex: `rows_on_plex` for a whole list, read and omitted like `previews`.

    Returns:
        The `CollectionOut` payload.
    """
    # One clock read for everything this row reports about today: the badge and the season status must
    # describe the same day, even for a response built across midnight.
    now = now or context_builder.local_now()
    if previews is None:
        previews = preview_titles(session, [collection.slug])
    if delivered is None:
        delivered = last_delivered(session, [collection.slug])
    if on_plex is None:
        on_plex = rows_on_plex(session, [collection.slug])
    last_built = delivered.get(collection.slug)
    audience_ids = [
        row.user_id for row in session.query(CollectionAudience).filter_by(collection_id=collection.id).all()
    ]
    name = row_display_name(session, collection)
    # An Explore row wears a different theme each period, so only a fixed row has one name to show.
    fixed_theme = (
        session.get(Theme, collection.theme_id)
        if collection.theme_id is not None and (collection.theme_mode or "fixed") != "explore"
        else None
    )
    return {
        "id": collection.id,
        "slug": collection.slug,
        "name": name,
        "preview_titles": previews.get(collection.slug, []),
        "last_delivered_at": None if last_built is None else iso_utc(last_built),
        "on_plex": collection.slug in on_plex,
        "build": collection.build,
        "audience": collection.audience,
        "audience_user_ids": audience_ids,
        "enabled": collection.enabled,
        "schedule": collection.schedule or "",
        "size": collection.size,
        "media": collection.media,
        "sort_order": collection.sort_order,
        # Never ship the DEFAULT row's own column: its title is the global `row.name_template`,
        # already rendered into `name` above. A database written before the API guarded that column
        # still carries a stale value, and the SPA reads `name_template || name` in three places —
        # so the editor would show a title Plex no longer uses, and the rename screen would send it
        # as `old_template`, match nothing, report "renamed 0
        # collections", and leave the next run to build a second collection beside the old one.
        # Neutralising it here rather than in a migration keeps one place responsible for the rule.
        "name_template": "" if collection.slug == DEFAULT_SLUG else collection.name_template,
        "fallback_name": collection.fallback_name or "",
        "description": collection.description or "",
        "sort_title_prefix": collection.sort_title_prefix or "",
        "min_watchers": collection.min_watchers,
        "request_tag": collection.request_tag or "",
        "candidate_sources": list(collection.candidate_sources or []),
        "watched_pct": collection.watched_pct,
        "rewatch": bool(collection.rewatch),
        "rewatch_cooldown_days": collection.rewatch_cooldown_days,
        "requests_row": bool(collection.requests_row),
        "requests_window_days": collection.requests_window_days,
        "requests_tag_pattern": collection.requests_tag_pattern or "",
        "requests_early_refresh": bool(collection.requests_early_refresh),
        "watchlist_row": bool(collection.watchlist_row),
        "trailer_row": bool(collection.trailer_row),
        "titles_from": collection.titles_from or "rows",
        "unstarted_only": bool(collection.unstarted_only),
        "refresh_days": collection.refresh_days,
        "idle_hold_days": collection.idle_hold_days,
        "recency": collection.recency,
        "recent_count": collection.recent_count,
        "favourite_count": collection.favourite_count,
        "older_count": collection.older_count,
        "max_seeds": collection.max_seeds,
        "max_runtime": collection.max_runtime,
        "min_year": collection.min_year,
        "max_year": collection.max_year,
        "min_rating": collection.min_rating,
        "cold_start": collection.cold_start,
        "seed_window": int(collection.seed_window or 1),
        "req_min_rating": collection.req_min_rating,
        "req_min_votes": collection.req_min_votes,
        "req_min_demand": collection.req_min_demand,
        "req_min_year": collection.req_min_year,
        "req_max_year": collection.req_max_year,
        "req_auto_send": collection.req_auto_send,
        "req_auto_min_demand": collection.req_auto_min_demand,
        "req_auto_min_rating": collection.req_auto_min_rating,
        "req_max_per_row": collection.req_max_per_row,
        "req_radarr_quality_profile_id": collection.req_radarr_quality_profile_id,
        "req_radarr_root_folder": collection.req_radarr_root_folder,
        "req_sonarr_quality_profile_id": collection.req_sonarr_quality_profile_id,
        "req_sonarr_root_folder": collection.req_sonarr_root_folder,
        # Not the raw column: a mode this build no longer offers is served as null ("inherits"),
        # which is also what the run does with it. Serving it raw let the editor PATCH it straight
        # back and be refused by the closed-set check, so a row holding a retired mode could not be
        # saved at all — not even renamed.
        "req_sonarr_monitor": row_monitor_or_inherit(collection.req_sonarr_monitor),
        "req_season_count": row_season_count_or_inherit(collection.req_season_count),
        "req_language_mode": row_language_mode_or_inherit(collection.req_language_mode),
        "req_preferred_languages": row_languages_or_inherit(collection.req_preferred_languages),
        "req_min_rating_other": collection.req_min_rating_other,
        "req_skip_library_keys": list(collection.req_skip_library_keys or []) or None,
        "req_auto_user_tag": collection.req_auto_user_tag,
        "pick_order": collection.pick_order or "best",
        "sorted_by": collection.sorted_by,
        "hide_watched": bool(collection.hide_watched),
        "popular_days": collection.popular_days,
        "triggers": list(collection.triggers or []),
        "trigger_gap_minutes": collection.trigger_gap_minutes,
        "placement": collection.placement or "both",
        "show_days": list(collection.show_days or []),
        # Resolved HERE, on the server's clock — the same one the midnight job and Plex follow. A
        # badge computed in the browser reads the admin's timezone, which can disagree with what
        # Plex is actually showing for as long as the offset lasts.
        "shown_today": row_shown_today(
            collection.show_days,
            collection.seasons,
            collection.season_lead_days,
            collection.season_after_days,
            now,
            catalogue=catalogue,
        ),
        "seasons": list(collection.seasons or []),
        "season_lead_days": collection.season_lead_days,
        "season_after_days": collection.season_after_days,
        "season_status": season_status(collection, now, catalogue=catalogue),
        "placement_friends": collection.placement_friends or "both",
        "hub_anchor": collection.hub_anchor or {},
        "library_keys": [str(k) for k in (collection.library_keys or [])],
        "poster": poster_view(session, collection),
        "ai_instructions": ai_instructions_view(collection.prompt),
        "theme_id": collection.theme_id,
        "theme_name": None if fixed_theme is None else fixed_theme.name,
        "theme_emoji": None if fixed_theme is None else fixed_theme.emoji or None,
        "ai_paused": bool(collection.ai_paused),
        "ai_tokens": collection.ai_tokens or 0,
        "theme_mode": collection.theme_mode or "fixed",
        "explore_brief": collection.explore_brief or "",
        "movie_night": bool(collection.movie_night),
        "night_films": saved_film_titles(session, collection.id) if collection.movie_night else [],
        "ends_at": None if collection.ends_at is None else iso_utc(collection.ends_at),
        "agent_prompt": collection.agent_prompt or "",
        "agent_scope": collection.agent_scope or "everyone",
        "agent_tools": list(collection.agent_tools or []),
        "agent_max_steps": collection.agent_max_steps or 10,
        "agent_max_tokens": collection.agent_max_tokens or 150_000,
        "agent_max_searches": collection.agent_max_searches or 6,
        "agent_history": collection.agent_history or 50,
        "agent_ask_missing": bool(collection.agent_ask_missing),
        "agent_changes": list(collection.agent_changes or []),
        "theme_days": collection.theme_days,
        "min_titles": collection.min_titles,
        "refresh_share": collection.refresh_share,
        "repeat_cooldown_days": collection.repeat_cooldown_days,
        "avoid_rows": live_avoid_rows(session, collection),
    }
