"""Rows follow the language they are named in, while they still have a name Shortlist gave them (#335)."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.themes.season_names import ROW_LANGUAGES
from shortlist.server.catalogs.templates import name_in_language
from shortlist.server.db.models import DEFAULT_SLUG, Collection
from shortlist.server.services.rows import poster_service, title_clashes


@dataclass(frozen=True)
class RowRename:
    """A row whose name changes with the language. ``old`` and ``new`` are what its collections are titled from."""

    slug: str
    build: str
    old: str
    new: str


def renames(session: Session, language: str) -> tuple[RowRename, ...]:
    """The rows still named by Shortlist, in any language, that ``language`` names differently.

    Without the default row, whose name is the `row.name_template` setting, and movie nights, which are over soon.
    """
    found = []
    rows = select(Collection).where(Collection.slug != DEFAULT_SLUG, Collection.movie_night.is_(False))
    for row in session.scalars(rows.order_by(Collection.sort_order, Collection.id)):
        old = row.name_template or row.name
        new = name_in_language(old, language)
        if new != old:
            found.append(RowRename(row.slug, row.build, old, new))
    return tuple(found)


def rename_in_session(session: Session, language: str, changes: tuple[RowRename, ...]) -> None:
    """Write the new names. The caller checks for clashes, commits and renames the collections on Plex."""
    for row in session.scalars(select(Collection).where(Collection.slug.in_([change.slug for change in changes]))):
        old = row.name_template or row.name
        row.name = name_in_language(row.name, language)
        row.name_template = name_in_language(row.name_template, language)
        poster_service.follow_name(row, old, row.name_template or row.name)
    session.flush()


def reject_clashes(
    session: Session,
    secrets,
    language: str,
    changes: tuple[RowRename, ...],
    titles: title_clashes.RowTitles,
) -> None:
    """422 when one of ``changes``, already in ``session``, titles a row like another in a library both can build in.
    ``titles`` is what the rows are titled now, read once for the whole save."""
    rows = {row.slug: row for row in titles.rows}
    for change in changes:
        row = rows[change.slug]
        if title_clashes.rows_titled_from(
            session,
            change.new,
            secrets=secrets,
            exclude_slug=change.slug,
            build=row.build or "",
            media=row.media or "both",
            library_keys=row.library_keys or [],
            titles=titles,
        ):
            spoken = ROW_LANGUAGES[language]
            raise HTTPException(
                status_code=422,
                detail=(
                    f"In {spoken}, the row “{change.old}” is “{change.new}”, and another row already has that name. "
                    f"Rename one of them, then choose {spoken} again."
                ),
            )
