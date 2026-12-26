"""A refresh after somebody finished something: new contents for rows that already exist, and nothing else.

`pipeline.run` hands such a run here. It builds picks with the same row code as any run, then writes only the
members, item order and name of collections that are ours and carry their hiding labels. It never sweeps,
claims or trims labels, writes a share filter, promotes, moves a shelf, removes a row or asks for a request,
and `PlexClient.contents_only` refuses those writes even if a later change reaches for one.
"""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import UTC, datetime

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.context import EngineContext, emit
from shortlist.engine.models import (
    SHARED_SLUG_PREFIX,
    MediaType,
    RowSpec,
    RunReport,
    UserProfile,
    UserRunReport,
    WatchedItem,
)
from shortlist.engine.rows import personal as rows
from shortlist.engine.rows import shared as shared_rows
from shortlist.engine.rows.placeholders import names_a_seed
from shortlist.engine.rows.titles import resolve_row_template
from shortlist.engine.run_inputs import (
    load_request_ledger,
    load_season_titles,
    load_theme_titles,
    load_watchlist_ledger,
)
from shortlist.engine.server_reads import read_server


def with_finished(history: list[WatchedItem], finished: list[WatchedItem]) -> list[WatchedItem]:
    """``history`` with each just-finished title in it as watched, newest first.

    Args:
        history: What the history source reported.
        finished: What the person just finished, which it may not report yet. A show carries the episode counts
            read when the episode ended, and is judged watched by the same rule as any other show.
    """
    merged = list(history)
    for item in finished:
        same = [
            i
            for i, old in enumerate(merged)
            if old.media_type is item.media_type
            and (
                (item.tmdb_id is not None and old.tmdb_id == item.tmdb_id)
                or (item.rating_key is not None and old.rating_key == item.rating_key)
            )
        ]
        if same:
            old = merged.pop(same[0])
            item = replace(
                old,
                watched_at=max(old.watched_at, item.watched_at),
                viewed_leaf_count=None
                if item.media_type is MediaType.MOVIE
                else max(old.viewed_leaf_count or 0, item.viewed_leaf_count or 0),
                leaf_count=item.leaf_count or old.leaf_count,
            )
        merged.append(item)
    return sorted(merged, key=lambda i: i.watched_at, reverse=True)


def _narrowed(ctx: EngineContext, user: UserProfile | None, spec: RowSpec) -> RowSpec:
    """``spec`` writing only the libraries of the kinds just finished, so a show never rebuilds the film half.

    Both halves are rebuilt where one finish can change either: an agent row's one list, a row built from the
    newest finish, and a row whose name or description names a watched title.
    """
    owner = "" if user is None else user.slug
    kinds = ctx.config.refresh_media.get((owner, spec.slug))
    template = spec.name_template if user is None else resolve_row_template(spec, user, ctx.config)
    if not kinds or spec.agent is not None or spec.follows_finish or names_a_seed(template + spec.description):
        return spec
    return replace(spec, write_media=kinds)


def _read_history(ctx: EngineContext, user: UserProfile) -> None:
    """Their history as the server prefilled it, or read now, with what they just finished added."""
    if not user.history:
        user.take_history(ctx.history_source.fetch(user))
    if finished := ctx.just_watched.get(user.slug):
        user.history = with_finished(user.history, finished)


def run(ctx: EngineContext, users: list[UserProfile], report: RunReport) -> RunReport:
    """Refresh the rows `EngineConfig.refresh_targets` names. A dry run writes and builds nothing.

    Args:
        ctx: The engine context; its Plex and plex.tv clients are limited to contents for good.
        users: Everyone the run reads history for: the targets' people, or everyone when a shared row is one.
        report: Filled in as the run goes, and returned.
    """
    cfg = ctx.config
    if cfg.dry_run:
        logger.info("refresh after a watch: a dry run writes nothing, so nothing was done")
        report.finished_at = datetime.now(UTC)
        return report
    ctx.plex.contents_only()
    ctx.plextv.refuse_filter_writes()
    started = lap = time.monotonic()

    def timed(step: str) -> None:
        nonlocal lap
        now = time.monotonic()
        logger.info("refresh step · {} took {:.2f}s", step, now - lap)
        lap = now

    sections = ctx.plex.sections()
    seed_index, library_index, owned = read_server(ctx, users, sections, report)
    report.library_present = set()  # this run prunes nothing from the requests inbox
    stored_labels = {slug: row.label for slug, row in owned.items()}
    for user in users:
        user.group_code = ctx.group_codes.get(user.plex_account_id)
    timed("reading the libraries and rows")
    load_season_titles(ctx, users, library_index)
    load_theme_titles(ctx, users, library_index)
    load_request_ledger(ctx, users)
    load_watchlist_ledger(ctx, users)
    # A shared row that counts viewing needs everyone's; an agent row for everyone needs nobody's.
    counts_viewing = any(
        ("", spec.slug) in cfg.refresh_targets and spec.agent != "everyone" for spec in cfg.shared_rows()
    )
    people = {slug for slug, _row in cfg.refresh_targets}
    for user in users:
        if not counts_viewing and user.slug not in people:
            continue
        try:
            _read_history(ctx, user)
        except Exception as e:  # one unreadable history never stops the others; `run_user` reads it again
            logger.warning("{}: history could not be read before the refresh ({})", user.username, type(e).__name__)
    timed("reading history")

    for user in users:
        wanted = frozenset(row for slug, row in cfg.refresh_targets if slug == user.slug)
        if not wanted or ctx.cancelled():
            continue
        user_report = UserRunReport(username=user.username, slug=user.slug)
        began = time.monotonic()
        rows_tonight = [_narrowed(ctx, user, spec) if spec.slug in wanted else spec for spec in cfg.rows]
        ctx.config = replace(cfg, build_only=wanted, rows=rows_tonight)
        try:
            rows.run_user(ctx, user, seed_index, library_index, stored_labels, user_report)
        except Exception as e:
            user_report.status = "error"
            user_report.error = describe_error(e)
            logger.exception("{}: refresh failed", user.username)
        finally:
            ctx.config = cfg
            user_report.duration_s = round(time.monotonic() - began, 2)
        report.users.append(user_report)
        if ctx.on_user_done is not None:
            try:
                ctx.on_user_done(user, user_report)
            except Exception:
                logger.exception("{}: live-persist of user report failed (will persist at run end)", user.slug)
        emit(ctx, user.slug, "done", {"seconds": int(user_report.duration_s)})
    timed("each person's rows")

    for spec in cfg.shared_rows():
        if ("", spec.slug) in cfg.refresh_targets and not spec.dormant and not ctx.cancelled():
            shared_rows.run_shared(ctx, _narrowed(ctx, None, spec), users, seed_index, stored_labels, report)
            logger.debug("refreshed shared row '{}' ({}_{})", spec.slug, SHARED_SLUG_PREFIX, spec.slug)
    timed("shared rows")
    logger.info("refresh after a watch finished in {:.2f}s", time.monotonic() - started)
    report.finished_at = datetime.now(UTC)
    return report
