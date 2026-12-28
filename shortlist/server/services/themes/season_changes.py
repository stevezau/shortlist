"""Calendar mutations and their visibility obligations within the caller's transaction."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.themes.season_names import ROW_LANGUAGES, season_name
from shortlist.engine.themes.seasons import BUILTIN_SEASONS, PRESETS
from shortlist.server.db.models import Collection, SeasonDef
from shortlist.server.services.rows.title_clashes import RowTitles
from shortlist.server.services.runs import context_builder
from shortlist.server.services.themes.season_catalogue import (
    load_catalogue,
    make_slug,
    row_language,
    save_builtin_name,
    season_from_row,
    unrenamed_builtins,
)
from shortlist.server.services.themes.season_rules import (
    and_list,
    calendar_of,
    checked_rule,
    pass_owed,
    reject_row_title_clashes,
    reject_taken_name,
    row_name_in,
    rows_by_season,
    season_columns,
    season_view,
    shown_today,
    stored_season,
)


@dataclass(frozen=True)
class SeasonMutation:
    action: Literal["create", "update", "delete"]
    slug: str
    columns: dict
    preset: str | None
    following_ids: tuple[int, ...]
    steps: tuple[dict, ...]
    retitled: bool = False


def prepare_season_in_session(session: Session, action: str, *, slug: str | None = None, body=None) -> SeasonMutation:
    """Project the calendar before and after without dirtying ORM state or doing I/O."""
    from shortlist.server.services.convergence import visibility_step

    if action not in {"create", "update", "delete"}:
        raise HTTPException(status_code=422, detail="unknown season action")
    if action != "create" and slug in BUILTIN_SEASONS:
        raise HTTPException(
            status_code=403,
            detail="Built-in seasons can't be deleted."
            if action == "delete"
            else "A built-in season's dates and films can't be changed. You can rename it.",
        )
    before = load_catalogue(session)
    now = context_builder.local_now()
    row = None if action == "create" else stored_season(session, slug)
    following = (
        [c for c in session.scalars(select(Collection).order_by(Collection.id)) if slug in (c.seasons or [])]
        if row
        else []
    )
    columns = {}
    preset = row.preset if row else None
    retitled = False
    if action == "delete":
        alone = [row_name_in(session, c, before.get(slug)) for c in following if set(c.seasons) == {slug}]
        if alone:
            advice = (
                "Give that row another season, or delete it, first."
                if len(alone) == 1
                else "Give those rows another season, or delete them, first."
            )
            raise HTTPException(
                status_code=409, detail=f"“{row.name}” is the only season in {and_list(alone)}. {advice}"
            )
        after = {key: value for key, value in before.items() if key != slug}
        moved = True
    else:
        if body is None:
            raise HTTPException(status_code=422, detail="season definition required")
        if action == "create" and body.preset is not None and body.preset not in {p.key for p in PRESETS}:
            raise HTTPException(status_code=422, detail="Unknown ready-made season.")
        columns = season_columns(body, checked_rule(session, body, editing=slug if row else None))
        if row is None:
            slug = make_slug(body.name, set(session.scalars(select(SeasonDef.slug))))
            preset = body.preset
        projected = SeasonDef(slug=slug, preset=preset, **columns)
        after = {**before, slug: season_from_row(projected)}
        moved = row is not None and calendar_of(row) != calendar_of(projected)
        retitled = row is None or (row.name, row.emoji) != (projected.name, projected.emoji)
    changed = [
        c.slug
        for c in following
        if moved
        and c.enabled
        and pass_owed(
            shown_today(c, c.seasons, now, before),
            shown_today(c, [s for s in c.seasons if s != slug] if action == "delete" else c.seasons, now, after),
        )
    ]
    return SeasonMutation(
        action,
        slug,
        columns,
        preset,
        tuple(c.id for c in following),
        tuple(visibility_step(slug) for slug in changed),
        retitled,
    )


def apply_season_in_session(session: Session, state, mutation: SeasonMutation) -> SeasonDef | None:
    """Persist an already projected change; a title conflict rolls back with all jobs."""
    if mutation.action == "delete":
        row = stored_season(session, mutation.slug)
        for row_id in mutation.following_ids:
            collection = session.get(Collection, row_id)
            collection.seasons = [slug for slug in collection.seasons if slug != mutation.slug]
        session.delete(row)
        return None
    if mutation.action == "create":
        row = SeasonDef(slug=mutation.slug, preset=mutation.preset, **mutation.columns)
        session.add(row)
    else:
        row = stored_season(session, mutation.slug)
        for key, value in mutation.columns.items():
            setattr(row, key, value)
    session.flush()
    if mutation.retitled:
        reject_row_title_clashes(session, state.secrets, season_from_row(row))
    return row


def rename_builtin_in_session(session: Session, state, slug: str, body) -> None:
    """Give a built-in season the owner's own name and emoji (#335), within the caller's transaction.

    Moves no day, so no row owes a visibility pass: a row's next run gives its collection the new title.

    Raises:
        HTTPException: 404 for a season that doesn't exist, 409 for one of the owner's own, and 422 when another
            season has the name or it would title a row like another row.
    """
    if slug not in BUILTIN_SEASONS:
        stored_season(session, slug)
        raise HTTPException(status_code=409, detail="This is one of your own seasons. Edit it to change its name.")
    reject_taken_name(session, body.name, editing=slug)
    reject_row_title_clashes(session, state.secrets, save_builtin_name(session, slug, body.name, body.emoji))


def season_view_in_session(session: Session, slug: str) -> dict:
    """The saved season as the API returns it."""
    catalogue = load_catalogue(session)
    stored = None if slug in BUILTIN_SEASONS else stored_season(session, slug)
    return season_view(
        catalogue[slug],
        stored,
        rows_by_season(session, catalogue),
        context_builder.local_now().date(),
        unrenamed=unrenamed_builtins(session),
    )


def use_language_in_session(session: Session, secrets, old: str) -> RowTitles:
    """Give the seasons their names in the language now saved, within the caller's transaction (#335).

    A built-in is named as it is read, so only a ready-made season is rewritten here, and only while it still has the
    name it came with in ``old``: a name the owner typed stays. Moves no day, so no row owes a visibility pass.

    Returns:
        What every row is titled in the new language, for a caller with more to check.

    Raises:
        HTTPException: 422 when another season has one of the new names, or it would title a row like another row.
    """
    language = row_language(session)
    own_names = {slug: season.name for slug, season in BUILTIN_SEASONS.items()}
    preset_names = {preset.key: preset.season.name for preset in PRESETS}
    was = {slug: season_name(slug, name, old) for slug, name in own_names.items()}
    renamed = [slug for slug, name in own_names.items() if season_name(slug, name, language) != was[slug]]
    for row in session.scalars(select(SeasonDef).where(SeasonDef.preset.in_(preset_names)).order_by(SeasonDef.id)):
        name = season_name(row.preset, preset_names[row.preset], language)
        if row.name == season_name(row.preset, preset_names[row.preset], old) and row.name != name:
            was[row.slug] = row.name
            row.name = name
            renamed.append(row.slug)
    session.flush()
    titles = RowTitles(session, secrets)
    spoken = ROW_LANGUAGES[language]
    for season in (titles.catalogue[slug] for slug in renamed if slug in titles.catalogue):
        called = f"In {spoken}, “{was[season.slug]}” is “{season.name}”"
        try:
            reject_taken_name(session, season.name, editing=season.slug)
        except HTTPException:
            detail = f"{called}, and you already have a season with that name. Rename it, then choose {spoken} again."
            raise HTTPException(status_code=422, detail=detail) from None
        try:
            reject_row_title_clashes(session, secrets, season, titles)
        except HTTPException as e:
            detail = f"{called}. {e.detail} Then choose {spoken} again."
            raise HTTPException(status_code=422, detail=detail) from None
    return titles
