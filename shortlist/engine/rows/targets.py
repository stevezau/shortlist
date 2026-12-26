"""Which libraries a row is built in, and which rows can want the same title in one of them."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from shortlist.engine.clients.plex_pms import is_trailer_library, section_kind
from shortlist.engine.models import (
    EngineConfig,
    MediaType,
    RowSpec,
    UserProfile,
)
from shortlist.engine.rows.placeholders import (
    fill_theme,
    season_renderings,
    uses_season,
)
from shortlist.engine.rows.titles import raw_row_template, render_row_name


def _allowed_media(media: str) -> set[MediaType]:
    """Which media types a row writes to. 'both' -> movies and shows; else that one type."""
    if media == "both":
        return {MediaType.MOVIE, MediaType.SHOW}
    return {MediaType(media)}


def sections_for_keys(sections: list, library_keys: Iterable[str | int]) -> list:
    """The sections a row's ``library_keys`` name, in ``sections`` order.

    str() on BOTH sides is load-bearing: the pool-narrowing half of the decision
    (row_pools.row_library_index) coerces too, so if either side ever compared an int the two would
    silently disagree — the row would curate fine and land in no library at all.
    """
    wanted = {str(key) for key in library_keys}
    return [s for s in sections if str(s.key) in wanted]


def target_sections(sections: list, spec: RowSpec) -> list:
    """The libraries this row delivers into: the specific ones it named (``library_keys``), else
    every library of an allowed media type. A named key that no longer exists is simply skipped.

    A trailer row builds only in the trailer libraries, and no other row ever builds there."""
    allowed = _allowed_media(spec.media)
    if spec.write_media is not None:
        allowed &= spec.write_media
    candidates = [s for s in sections if section_kind(s) in allowed and is_trailer_library(s) == spec.trailer_row]
    return sections_for_keys(candidates, spec.library_keys) if spec.library_keys else candidates


def rows_can_share_a_library(
    media_a: str, keys_a: Iterable[str | int], media_b: str, keys_b: Iterable[str | int]
) -> bool:
    """Whether two rows could ever build in the same library, answered without reading Plex.

    The duplicate-title check's scope (issue #121): per-person rows are told apart by title only
    WITHIN a library, so two rows may share a title exactly when this is False. Deliberately static —
    an empty ``library_keys`` follows the server and picks up libraries added later, so the only safe
    "no" is one that holds for every library the server could ever have: media types that never meet,
    or two named library sets with nothing in common. It errs towards "yes" (a refused save) and never
    towards "no" (two rows on one collection); `test_delivery_renames.py::TestRowsCanShareALibrary` pins that
    against `target_sections`.
    """
    media_types_meet = bool(_allowed_media(media_a) & _allowed_media(media_b))
    named_sets_apart = bool(keys_a) and bool(keys_b) and not {str(k) for k in keys_a} & {str(k) for k in keys_b}
    return media_types_meet and not named_sets_apart


def titles_other_rows_build(
    sections: list, profile: UserProfile, config: EngineConfig, rows: list[RowSpec], slug: str
) -> set[tuple[str, str]]:
    """``{(section key, display title)}`` that this person's OTHER per-person rows build under.

    The guard every title match on a removal, rename or poster reset applies (issue #121). All of a
    person's rows share one label and one invisible marker, so a title is the only thing telling them
    apart — and it tells them apart only WITHIN a library. Two rows may share a title when they build in
    different libraries, so row A's title found in a library row B builds in is B's collection, not a
    leftover of A's, whatever library A used to build in.

    Rendered without picks, exactly as the removal paths render their own row. A ``{top_seed}`` row
    therefore claims only its fallback name, the one title it can be predicted to wear.
    """
    claimed: set[tuple[str, str]] = set()
    for other in rows:
        if other.slug == slug or other.shared:
            continue
        if not other.is_for(profile.plex_account_id):
            continue  # builds nothing for this person, so no title of theirs can be its collection
        # A seasonal row claims the title of EVERY season, not only tonight's: its collection wears
        # whichever season it was last built for. Claiming more only ever removes less.
        # A themed row's name follows its theme, which is known without picks: fill it, or its title
        # renders empty and the row claims nothing.
        # ...from THIS person's theme: an explore row wears a different one for each person.
        raw = fill_theme(raw_row_template(other, profile, config), other.for_person(profile.slug).theme)
        templates = season_renderings(raw, config.season_catalogue()) if uses_season(raw) else [raw]
        # Every library it builds in, not only the ones this refresh writes: the titles are still its own.
        for section in target_sections(sections, replace(other, write_media=None)):
            for template in templates:
                display = render_row_name(
                    template,
                    profile,
                    [],
                    library_name=getattr(section, "title", "") or "",
                    fallback_name=other.fallback_name,
                )
                if display:
                    claimed.add((str(section.key), display))
    return claimed


def titles_only_others_build(
    sections: list, profile: UserProfile, config: EngineConfig, rows: list[RowSpec], spec: RowSpec
) -> set[tuple[str, str]]:
    """`titles_other_rows_build`, less the names ``spec`` builds under itself.

    A collection wearing one of these is some other row's by name, so a ledger key of ``spec``'s that points at it
    is not believed: ratingKeys are rowids that Plex reuses.
    """
    claimed = titles_other_rows_build(sections, profile, config, rows, spec.slug)
    if not claimed:
        return claimed  # nothing to take names from, so ``spec``'s own are not rendered
    return claimed - titles_other_rows_build(sections, profile, config, [spec], slug="")
