"""Drawing a row's poster: what it says and the image itself. Nothing here writes to Plex."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from loguru import logger

from shortlist.engine.clients.plex_pms import is_trailer_library
from shortlist.engine.clients.poster import PosterArtist
from shortlist.engine.models import (
    EngineConfig,
    Pick,
    PosterSpec,
    RowSpec,
    UserProfile,
)
from shortlist.engine.rows.placeholders import (
    TOP_SEED,
    fill_season,
    fill_theme,
    names_a_person,
    names_a_seed,
    uses_theme,
)
from shortlist.engine.rows.targets import target_sections
from shortlist.engine.rows.titles import render_row_name, resolve_row_template, seed_source


def season_poster(spec: RowSpec) -> PosterSpec | None:
    """The row's poster with its season filled into the text lines; None when the row has no poster."""
    if spec.poster is None or (spec.season is None and spec.theme is None):
        return spec.poster
    # An Explore theme is written from one person's watching.
    own_theme = any(spec.theme == theme for _slug, theme in spec.person_themes)
    return replace(
        spec.poster,
        title=fill_theme(fill_season(spec.poster.title, spec.season), spec.theme),
        subtitle=fill_theme(fill_season(spec.poster.subtitle, spec.season), spec.theme),
        personal=own_theme and (uses_theme(spec.poster.title) or uses_theme(spec.poster.subtitle)),
    )


def render_poster_text(field_value: str, profile: UserProfile, picks: list[Pick], library_name: str) -> str:
    """Fill a poster text field's placeholders (``{user}``/``{library_name}``/``{top_seed}``) for the
    user and library it lands on, using the same helper delivery uses for titles.

    ``render_row_name`` returns "" when a field cannot be filled — a blank one, or a ``{top_seed}``
    with no seed — so the text is dropped rather than becoming "✨ Picked for You". This was the one
    place that already refused a substitute; row titles now behave the same way (issue #84), so the
    special-casing that used to be needed here is gone.
    """
    field_value = field_value.strip()
    if not field_value:
        return ""
    return render_row_name(field_value, profile, picks, library_name=library_name)


# Poster modes that produce an image from text (vs "upload", which carries its own bytes). Each is also
# the name of the render engine the injected artist is asked for.
POSTER_TEXT_MODES = ("text", "ai")


def poster_request(poster: PosterSpec, profile: UserProfile, picks: list[Pick], library_name: str) -> dict:
    """What the artist is asked to draw for one person's row in one library: `PosterArtist.render`'s arguments."""
    request: dict = {
        "title": render_poster_text(poster.title, profile, picks, library_name),
        "subtitle": render_poster_text(poster.subtitle, profile, picks, library_name),
        "style": poster.style,
        "engine": poster.mode,
    }
    # Asked of the template: the filled text no longer says where a name or a title came from.
    if request["engine"] == "ai" and (
        poster.personal or names_a_person(poster.title) or names_a_person(poster.subtitle)
    ):
        request["personal"] = True
    return request


class _DrawnPosters:
    """The posters one row's delivery uploads, drawn beforehand: `render` only looks one up."""

    def __init__(self) -> None:
        self.images: dict[tuple[str, str, str, str, bool], bytes | None] = {}

    def render(self, *, title: str, subtitle: str, style: str, engine: str, personal: bool = False) -> bytes | None:
        return self.images.get((title, subtitle, style, engine, personal))


def draw_posters(
    profile: UserProfile,
    picks: list[Pick],
    config: EngineConfig,
    spec: RowSpec,
    *,
    sections: list,
    section_index: dict[str, dict[int, int]],
    section_picks: dict[str, list[Pick]],
    artist: PosterArtist | None,
) -> PosterArtist | None:
    """Draw a row's posters before its Plex writes, and return the artist `deliver_rows` should be given.

    Drawing can take minutes on an image model and delivery holds the run's one Plex write lock, so every
    other row would wait on it, and so would the exclude that hides a person's first row. Takes the arguments
    `deliver_rows` takes, so it asks for what each library's upload will. A poster that fails to draw leaves
    that row with Plex's own artwork, and a dry run draws nothing.

    Returns:
        ``artist`` itself when there is nothing to draw, else one that only hands back what was drawn.
    """
    poster = season_poster(spec)
    if artist is None or config.dry_run or poster is None or poster.mode not in POSTER_TEXT_MODES:
        return artist
    drawn = _DrawnPosters()
    template = resolve_row_template(spec, profile, config)
    for section in target_sections(sections, spec):
        own = library_picks(section, section_picks, section_index)
        library_name = getattr(section, "title", "") or ""
        if not own or not render_row_name(
            template, profile, seed_source(own, picks), library_name=library_name, fallback_name=spec.fallback_name
        ):
            continue  # delivery writes no row here
        request = poster_request(poster, profile, own, library_name)
        key = (
            request["title"],
            request["subtitle"],
            request["style"],
            request["engine"],
            request.get("personal", False),
        )
        if key in drawn.images:
            continue
        try:
            image = artist.render(**request)
            if image is None and poster.mode == "text" and names_a_seed(poster.title):
                # The font can't draw this film's title, and the poster on Plex still names an earlier one.
                title = poster.title.replace(TOP_SEED, "")
                request["title"] = render_poster_text(title, profile, own, library_name)
                image = artist.render(**request)
            drawn.images[key] = image
        except Exception as exc:  # cosmetic: a poster must never break delivery
            # Only the exception TYPE, not its message: a provider auth error can carry a key fragment.
            logger.warning("{}: couldn't draw the poster ({})", profile.username, type(exc).__name__)
    return drawn


def library_picks(
    section: Any, section_picks: dict[str, list[Pick]], section_index: dict[str, dict[int, int]]
) -> list[Pick]:
    """One library's own picks, under its own ratingKeys: a Plex collection holds only its library's items.

    A trailer library is in no index, so a trailer row's picks carry their stand-in's key already.
    """
    if is_trailer_library(section):
        return list(section_picks.get(str(section.key), []))
    keys = section_index.get(str(section.key), {})
    return [
        replace(p, rating_key=keys[p.tmdb_id]) for p in section_picks.get(str(section.key), []) if p.tmdb_id in keys
    ]
