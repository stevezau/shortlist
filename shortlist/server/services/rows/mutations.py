"""Transaction-owned row writes for the REST and assistant adapters.

These helpers mutate only the supplied SQLAlchemy session.  They never commit,
open another session, acquire the Plex writer lock, or perform network I/O.
Callers persist the returned convergence steps in the same transaction.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.rows.placeholders import fill_theme, uses_season, uses_theme
from shortlist.server.db.models import DEFAULT_SLUG, Collection, CollectionAudience, Theme, ThemeHistory
from shortlist.server.services.convergence import (
    poster_reset_step,
    privacy_sync_step,
    queue_convergence_in_session,
    reconcile_step,
    row_rename_step,
    schedule_rebuild_step,
    visibility_step,
)
from shortlist.server.services.rows import poster_service
from shortlist.server.services.rows.changes import (
    POSTER_RESET,
    PRIVACY_SYNC,
    RECONCILE,
    RENAME,
    VISIBILITY,
    PlannedWork,
    RowChange,
    plan_row_changes,
)
from shortlist.server.services.rows.editing import (
    AGENT_COLUMNS,
    EXPLORE_COLUMNS,
    REQUEST_COLUMNS,
    TITLE_MOVING_FIELDS,
    anchored_to,
    apply_row_patch,
    known_seasons,
    merged_template,
    projected_snapshot,
    refuse_movie_night_edit,
    reject_duplicate_name,
    reject_new_person_title_clash,
    reject_season_name_without_seasons,
    row_change,
    row_snapshot,
    rows_anchored_to,
    set_audience,
    stored_instructions,
    stranded_sections,
    themeless_columns,
    unattributed_theme_tokens,
    unique_slug,
    validate_anchor_rows,
    validate_audience_ids,
    validate_explore,
    validate_ledger_row,
    validate_pairing,
    validate_row,
    validate_schedule_runs,
    validate_theme,
    validate_trailer_row,
)
from shortlist.server.services.rows.models import CollectionIn, PosterIn
from shortlist.server.services.rows.serialize import serialize_row
from shortlist.server.services.suggestions.proposal import drop_proposed_row
from shortlist.server.services.themes.theme_store import delete_themes, themes_only_in
from shortlist.server.services.trailers.answers import forget_search


@dataclass(frozen=True)
class DeletedRow:
    """Facts captured before a row disappears and needed by durable effects."""

    id: int
    slug: str
    build: str
    template: str
    anchors_cleared: tuple[str, ...]


def set_ai_paused_in_session(
    session: Session, collection: Collection, paused: bool, *, actor: dict | None = None
) -> None:
    """Pause theme generation without changing saved picks or making external calls."""
    from shortlist.server.services.audit import add_audit

    if collection.theme_id is None and collection.theme_mode != "agent":
        raise HTTPException(status_code=422, detail="Only an AI row has AI to pause.")
    if collection.ai_paused != paused:
        collection.ai_paused = paused
        add_audit(session, "collection.ai_pause", "info", slug=collection.slug, paused=paused, actor=actor)


def validate_create_row_in_session(session: Session, secrets, body, *, trusted_theme: Theme | None = None):
    """Validate a proposed row using only reads and return its resolved theme."""
    from shortlist.server.services.themes.season_catalogue import load_catalogue
    from shortlist.server.services.themes.theme_store import spec_from_row

    if body.dry_run:
        raise HTTPException(status_code=422, detail="dry_run is only supported on PATCH and DELETE")
    validate_row(body)
    validate_schedule_runs(body.schedule)
    agent = body.theme_mode == "agent"
    if agent and (body.theme_id is not None or trusted_theme is not None):
        raise HTTPException(status_code=422, detail="The AI chooses this row's list. Leave theme_id empty.")
    reject_season_name_without_seasons(
        body.name_template or body.name,
        body.seasons,
        row_has_theme=agent or body.theme_id is not None or trusted_theme is not None,
    )
    catalogue = load_catalogue(session)
    body.seasons = known_seasons(body.seasons, catalogue=catalogue)
    theme = validate_theme(
        session,
        body.theme_id,
        build=body.build,
        seasons=body.seasons,
        rewatch=body.rewatch,
        requests_row=body.requests_row,
        watchlist_row=body.watchlist_row,
        trusted_theme=trusted_theme,
    )
    validate_explore(
        session,
        {column: getattr(body, column) for column in EXPLORE_COLUMNS},
        theme_id=None if theme is None else theme.id,
        own_slug="",
        has_theme=agent or theme is not None,
        themeless=themeless_columns(body),
    )
    template = body.name_template or body.name
    reject_duplicate_name(
        session,
        secrets,
        template,
        build=body.build,
        fallback_name=body.fallback_name,
        media=body.media,
        library_keys=body.library_keys,
        theme=None if theme is None else spec_from_row(theme),
    )
    validate_anchor_rows(session, body, editing_slug="")
    return theme


def create_row_in_session(session: Session, secrets, body) -> Collection:
    """Validate and insert one ``CollectionIn`` without committing or external I/O."""
    from shortlist.engine.models import slugify

    theme = validate_create_row_in_session(session, secrets, body)
    collection = Collection(
        slug=unique_slug(session, slugify(body.name)),
        name=body.name,
        build=body.build,
        audience=body.audience,
        enabled=body.enabled,
        theme_id=None if theme is None else theme.id,
        **{column: getattr(body, column) for column in EXPLORE_COLUMNS},
        **{column: getattr(body, column) for column in AGENT_COLUMNS},
        schedule=body.schedule.strip(),
        size=body.size,
        media=body.media,
        sort_order=body.sort_order,
        name_template=body.name_template,
        fallback_name=body.fallback_name,
        min_watchers=body.min_watchers,
        request_tag=body.request_tag.strip(),
        candidate_sources=body.candidate_sources,
        watched_pct=body.watched_pct,
        rewatch=body.rewatch,
        rewatch_cooldown_days=body.rewatch_cooldown_days,
        requests_row=body.requests_row,
        requests_window_days=body.requests_window_days,
        requests_tag_pattern=body.requests_tag_pattern.strip(),
        requests_early_refresh=body.requests_early_refresh and body.requests_row,
        watchlist_row=body.watchlist_row,
        trailer_row=body.trailer_row,
        titles_from=body.titles_from,
        unstarted_only=body.unstarted_only,
        refresh_days=body.refresh_days,
        idle_hold_days=body.idle_hold_days,
        recency=body.recency,
        recent_count=body.recent_count,
        favourite_count=body.favourite_count,
        older_count=body.older_count,
        max_seeds=body.max_seeds,
        max_runtime=body.max_runtime,
        min_year=body.min_year,
        max_year=body.max_year,
        min_rating=body.min_rating,
        cold_start=body.cold_start,
        seed_window=body.seed_window,
        pick_order=body.pick_order,
        sorted_by=body.sorted_by,
        hide_watched=body.hide_watched,
        popular_days=body.popular_days,
        triggers=[trigger.model_dump() for trigger in body.triggers],
        trigger_gap_minutes=body.trigger_gap_minutes,
        placement=body.placement,
        show_days=body.show_days,
        seasons=body.seasons,
        season_lead_days=body.season_lead_days,
        season_after_days=body.season_after_days,
        placement_friends=body.placement_friends,
        hub_anchor={key: value.model_dump() for key, value in body.hub_anchor.items()},
        library_keys=body.library_keys,
        poster=body.poster.model_dump(),
        prompt=stored_instructions(body.ai_instructions),
        description=body.description,
        sort_title_prefix=body.sort_title_prefix,
        **{column: getattr(body, column) for column in REQUEST_COLUMNS},
    )
    collection.ai_tokens = unattributed_theme_tokens(session, theme, exclude_id=None)
    session.add(collection)
    session.flush()
    set_audience(session, collection, body)
    session.flush()
    drop_proposed_row(session, collection.name)
    return collection


@dataclass(frozen=True)
class RowEdit:
    """A checked edit of one row, ready to be applied or only previewed."""

    collection: Collection
    #: The row as it will be: the stored values with the edit laid over them.
    body: CollectionIn
    sent: set[str]
    #: The row as it reads now, as the API renders it.
    current: dict


@dataclass(frozen=True)
class AppliedRowEdit:
    """What a row edit changed, or would change."""

    collection: Collection
    #: The row as the edit leaves it, with every value checked.
    body: CollectionIn
    #: The durable work the edit owes Plex, in the order it must run.
    steps: list[dict]
    diff: dict
    change: RowChange


def prepare_row_edit(session: Session, secrets, collection_id: int, values: dict) -> RowEdit:
    """Lay ``values`` over one row and check the result. Reads only.

    The one door every row edit comes through: the web app's PATCH, its dry run and `/rename`, and the assistant.

    Args:
        session: Open session.
        secrets: Secret store, for the settings a default-row title comes from.
        collection_id: The row to edit.
        values: The fields the edit sends, by `CollectionIn` name.

    Raises:
        HTTPException: 404 for an unknown row, 422 naming what is wrong.
        ValueError: ``values`` is empty or names a field a row does not have.
    """
    from shortlist.server.services.themes.season_catalogue import load_catalogue

    unknown = set(values) - set(CollectionIn.model_fields)
    if unknown:
        raise ValueError(f"unknown row fields: {sorted(unknown)}")
    if not values:
        raise ValueError("choose at least one row field to update")
    collection = session.get(Collection, collection_id)
    if collection is None:
        raise HTTPException(status_code=404, detail="collection not found")
    catalogue = load_catalogue(session)
    current = serialize_row(session, collection, catalogue=catalogue)
    merged = {
        key: current[key]
        for key in CollectionIn.model_fields
        if key in current and key not in {"dry_run", "defer_rename"}
    }
    # The row is read back with `has_image` beside the poster's settings, which the body does not declare.
    merged["poster"] = {key: value for key, value in current["poster"].items() if key in PosterIn.model_fields}
    merged.update({"dry_run": False, "defer_rename": False})
    merged.update(values)
    body = CollectionIn.model_validate(merged)
    sent = set(values)
    _check_row_edit(session, secrets, collection, body, sent, catalogue=catalogue)
    return RowEdit(collection=collection, body=body, sent=sent, current=current)


def update_row_in_session(
    session: Session,
    secrets,
    collection_id: int,
    values: dict,
    *,
    library_sections: list | None = None,
    apply: bool = True,
) -> AppliedRowEdit:
    """Validate and patch one row for the assistant, or only project it when ``apply`` is false.

    ``library_sections`` is an externally read snapshot supplied before this
    transaction.  A narrowing that cannot be resolved from such a snapshot is
    refused rather than guessing which Plex collections may be deleted.
    """
    edit = prepare_row_edit(session, secrets, collection_id, values)
    collection, body = edit.collection, edit.body
    narrowing = (collection.media, [str(k) for k in (collection.library_keys or [])]) != (
        body.media,
        [str(k) for k in body.library_keys],
    )
    if narrowing and library_sections is None:
        raise ValueError("library scope changed but no verified library snapshot was supplied")
    return apply_row_edit(session, secrets, edit, library_sections=library_sections, apply=apply)


def _check_row_edit(
    session: Session,
    secrets,
    collection: Collection,
    body: CollectionIn,
    sent: set[str],
    *,
    catalogue,
) -> None:
    """422 for an edit the row cannot take. Reads only.

    A rule is judged when the edit touches what it is about, and only a title clash the edit ADDS is refused, so a
    row that is already in a bad state stays editable for anything else. ``body.seasons`` is replaced by its known
    spelling when the edit sends it.

    Raises:
        HTTPException: 422 naming what is wrong.
    """
    from shortlist.server.services.rows.title_clashes import (
        row_template,
        rows_titled_from,
        season_title,
        theme_of,
        title_key,
    )
    from shortlist.server.services.themes.theme_store import spec_from_row
    from shortlist.server.settings_store import SettingsStore

    validate_row(body)
    validate_schedule_runs(body.schedule, saved=collection.schedule or "")
    if "seasons" in sent:
        body.seasons = known_seasons(body.seasons, catalogue=catalogue)
    if "hub_anchor" in sent:
        validate_anchor_rows(session, body, editing_slug=collection.slug)
    is_default = collection.slug == DEFAULT_SLUG
    agent = body.theme_mode == "agent"
    if is_default and (agent or ("theme_id" in sent and body.theme_id is not None)):
        raise HTTPException(
            status_code=422,
            detail="The default row can't be an AI row. Add a new row from the AI template.",
        )
    if not agent and sent & {"theme_id", "build", "seasons", "rewatch", "requests_row", "watchlist_row"}:
        validate_theme(
            session,
            body.theme_id,
            build=body.build,
            seasons=body.seasons,
            rewatch=body.rewatch,
            requests_row=body.requests_row,
            watchlist_row=body.watchlist_row,
        )
    # The theme the row will follow once this lands: it fills `{theme}` in every title check below.
    theme_id = body.theme_id
    if agent:
        # Whatever was sent: the list is the agent's, and a row newly one has none (`apply_row_patch`).
        same = (collection.theme_mode, collection.agent_scope) == ("agent", body.agent_scope)
        theme_id = collection.theme_id if same else None
    theme = session.get(Theme, theme_id) if theme_id is not None else None
    spec = None if theme is None else spec_from_row(theme)
    if sent & (set(EXPLORE_COLUMNS) | {"theme_id"}):
        validate_explore(
            session,
            {column: getattr(body, column) for column in EXPLORE_COLUMNS},
            theme_id=theme_id,
            has_theme=True if agent else None,
            own_slug=collection.slug,
            # Only what this edit sends: clearing the theme resets the Explore columns the row had.
            only=sent & set(EXPLORE_COLUMNS),
            already_avoided=tuple(collection.avoid_rows or ()),
            themeless=themeless_columns(body),
            stored={column: getattr(collection, column) for column in EXPLORE_COLUMNS},
        )
    if is_default:
        # The default row's title is the global template, which every person's row renders: it follows no
        # season, so it can neither take one nor wear its name.
        if "seasons" in sent and body.seasons:
            raise HTTPException(
                status_code=422,
                detail="The default row can't follow seasons. Add a new row from the Seasonal template.",
            )
        if "name" in sent:
            reject_season_name_without_seasons(body.name, [])
    elif sent & {"name", "name_template", "seasons", "theme_id", "theme_mode"}:
        reject_season_name_without_seasons(
            merged_template(collection, body, sent), body.seasons, row_has_theme=agent or theme_id is not None
        )

    def check_title(title: str, **kwargs) -> None:
        reject_duplicate_name(
            session,
            secrets,
            title,
            exclude_slug=collection.slug,
            media=body.media,
            library_keys=body.library_keys,
            theme=spec,
            **kwargs,
        )

    # A title only has to be unique among rows that could build in one library with it (#121), so moving the
    # libraries, or flipping a shared row to per-person, can add a clash as a rename can. "No NEW clashes" is
    # tracked per ROW, not per library: a row that already shared a title and a library with another may move to
    # a second library they share.
    old_keys = [str(k) for k in (collection.library_keys or [])]
    new_keys = [str(k) for k in body.library_keys]
    if (body.media, sorted(new_keys), body.build) != (collection.media, sorted(old_keys), collection.build):
        title_now = row_template(session, collection.slug, secrets)
        already = frozenset(
            row.slug
            for row in rows_titled_from(
                session,
                title_now,
                secrets=secrets,
                exclude_slug=collection.slug,
                build=collection.build,
                fallback_name=collection.fallback_name or "",
                media=collection.media,
                library_keys=old_keys,
                theme=theme_of(session, collection),
            )
        )
        check_title(
            title_now if is_default else merged_template(collection, body, sent),
            build=body.build,
            fallback_name=body.fallback_name or "",
            already_clashing=already,
        )
    # Only when a title actually moves: the editor re-sends `name` on every save. The default row's name columns
    # are not its title (that is the global setting, checked below), but its fallback is a per-row column.
    if "fallback_name" in sent or (not is_default and sent & {"name", "name_template"}):
        if is_default:
            worn = row_template(session, collection.slug, secrets)
            proposed = (body.name.strip() or worn) if "name" in sent else worn
        else:
            worn = collection.name_template or collection.name
            proposed = merged_template(collection, body, sent)
        fallback = body.fallback_name or ""
        # A `{theme}` template keys on "" until filled, so compare the titles the row wears before and after,
        # each with its own theme filled in.
        before_title = fill_theme(worn, theme_of(session, collection))
        if title_key(fill_theme(proposed, spec)) != title_key(before_title) or title_key(fallback) != title_key(
            collection.fallback_name or ""
        ):
            check_title(proposed, build=body.build, fallback_name=fallback)
    if not is_default:
        template = merged_template(collection, body, sent)
        # A season newly ticked gives a `{season}` row a title it never wore (#137), and a theme newly set does
        # the same to a `{theme}` row.
        if "seasons" in sent and uses_season(template):
            for slug in body.seasons:
                if slug not in (collection.seasons or []):
                    check_title(season_title(template, catalogue[slug]), build=body.build)
        if theme is not None and "theme_id" in sent and theme.id != collection.theme_id and uses_theme(template):
            check_title(template, build=body.build)
        if sent & TITLE_MOVING_FIELDS:
            reject_new_person_title_clash(
                session,
                secrets,
                collection,
                body,
                sent,
                media=body.media,
                library_keys=body.library_keys,
                theme=spec,
            )
    # The default row has no name of its own: renaming it rewrites the global `row.name_template`, so the new
    # title owes the same clash check as any other rename.
    if is_default and "name" in sent:
        new_template = body.name.strip()
        if new_template and new_template != (SettingsStore(session, secrets).get("row.name_template") or ""):
            check_title(new_template, build="per_person")
    refuse_movie_night_edit(session, collection, body, sent)
    if "trailer_row" in sent and body.trailer_row != bool(collection.trailer_row):
        raise HTTPException(
            status_code=422,
            detail="A row can't be turned into a Titles to ask for row, or back. Add a new row instead.",
        )
    validate_trailer_row(body)
    validate_pairing(rewatch=body.rewatch, unstarted_only=body.unstarted_only, media=body.media)
    validate_ledger_row(
        requests_row=body.requests_row,
        watchlist_row=body.watchlist_row,
        build=body.build,
        rewatch=body.rewatch,
        seasons=body.seasons,
        has_theme=body.theme_id is not None,
    )
    if sent & {"audience", "audience_user_ids"}:
        validate_audience_ids(session, body)


def apply_row_edit(
    session: Session,
    secrets,
    edit: RowEdit,
    *,
    library_sections: list | None = None,
    apply: bool = True,
    actor: dict | None = None,
) -> AppliedRowEdit:
    """Write a checked edit (or only project it, when ``apply`` is false) and plan what it owes Plex."""
    from shortlist.server.settings_store import SettingsStore

    collection, body, sent = edit.collection, edit.body, edit.sent
    before = row_snapshot(session, collection)
    is_default = collection.slug == DEFAULT_SLUG
    touching_name = before["build"] == "per_person" and not is_default and bool(sent & {"name", "name_template"})
    template_before = (collection.name_template or collection.name) if touching_name else ""
    template_after = template_before
    default_rename_to = ""
    if "name" in sent and is_default:
        previous = str(SettingsStore(session, secrets).get("row.name_template") or "")
        proposed = body.name.strip()
        if proposed and proposed != previous:
            default_rename_to = proposed
            template_before, template_after = previous, proposed
    if apply:
        theme = session.get(Theme, body.theme_id) if "theme_id" in sent and body.theme_id is not None else None
        if theme is not None and theme.id != collection.theme_id:
            collection.ai_tokens = (collection.ai_tokens or 0) + unattributed_theme_tokens(
                session, theme, exclude_id=collection.id
            )
        apply_row_patch(
            session,
            secrets,
            collection,
            body,
            sent,
            is_default=is_default,
            default_rename_to=default_rename_to,
            actor=actor,
        )
        session.flush()
        after = row_snapshot(session, collection)
        if touching_name:
            template_after = collection.name_template or collection.name
    else:
        after = projected_snapshot(session, collection, body, sent)
        if touching_name:
            template_after = merged_template(collection, body, sent)
    change = row_change(
        before,
        after,
        template_before=template_before,
        template_after=template_after,
        defer_rename=body.defer_rename,
    )
    steps, diff = _row_effects(change, sent, library_sections, edit.current, body.model_dump(mode="json"))
    return AppliedRowEdit(collection=collection, body=body, steps=steps, diff=diff, change=change)


def _row_effects(change, sent: set[str], library_sections: list | None, current: dict, after_values: dict):
    """The durable steps and the field diff for one row edit, the same for a preview as for a save: a step one
    of them forgets is a visibility change that never reaches Plex (jobs-and-runs-design.md, "Mutation audit")."""

    def stranded() -> set[str] | None:
        return stranded_sections(
            library_sections,
            old_media=change.media_before,
            old_keys=list(change.libraries_before),
            new_media=change.media_after,
            new_keys=list(change.libraries_after),
        )

    steps = steps_for_row_plan(plan_row_changes(change, stranded), slug=change.slug, build=change.build_before)
    if sent & {"schedule", "enabled"}:
        steps.append(schedule_rebuild_step())
    diff = {key: {"before": current.get(key), "after": after_values[key]} for key in sorted(sent)}
    return steps, diff


def steps_for_row_plan(plan: list[PlannedWork] | tuple[PlannedWork, ...], *, slug: str, build: str) -> list[dict]:
    """Translate the existing pure row planner into the closed effect schema."""
    steps: list[dict] = []
    for work in plan:
        if work.kind == RECONCILE:
            steps.append(
                reconcile_step(
                    slug,
                    build=build,
                    only_user_ids=work.only_user_ids,
                    in_sections=work.in_sections,
                    left_scope=work.left_scope,
                    scope=work.scope,
                )
            )
        elif work.kind == PRIVACY_SYNC:
            steps.append(privacy_sync_step(work.scope))
        elif work.kind == RENAME:
            steps.append(
                row_rename_step(
                    slug,
                    build=build,
                    new_template=work.new_template,
                    old_template=work.old_template,
                    scope=work.scope,
                )
            )
        elif work.kind == POSTER_RESET:
            steps.append(poster_reset_step(slug, build=build, scope=work.scope))
        elif work.kind == VISIBILITY:
            steps.append(visibility_step(slug))
        else:
            raise ValueError(f"unknown planned row effect {work.kind!r}")
    return steps


def _forget_anchor_row(session: Session, gone: str) -> tuple[str, ...]:
    changed = tuple(rows_anchored_to(session, gone))
    for row in session.query(Collection).filter(Collection.slug.in_(changed)).all():
        following = anchored_to(row.hub_anchor, gone)
        row.hub_anchor = {library: entry for library, entry in row.hub_anchor.items() if library not in following}
    return changed


def row_delete_steps(slug: str, *, build: str, template: str) -> list[dict]:
    """The work deleting a row owes Plex, in the order it must run.

    ``template`` is read while the row still exists: afterwards nothing can resolve the titles its collections
    were built under.
    """
    steps = [reconcile_step(slug, build=build, scope="collection.delete", template=template)]
    if build == "shared":
        # The shared label is no longer declared, so every account's excludes must be recomputed after the
        # removal and before any later visibility-increasing work.
        steps.append(privacy_sync_step(f"row '{slug}' was deleted"))
    steps.append(schedule_rebuild_step())
    return steps


def save_row_edit(
    session: Session, secrets, collection_id: int, values: dict, *, actor: dict, library_sections: list | None = None
) -> tuple[Collection, list[dict], bool]:
    """Check an edit, write it and queue what it owes Plex. The caller commits, applies the steps and drains.

    Returns:
        The row, its steps, and whether any was queued.

    Raises:
        HTTPException: 404 for a row that is gone, 422 when the row refuses the change.
    """
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # checked against the rows, then written
    edit = prepare_row_edit(session, secrets, collection_id, values)
    steps = apply_row_edit(session, secrets, edit, library_sections=library_sections, actor=actor).steps
    queued = bool(steps) and (
        queue_convergence_in_session(session, steps, domain="rows", effect_key=f"row-{edit.collection.id}") is not None
    )
    return edit.collection, steps, queued


def delete_row_in_session(session: Session, collection_id: int, *, template: str = "") -> DeletedRow:
    """Delete one row and its local dependants, leaving commit/effects to the caller."""
    collection = session.get(Collection, collection_id)
    if collection is None:
        raise HTTPException(status_code=404, detail="collection not found")
    result = DeletedRow(
        id=collection.id,
        slug=collection.slug,
        build=collection.build,
        template=template,
        anchors_cleared=_forget_anchor_row(session, collection.slug),
    )
    session.query(CollectionAudience).filter_by(collection_id=collection.id).delete()
    poster_service.clear_assets(session, collection.id)
    forget_search(session, collection)
    # Asked before the delete: it cascades to the history that says which themes were this row's.
    own_themes = themes_only_in(session, ThemeHistory.collection_id == collection.id)
    session.delete(collection)
    session.flush()
    delete_themes(session, own_themes)
    return result


def delete_row_and_queue(
    state, collection_id: int, *, template: str, max_attempts: int = 3, only_if_off: bool = False
) -> tuple[DeletedRow, list[dict]]:
    """Delete a row and queue what that owes Plex, in one transaction. The caller applies the steps and drains.

    The one delete: the Rows page and a movie night ending both come through here.

    Raises:
        HTTPException: 404 for a row that is gone, 409 with ``only_if_off`` for one that is switched on.
    """
    with state.sessions() as session:
        session.connection().exec_driver_sql("BEGIN IMMEDIATE")  # the row is read, then deleted
        if only_if_off and session.scalar(select(Collection.enabled).where(Collection.id == collection_id)):
            raise HTTPException(
                status_code=409, detail="This row is switched on, so it was not deleted. Switch it off, then delete it."
            )
        deleted = delete_row_in_session(session, collection_id, template=template)
        steps = row_delete_steps(deleted.slug, build=deleted.build, template=template)
        queue_convergence_in_session(
            session, steps, domain="rows", effect_key=f"row-{collection_id}-delete", max_attempts=max_attempts
        )
        session.commit()
        return deleted, steps


__all__ = [
    "AppliedRowEdit",
    "DeletedRow",
    "RowEdit",
    "apply_row_edit",
    "create_row_in_session",
    "delete_row_and_queue",
    "delete_row_in_session",
    "prepare_row_edit",
    "row_delete_steps",
    "save_row_edit",
    "set_ai_paused_in_session",
    "steps_for_row_plan",
    "update_row_in_session",
    "validate_create_row_in_session",
]
