"""Collection delivery: upsert, order, label, promote — touching only what Shortlist owns."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, cast

from loguru import logger
from plexapi.collection import Collection
from plexapi.library import LibrarySection

from shortlist.engine import placeholders
from shortlist.engine.clients.plex_pms import (
    CollectionRejectedItems,
    PlexClient,
    create_or_remove_stray,
    failure_summary,
    is_pms_overload,
    is_smart,
    plex_status,
    section_kind,
    smart_row_sort,
)
from shortlist.engine.clients.poster import PosterArtist
from shortlist.engine.marker import MARKER_LENGTH, has_marker, log_title, marker_account, row_marker, strip_marker
from shortlist.engine.models import (
    LABEL_PREFIX,
    PLEX_SORTS,
    SHARED_SLUG_PREFIX,
    CollectionDiff,
    EngineConfig,
    MediaType,
    Pick,
    PosterSpec,
    RowSpec,
    UserProfile,
    WrittenDetails,
    is_shared_label,
    owner_labels,
)
from shortlist.engine.placeholders import (
    fill_season,
    fill_theme,
    names_a_person,
    names_a_seed,
    needs_a_run,
    season_renderings,
    uses_season,
    uses_theme,
)
from shortlist.engine.privacy import row_group_labels

#: What `rename_or_keep` did: the row has its new name, it kept its old one, or it has to be rebuilt to
#: get the new one.
RENAMED, KEPT, REBUILD = "renamed", "kept", "rebuild"
#: KEPT because a collection in this very library has the name: the one refusal nothing here can fix.
HELD = "held"

#: The name a helper collection moves to once it has freed a row's name (`_reclaim_orphaned_name`). A
#: helper still standing is debris from a stopped run: `sweep_broken_rows` deletes it and promotion skips it.
FREED_NAME_PREFIX = "Shortlist freed name "
#: `sweep_broken_rows` files a deleted helper under this prefix + the owner's slug, not the slug alone:
#: that key lists a person's deleted ROWS, and a helper was never one.
FREED_NAME_HELPER_KEY = "freed-name helper:"
_FREED_NAME = re.compile(rf"^{re.escape(FREED_NAME_PREFIX)}[0-9a-f]{{12}}$")


#: A row's membership, sort and smart-rule writes are tried once: the row's own retry
#: (`row_delivery.deliver_with_retry`) repeats them, and backs off with the write lock released.
_ROW_WRITE_ATTEMPTS = 1


def is_name_freeing_helper(title: str) -> bool:
    """Is this collection a helper `_reclaim_orphaned_name` left behind (its marker aside)?"""
    return isinstance(title, str) and bool(_FREED_NAME.match(strip_marker(title)))


def rename_or_keep(
    plex: PlexClient,
    collection: Collection,
    title: str,
    profile: UserProfile,
    section: LibrarySection,
    *,
    label: str,
    marker: str,
    spare_item: object | None = None,
    read_spare_item: Callable[[], object | None] | None = None,
) -> str:
    """Rename a row in place. Returns RENAMED, KEPT (Plex refused and nothing could fix it), or REBUILD.

    ``spare_item`` is one item of the row, to create a helper with; ``read_spare_item`` reads one only if a
    helper turns out to be needed, for a caller that has not read the row's items.
    HELD is KEPT for the one reason worth telling a person: something in that library has the name.

    A collection's title is a row in Plex's server-wide `tags` table, and that row outlives the
    collection. A rename answers 409 while ANY other row has the name, and a create with the name is
    never refused, it reuses the row (tests/fixtures/pms_collection_title_tags.json). So a refusal means
    one of three things holds the name:

    - An ORPHAN, left by a deleted collection. The pre-#119 rebuild deleted rows nightly, so a
      `{top_seed}` row whose seed comes back meets one: on a large server four rows kept their old seed's name
      every night while the run reported the new one. `_reclaim_orphaned_name` frees it for this row.
    - The same person's row in ANOTHER library (a twin, e.g. two rows sharing a name under #121, or a
      `{top_seed}` row borrowing its seed). Only a create can share that name: REBUILD.
    - A collection in THIS library. Something else really has the name, so the row keeps its own.

    An unguarded `editTitle` once took the whole PERSON down (run 4, 2026-08-15:
    `BadRequest: (409) conflict; …title.value=🎯 Because you watched Ted Lasso…&type=18`), so every
    path here ends with the row's membership still written by the caller. The old title is the safe
    failure: it still carries this account's marker, so nothing becomes visible to anyone new.
    """
    try:
        collection.editTitle(title)
        collection.title = title  # plexapi leaves the object's title as it was; the run's cache keeps it
        return RENAMED
    except Exception as exc:
        if plex_status(exc) != 409:
            raise
    # Best-effort: a failed lookup must never turn a survivable rename into a lost row.
    try:
        holders = [c for c in plex.collections_titled(title) if c.ratingKey != collection.ratingKey]
    except Exception as lookup_error:
        _log_kept(profile, collection, title, section, f"could not check what holds it ({type(lookup_error).__name__})")
        return KEPT
    here = [c for c in holders if str(getattr(c, "librarySectionID", "")) == str(section.key)]
    if here:
        # The ratingKey is what makes it findable in Plex: the title carries invisible marker characters.
        owner = "also a Shortlist row" if has_marker(here[0].title) else "NOT a Shortlist row"
        _log_kept(profile, collection, title, section, f"ratingKey {here[0].ratingKey} here has it, {owner}")
        return HELD
    if holders:
        logger.info(
            "{}: '{}' in '{}' takes the name their row in another library has (ratingKey {}). Plex only lets a "
            "new collection share a name, so this row is rebuilt under it.",
            profile.username,
            log_title(title),
            section.title,
            holders[0].ratingKey,
        )
        return REBUILD
    if spare_item is None and read_spare_item is not None:
        try:
            spare_item = read_spare_item()
        except Exception as exc:  # a failed read leaves the row as it is, never loses it
            _log_kept(profile, collection, title, section, f"could not read the row's titles ({type(exc).__name__})")
            return KEPT
    if _reclaim_orphaned_name(
        plex, collection, title, profile, section, label=label, marker=marker, spare_item=spare_item
    ):
        return RENAMED
    return KEPT


def _required_group_labels(profile: UserProfile) -> tuple[str, ...]:
    """The group labels a row's label write must carry, so a stale empty label read cannot strip them.

    Empty for an uncoded person and for a shared row, whose stand-in profile never has a code.
    """
    return () if profile.group_code is None else row_group_labels(profile.group_code)


def _reclaim_orphaned_name(
    plex: PlexClient, collection, title: str, profile: UserProfile, section, *, label: str, marker: str, spare_item
) -> bool:
    """Free a name a deleted collection left behind and give it to this row. True when the row has it.

    A create with the name takes over its orphaned tag row. Renaming that helper to a unique name moves
    the tag row away, so nothing has the name any more and the row's own rename goes through. The row
    keeps its ratingKey, items and every setting (measured on a real PMS: pms_collection_title_tags.json).
    Never used for a name a live collection has: the helper would share that collection's tag row, and
    renaming the helper would move that collection's tag with it.

    The helper gives the name up first, before anything slow: while it holds the row's exact title, a
    process killed there would leave a collection the next run takes for the row itself. Then it is
    labelled, as a new row is, so it is hidden from everyone the row is, and it is deleted in a `finally`
    (plex-safety rule 7). A helper a killed run left behind carries `FREED_NAME_PREFIX`, which the next
    run's sweep deletes. Its unique name stays behind as an orphan nothing will ever ask for.
    """
    if spare_item is None:
        _log_kept(
            profile, collection, title, section, "a deleted collection left the name behind, and the row is empty"
        )
        return False
    helper = None
    labelled = False
    try:
        helper = create_or_remove_stray(
            plex,
            section,
            title,
            create=lambda: plex.create_collection(section, title, [spare_item]),
            delete=lambda stray: plex.delete_owned_collection(stray),
        )
        freed = f"{FREED_NAME_PREFIX}{uuid.uuid4().hex[:12]}{marker}"
        helper.editTitle(freed)
        # plexapi leaves the object's title as it was, and `delete_owned_collection` proves ownership by the
        # marker on it: a shared row's unmarked name would leave a helper whose label failed undeletable.
        helper.title = freed
        plex.stored_label(helper, label, extra=LABEL_PREFIX, required=_required_group_labels(profile))
        labelled = True
        collection.editTitle(title)
        collection.title = title  # plexapi leaves the object's title as it was; the run's cache keeps it
    except Exception as exc:
        why = f"a deleted collection left the name behind, and freeing it failed ({type(exc).__name__})"
        _log_kept(profile, collection, title, section, why)
        return False
    finally:
        if helper is not None:
            try:
                try:
                    plex.delete_owned_collection(helper)
                except PermissionError:
                    # Created by this very call, so ours whatever its title says: its own rename failed and
                    # left it on the row's name with no marker and no label, which is all that check reads.
                    helper.delete()
            except Exception as exc:
                logger.error(
                    "{}: could not delete the helper collection (ratingKey {}) used to free a row name in '{}' "
                    "({}). {} The next run's sweep deletes it.",
                    profile.username,
                    getattr(helper, "ratingKey", "?"),
                    section.title,
                    type(exc).__name__,
                    "It carries their label, so no one else can see it."
                    if labelled
                    else "It has no label, so other people may see it until then.",
                )
    logger.info(
        "{}: '{}' in '{}' was refused because a deleted collection had left the name behind; freed it and "
        "renamed the row",
        profile.username,
        log_title(title),
        section.title,
    )
    return True


_SORT_WORDS = {
    PLEX_SORTS["rating"]: "Plex rating",
    PLEX_SORTS["newest"]: "release date",
    PLEX_SORTS["shuffle"]: "shuffle",
}


def _sort_change_words(current: str | None, wanted: str | None) -> str:
    """A Plex sort change in plain words, for the diff and the log; an unknown token reads as is."""
    return " -> ".join(_SORT_WORDS.get(t, t) if t else "none" for t in (current, wanted))


@dataclass(frozen=True, kw_only=True)
class _RowWrite:
    """What one library's write of one row needs, whichever way it gets written. Built by `_deliver_one`."""

    plex: PlexClient
    section: Any
    profile: UserProfile
    picks: list[Pick]
    title: str  #: the display name plus the owner's invisible marker: what Plex is told
    label: str
    display: str
    poster: PosterSpec | None
    artist: PosterArtist | None
    order_work: list[tuple] | None
    on_write: Callable[[dict], None] | None
    plex_sort: str | None  #: set when Plex sorts the row (a smart collection)
    dry_run: bool


def _rebuild_under_name(
    row: _RowWrite,
    old,
    *,
    removed: list[str] | None = None,
    on_failure: Callable[[str], None] | None = None,
) -> tuple[CollectionDiff, str, object] | None:
    """Replace a row with a new collection of the same name. None when the create fails, so the caller keeps
    the old collection.

    Two reasons, both the one deliberate exception to #119's "always update in place". Plex lets a new
    collection share a live name but refuses a rename onto it (owner decision 2026-09-14). And a row cannot
    change from hand-picked to Plex-sorted, or back, in place: a smart row is a rule, not a list. Either way the
    row gets a new ratingKey this once, so a tool keyed on the old one loses its settings for this row (the
    #119 trade-off, chosen by the owner). Created and labelled before the old one is deleted, so a failed
    create costs a stale row, never the row.

    `row.plex_sort` is the sort of the NEW row: set, it is created as a smart row Plex sorts. `removed` names what
    the old row held that the new one does not, for the diff. A failed create is logged by the caller, which
    knows why it was rebuilding;
    `on_failure` hands it the failure's type and HTTP status to put in that warning.
    """
    try:
        stored, collection, vanished = _create_labelled_collection(row)
    except Exception as exc:
        reason = failure_summary(exc)
        logger.debug("{}: rebuilding '{}' failed ({})", row.profile.username, row.display, reason)
        if on_failure is not None:
            on_failure(reason)
        return None
    try:
        row.plex.delete_owned_collection(old)
    except Exception as exc:
        logger.warning(
            "{}: rebuilt the row as '{}' in '{}' but could not delete the old collection (ratingKey {}, {}). "
            "It keeps their label, so no one else can see it.",
            row.profile.username,
            row.display,
            row.section.title,
            getattr(old, "ratingKey", "?"),
            type(exc).__name__,
        )
    dead = set(vanished)
    diff = CollectionDiff(
        added=[p.title for p in row.picks if p.rating_key not in dead],
        added_keys=[p.rating_key for p in row.picks if p.rating_key not in dead],
        removed=list(removed or []),
        collection_title=row.display,
        created=True,
    )
    diff.rating_key = _rating_key(collection)
    diff.delivered_keys = [p.rating_key for p in row.picks if p.rating_key not in dead]
    return diff, stored, collection


def _log_kept(profile: UserProfile, collection, title: str, section, why: str) -> None:
    logger.warning(
        "{}: Plex refused to rename '{}' to '{}' in '{}' (409): {}. Keeping the old name; the row's titles "
        "are still updated.",
        profile.username,
        log_title(collection.title),
        log_title(title),
        getattr(section, "title", "?"),
        why,
    )


def named_seed_pick(picks: list[Pick]) -> Pick | None:
    """The pick a `{top_seed}` title names: the best-matching (lowest `rank`) pick that HAS a seed.

    One definition, because two questions must get the same answer: what the title says
    (`top_seed_of`), and whether the watch it names has since moved (`row_cadence.has_seed_moved`). The move
    check once read pick #1 as it stood while the title skipped unseeded picks, so a row led by an
    unseeded pick never saw its seed move and kept naming the old watch every night (issue #133).
    """
    seeded = [p for p in picks if p.seed_title]
    return min(seeded, key=lambda p: p.rank) if seeded else None


def top_seed_of(picks: list[Pick]) -> str:
    """The title `{top_seed}` renders to: the best-matching pick that actually HAS a seed.

    "Best-matching" is the lowest `rank`, not `picks[0]`. Those were the same thing until a row could
    choose its own display order: `picks` arrives in the order it is written to Plex, so reading
    position 0 renamed a `{top_seed}` row after whichever pick happened to sort first — a shuffled row
    would have picked a new name most nights, rewriting the title on Plex each time. `rank` is stamped
    before ordering and still means "how good a match".

    Skipping the UNSEEDED picks is issue #84. Taking the single best pick's seed "if it has one"
    would render no seed AT ALL whenever the top pick came from a source that seeds nothing (trending,
    popular on this server, a web-search suggestion), falling back to the default title with a dozen
    perfectly good seeded picks right behind it. "No seed" is supposed to mean a cold start.

    When NO pick carries a seed, the title names the watch the row was built from (`lead_seed_title`,
    stamped on every pick). That is issue #133: a new watch with no look-alikes in the library leaves
    a row filled only by sources that seed nothing, and rendering "" there made delivery leave the old
    collection — last watch's title and items — on Plex until a later watch happened to have some.
    """
    named = named_seed_pick(picks)
    if named:
        return named.seed_title or ""
    return next((p.lead_seed_title for p in picks if p.lead_seed_title), "")


def seed_source(section_picks: list[Pick], row_picks: list[Pick]) -> list[Pick]:
    """Which picks name a row IN ONE LIBRARY: its own when they carry a seed, else the whole row's.

    ONE function because two modules need the identical answer. `delivery._deliver_one` renders the
    title Plex is given; `rows.run_user` re-renders it to stamp `placement_titles`, which is how the
    promote phase finds the collection it just wrote. Disagree by one character and promote looks up a
    title delivery never created — the row keeps whatever placement it had, or drops to the no-spec
    default. Two copies of a four-value rule (both seeded / this library seedless / row seedless /
    no row picks at all) is how that drift happens, so there is only one copy.

    A library uses its OWN seed first: a `{top_seed}` row spanning two libraries genuinely follows a
    different watch in each and its titles should say so (pinned by
    test_pipeline_shelf.py::TestPlacement::test_a_top_seed_row_records_a_placement_title_per_library).
    Borrowing is the step BEFORE giving up and using the default name — issue #84, where a
    `movies & shows` row whose seeds were all films delivered the seeded title to Movies and
    "✨ Picked for You" to TV, so one row appeared twice under two names on the same person's Plex.

    Since issue #133 it borrows only when this library has no watch of its OWN: `top_seed_of` falls
    back to the library's lead seed first, so a TV row whose show has no look-alikes in the library
    names that show rather than the film the person watched.
    """
    return section_picks if top_seed_of(section_picks) else row_picks


def _fill(template: str, profile: UserProfile, top_seed: str, library_name: str) -> str:
    """Substitute the placeholders and tidy the spacing. No fallbacks, no opinions."""
    rendered = (
        template.replace(placeholders.TOP_SEED, top_seed)
        .replace(placeholders.USER, profile.display_name)
        .replace(placeholders.LIBRARY_NAME, library_name)
    )
    # A {library_name} title with no (or a padding-adjacent) library leaves double spaces where the
    # placeholder was — collapse runs of whitespace so the human title reads clean either way.
    return " ".join(rendered.split()) if placeholders.LIBRARY_NAME in template else rendered.strip()


def render_row_name(
    template: str,
    profile: UserProfile,
    picks: list[Pick],
    library_name: str = "",
    fallback_name: str = "",
) -> str:
    """Render the row title as a HUMAN reads it — no marker. **"" means this row has no name.**

    ``library_name`` fills the ``{library_name}`` placeholder with the delivering library's own name,
    so the same row gets a distinct title per library (a privacy requirement: per-person rows share one
    label and are told apart only by title). Every caller that renders a title to MATCH a collection on
    the PMS — deliver, promote, mute/retire, rename — must pass the SAME library name delivery used, or
    it would look for a title delivery never wrote and silently no-op (a row could stay unhidden).

    The seed comes from the best-matching pick that HAS one — see `top_seed_of`.

    **Returning "" is the point of this function** (issue #84). A `{top_seed}` template needs a pick
    that traces back to something the person watched, and someone below the history threshold has
    none — their picks come from the cold-start fill and carry no seed at all. This used to answer
    with a hardcoded "✨ Picked for You", which on a 22-user server with a French row-name template
    put "✨ Picked for You" on 19 people's Plex: not the operator's words, and a claim about a watch
    that never happened. `fallback_name` is the operator's own answer to that — and when they have
    not given one, the honest result is no name, which the caller must read as "do not build this row
    for this person". Nothing here invents a title. `render_poster_text` has always worked this way;
    row titles simply never did.
    """
    top_seed = top_seed_of(picks)
    # A season placeholder still standing here had no season to fill it (`resolve_row_template` fills
    # them), so it is unfillable exactly as a `{top_seed}` with no seed is.
    unfillable = (names_a_seed(template) and not top_seed) or uses_season(template) or uses_theme(template)
    rendered = "" if unfillable else _fill(template, profile, top_seed, library_name)
    if rendered:
        return rendered
    # The row's own name could not be produced — a `{top_seed}` with nothing to name, or a template
    # that is blank once rendered. Fall back only to what the OPERATOR wrote, and only if that itself
    # can be rendered: a fallback that also needs a seed (or a season) is no fallback at all.
    if fallback_name and not needs_a_run(fallback_name):
        return _fill(fallback_name, profile, "", library_name)
    return ""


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
_POSTER_TEXT_MODES = ("text", "ai")


def _poster_request(poster: PosterSpec, profile: UserProfile, picks: list[Pick], library_name: str) -> dict:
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
    if artist is None or config.dry_run or poster is None or poster.mode not in _POSTER_TEXT_MODES:
        return artist
    drawn = _DrawnPosters()
    template = resolve_row_template(spec, profile, config)
    for section in target_sections(sections, spec):
        own = _library_picks(section, section_picks, section_index)
        library_name = getattr(section, "title", "") or ""
        if not own or not render_row_name(
            template, profile, seed_source(own, picks), library_name=library_name, fallback_name=spec.fallback_name
        ):
            continue  # delivery writes no row here
        request = _poster_request(poster, profile, own, library_name)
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
            drawn.images[key] = artist.render(**request)
        except Exception as exc:  # cosmetic: a poster must never break delivery
            # Only the exception TYPE, not its message: a provider auth error can carry a key fragment.
            logger.warning("{}: couldn't draw the poster ({})", profile.username, type(exc).__name__)
    return drawn


def apply_poster(
    plex: PlexClient,
    collection: Collection | None,
    poster: PosterSpec | None,
    profile: UserProfile,
    picks: list[Pick],
    *,
    library_name: str,
    artist: PosterArtist | None,
    dry_run: bool,
) -> None:
    """Set a row's custom poster on its Plex collection — best-effort and cosmetic.

    Only ever touches the artwork of a collection Shortlist owns, does not promote or change any
    filter, and NEVER raises into delivery: a failed poster leaves the row exactly as it was, just
    with Plex's own artwork. "text" always works (Pillow, no key); "ai" needs an image-capable
    provider and is quietly skipped otherwise so the row still delivers.
    """
    if poster is None or not poster.mode:
        return
    try:
        if dry_run:
            logger.info("[dry-run] {}: would set a {} poster on this row", profile.username, poster.mode)
            return
        if poster.mode == "upload":
            image = poster.image
        elif poster.mode in _POSTER_TEXT_MODES:
            if artist is None:
                logger.debug("{}: no poster artist available — skipping poster in '{}'", profile.username, library_name)
                return
            image = artist.render(**_poster_request(poster, profile, picks, library_name))
        else:
            return
        if not image:
            logger.debug("{}: {} poster produced no image — leaving Plex artwork", profile.username, poster.mode)
            return
        if collection is None:  # only a dry run has no collection yet
            return
        plex.upload_poster(collection, image)
        logger.info("{}: set a {} poster on this row in '{}'", profile.username, poster.mode, library_name)
    except Exception as exc:  # cosmetic: a poster must never break delivery
        # Log only the exception TYPE, not its message — a provider auth error can carry a key fragment.
        logger.warning("{}: couldn't set the poster ({})", profile.username, type(exc).__name__)


def render_description(template: str, profile: UserProfile, picks: list[Pick], library_name: str) -> str:
    """Fill a row description's placeholders for the collection it lands on. **"" means none.**

    The same placeholders and the same refusal as a row name — a `{top_seed}` with nothing watched gives
    no description rather than a sentence about a watch that never happened (issue #84). But NOT
    `_fill`: that collapses whitespace around `{library_name}`, which is right for a one-line title and
    would flatten a description typed over several lines.
    """
    top_seed = top_seed_of(picks)
    if (
        not template.strip()
        or (names_a_seed(template) and not top_seed)
        or uses_season(template)
        or uses_theme(template)
    ):
        return ""
    return (
        template.replace(placeholders.TOP_SEED, top_seed)
        .replace(placeholders.USER, profile.display_name)
        .replace(placeholders.LIBRARY_NAME, library_name)
        .strip()
    )


def _field_change(wanted: str, current: str | None, written: str | None) -> tuple[str, str | None]:
    """What one text field needs: ``("set" | "cleared" | "", the value to record afterwards)``.

    A wanted value is set unless Plex already holds it. An empty one hands back only what Shortlist
    wrote, and only while Plex still holds exactly that: anything else was put there since, by a person
    or another tool, and is theirs. The record is forgotten either way.
    """
    if wanted:
        return ("" if current == wanted else "set"), wanted
    if written is not None and current == written:
        return "cleared", None
    return "", None


def apply_row_details(
    plex: PlexClient,
    collection: Collection | None,
    spec: RowSpec,
    profile: UserProfile,
    picks: list[Pick],
    *,
    display: str,
    library_name: str,
    written: WrittenDetails,
    dry_run: bool,
) -> tuple[WrittenDetails, dict[str, str]]:
    """Put a row's description and sort-title prefix on its Plex collection (issue #120).

    Cosmetic and privacy-neutral — it never touches a label, a filter or promotion — and it NEVER raises
    into delivery: a failed write leaves the collection as it was and keeps the old ledger record.

    An empty field is hands-off, which is what keeps a value set in agregarr or Kometa intact: the
    collection is not even read unless this row sets a field, or the ledger says Shortlist once did.

    Args:
        plex: The Plex client.
        collection: This row's collection in the library, or None in a dry run that would create it.
        spec: The row, carrying ``description`` and ``sort_title_prefix``.
        profile: Whose collection this is; fills ``{user}`` in the description.
        picks: The picks the row's title is named from (``seed_source``), for ``{top_seed}``.
        display: The row's name as delivered, marker-stripped — the sort title is prefix + this.
        library_name: The delivering library's name, for ``{library_name}``.
        written: What the ledger says Shortlist last wrote to this collection.
        dry_run: Log the would-be change instead of writing it.

    Returns:
        The ledger record after this call, and ``{"description"|"sort_title": "set"|"cleared"}`` for
        every field changed (or that would be, in a dry run).
    """
    prefix = spec.sort_title_prefix if spec.sort_title_prefix.strip() else ""
    if not (spec.description.strip() or prefix or written.summary is not None or written.title_sort is not None):
        return written, {}
    try:
        wanted = {
            "summary": render_description(
                fill_theme(fill_season(spec.description, spec.season), spec.theme), profile, picks, library_name
            ),
            "titleSort": f"{prefix}{display}" if prefix else "",
        }
        clearing = collection is not None and (
            (written.summary is not None and not wanted["summary"])
            or (written.title_sort is not None and not wanted["titleSort"])
        )
        # A clear compares against what Plex holds NOW. The cached listing was read at the top of the
        # run, possibly hours ago, and a value somebody set since then is theirs to keep.
        current = plex.reread_collection(collection) if clearing and collection is not None else collection
        summary_change, summary_after = _field_change(
            wanted["summary"], getattr(current, "summary", None), written.summary
        )
        sort_change, sort_after = _field_change(
            wanted["titleSort"], getattr(current, "titleSort", None), written.title_sort
        )
        after = WrittenDetails(summary=summary_after, title_sort=sort_after)
        # None hands a field back to Plex (blank + unlock). No title is ever sent with it: rows are found
        # by title, and the one this object holds is stale after a rename.
        fields = {
            name: (wanted[name] if change == "set" else None)
            for name, change in (("summary", summary_change), ("titleSort", sort_change))
            if change
        }
        changes = {
            name: change for name, change in (("description", summary_change), ("sort_title", sort_change)) if change
        }
        if not fields:
            return after, {}
        if dry_run:
            logger.info(
                "[dry-run] {}: would set this row's {} in '{}' (None = hand back to Plex)",
                profile.username,
                fields,
                library_name,
            )
            return written, changes
        if collection is None:  # only a dry run has no collection yet
            return written, {}
        plex.edit_collection_fields(collection, fields)
    except Exception as exc:  # cosmetic: a description must never break delivery
        logger.warning(
            "{}: couldn't update this row's description/sort title in '{}' ({})",
            profile.username,
            library_name,
            type(exc).__name__,  # the type only — a PMS error message can carry a tokened URL
        )
        return written, {}
    logger.info("{}: set this row's {} in '{}' (None = handed back to Plex)", profile.username, fields, library_name)
    return after, changes


def resolve_row_template(spec: RowSpec, profile: UserProfile, config: EngineConfig) -> str:
    """The row-name template to render, most-specific wins: the row's own template, else the user's
    per-user override, else the global default.

    This MUST be the single source of truth for that precedence. The promote phase renders the
    delivered collection's title from the same resolution to find the row it just wrote; if a caller
    resolved the template differently, promote would look for a title delivery never created and the
    row's placement/privacy promotion would silently no-op (plex-safety: a row could stay unhidden).
    """
    return fill_theme(fill_season(raw_row_template(spec, profile, config), spec.season), spec.theme)


def raw_row_template(spec: RowSpec, profile: UserProfile, config: EngineConfig) -> str:
    """The template `resolve_row_template` starts from, before the row's season is filled in.

    For the question "can this row's title be predicted at all": a seasonal row's collection wears
    whichever season it was last built for, which need not be tonight's.
    """
    return spec.name_template or (profile.row_name_template or config.row_name_template)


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
    every library of an allowed media type. A named key that no longer exists is simply skipped."""
    allowed = _allowed_media(spec.media)
    candidates = [s for s in sections if section_kind(s) in allowed]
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
        for section in target_sections(sections, other):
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


@dataclass
class RowDeliveryRetry:
    """Evidence owned by one person's single row-retry chain, never reused by another delivery."""

    confirmations: dict[tuple[int, str, str, str], dict] = field(default_factory=dict)
    boundaries: dict[tuple[int, str, str, str], dict] = field(default_factory=dict)
    #: The item removals this chain has sent, so a retry does not repeat one that answered (`_remove_items`).
    removals: dict[tuple[int, int], bool] = field(default_factory=dict)

    @staticmethod
    def _same_membership(left: dict, right: dict) -> bool:
        def signature(entry: dict) -> tuple:
            return (
                entry["rating_key"],
                frozenset((p["tmdb_id"], p["media_type"], p["rating_key"]) for p in entry["picks"]),
                None if entry["audience"] is None else frozenset(entry["audience"]),
                frozenset(entry["muted"]),
            )

        return signature(left) == signature(right)

    def confirmed(
        self, identity: tuple[int, str, str, str], entry: dict, previous: dict | None, one: CollectionDiff
    ) -> None:
        """Retain the first boundary, but reuse its start only across an explicitly unchanged reread."""
        self.boundaries.setdefault(
            identity,
            {key: entry[key] for key in ("row_slug", "library_key", "rating_key", "delivered_at")},
        )
        if {p["rating_key"] for p in entry["picks"]} != set(one.delivered_keys):
            return  # incomplete title identity cannot establish continuous membership
        if previous is not None and one.membership_unchanged and self._same_membership(previous, entry):
            entry["delivery_id"] = previous["delivery_id"]
            entry["delivered_at"] = previous["delivered_at"]
        self.confirmations[identity] = entry


def deliver_rows(
    plex: PlexClient,
    profile: UserProfile,
    picks: list[Pick],
    config: EngineConfig,
    spec: RowSpec,
    *,
    sections: list,
    section_index: dict[str, dict[int, int]],
    section_picks: dict[str, list[Pick]],
    sole_row: bool = True,
    delivered_keys: dict[str, int] | None = None,
    other_rows_keys: dict[str, frozenset[int]] | None = None,
    other_rows_names: set[tuple[str, str]] | None = None,
    dry_run: bool = False,
    stored_labels: dict[str, str] | None = None,
    diff: CollectionDiff | None = None,
    breakdown: list[dict] | None = None,
    poster_artist: PosterArtist | None = None,
    order_work: list[tuple] | None = None,
    on_write: Callable[[dict], None] | None = None,
    on_label_stored: Callable[[], None] | None = None,
    written_details: dict[str, WrittenDetails] | None = None,
    retry_state: RowDeliveryRetry | None = None,
    plex_sort: str | None = None,
) -> None:
    """Deliver one row's picks as one collection per targeted library.

    `spec` is the row being delivered. It builds in those of `sections` it targets, and each library is
    given its own list from `section_picks` ({section key -> picks}), under that library's own ratingKeys
    (`section_index`: {section key -> {tmdb id -> ratingKey}}). `picks` is the whole row's list, which names
    a library whose own picks carry no seed.

    `delivered_keys` is {section key -> ratingKey} for THIS row and user, from the delivery ledger. It
    is how a title that no longer renders is recognised as this row's rather than orphaned and rebuilt
    — see `_deliver_one`. Empty is always safe: delivery falls back to matching by title.

    `other_rows_keys` is {section key -> ratingKeys} the ledger gives this user's OTHER rows. Duplicate cleanup
    never deletes one, so two rows that render one title cannot delete each other's collection. Empty is safe
    only when the person has no colliding rows; the caller passes what the ledger holds.

    `other_rows_names` is {(section key, display title)} of this user's other rows that the ledger records no
    collection for in that library (`titles_only_others_build`): only the name says which collection is theirs, so
    `delivered_keys` never retitles one wearing it.

    `on_write` receives each library's pending change (``{"row", "library"}`` plus ``"creating"`` or
    ``"adding"``/``"removing"`` counts) just before its membership writes start, so a run can show what
    it is doing while a slow write is in flight. Never called for an unchanged row or a dry run.

    `on_label_stored` is called each time a library's label lands in `stored_labels` — after that library's
    write (including its browse-hide and poster) returns, before the next library is written. That is when
    a person's first row can be excluded (`pipeline._deliver_phase`).

    `plex_sort` is the sort Plex applies when it sorts this row (`models.plex_sort(spec)`), else None. Set, each
    library's row is a smart collection over a fixed id list instead of a hand-picked one, and a row of the other
    kind is rebuilt once (see `_deliver_one`).

    `written_details` is {section key -> what Shortlist last wrote to that collection's summary and sort
    title}, from the ledger; each breakdown entry reports the record after this run. Empty is safe: a
    cleared field then hands nothing back.

    `stored_labels` and `diff` are caller-owned accumulators, written the moment the PMS confirms
    each library's row. A user gets a row per library, so delivery can half-succeed: if the second
    library raises after the first row was created and labelled, a local accumulator would be
    discarded with the exception — and that row would then be missing from `stored_labels`, so NO
    other user's share filter would exclude it. A live row nobody's filter hides is the exact leak
    this whole change exists to prevent, so partial progress has to survive the failure.

    Nothing is recorded in `stored_labels` when nothing was delivered: the requested label is not the
    stored one. Plex title-cases labels, the excludes written onto other users' shares are matched
    case-insensitively, and a wrongly-cased exclude would therefore look "already present" forever and
    never heal.

    A row is built per library because a Plex collection lives in exactly one library, and the
    share-filter excludes that hide it (`filterMovies` / `filterTelevision`) are applied per
    library. A collection holding the wrong type is matched by neither filter and is therefore
    impossible to hide — so "one collection per library" is a privacy requirement, not a nicety.

    A library the user has no picks for is LEFT ALONE: a row nobody wrote to this run still holds
    its items and its label, so the excludes on everyone else's share still hide it. It is merely
    stale, and deleting it would destroy an established row every time an upstream hiccup (a TMDB
    404, a lopsided candidate pool) left a library with no picks for one night.

    Broken rows are NOT this function's problem: `sweep_broken_rows` has already removed them,
    server-wide, before any of this ran — both the kind Plex cannot hide and the kind that shares
    a collection tag with other users' rows.
    """
    # Per-person rows carry the user's shared label; shared rows carry their own. Shared rows use a
    # fixed marker (there's no single owner account) so they resolve to one stable membership.
    wanted_label = spec.label or f"{LABEL_PREFIX}_{profile.slug}"
    marker = row_marker(0) if spec.shared else row_marker(profile.plex_account_id)
    template = resolve_row_template(spec, profile, config)
    # The key `stored_labels` is filed under: per-person rows collapse to one entry per user (all
    # their rows share one label); a shared row files under its own `shared_<slug>` key.
    stored_key = f"{SHARED_SLUG_PREFIX}_{spec.slug}" if spec.shared else profile.slug

    combined = diff if diff is not None else CollectionDiff()
    combined.collection_title = render_row_name(template, profile, picks, fallback_name=spec.fallback_name)

    for section in target_sections(sections, spec):
        this_section = _library_picks(section, section_picks, section_index)
        if not this_section:
            continue
        identity = (profile.plex_account_id, profile.slug, spec.slug, str(section.key))
        # An attempt that fails before confirming must invalidate continuity. Its earlier known
        # boundary remains separate, so an exhausted retry cannot extend the old row's eligibility.
        previous = retry_state.confirmations.pop(identity, None) if retry_state is not None else None
        # Per-library timing: this is the one place we can see that (e.g.) a TV row costs 6x a Movies
        # row, which points straight at removeItems (one DELETE per item) on a full-turnover row. The
        # PMS timing adapter breaks each of those calls down further (perf diag 2026-07-19).
        _one_start = time.monotonic()
        duplicates_before = len(combined.duplicates_removed)
        written = _deliver_one(
            plex,
            section,
            profile,
            this_section,
            template,
            wanted_label,
            marker,
            sole_row,
            # The row's whole pick list for the TITLE; `this_section` is the content. See _deliver_one.
            title_picks=picks,
            # Must be the SAME value every other renderer of this row's title uses — remove, the
            # placement stamp, promote, rename. A site that forgets it renders a different title, and
            # then looks for a collection delivery never wrote (issue #84).
            fallback_name=spec.fallback_name,
            # This library's entry only: a row has one collection per library, and a key from a
            # DIFFERENT library must never be allowed to match here.
            delivered_key=(delivered_keys or {}).get(str(section.key)),
            claimed_keys=(other_rows_keys or {}).get(str(section.key), frozenset()),
            claimed_names=frozenset(name for key, name in other_rows_names or () if key == str(section.key)),
            dry_run=dry_run,
            # Filled as each delete lands rather than merged from `one` below: if this library's own write then
            # raises, `one` never comes back and a delete that happened would reach no events row (rule 10).
            duplicates_audit=combined.duplicates_removed,
            poster=season_poster(spec),
            artist=poster_artist,
            order_work=order_work,
            on_write=on_write,
            plex_sort=plex_sort,
            removals=retry_state.removals if retry_state is not None else None,
        )
        if written is None:  # left for another run: nothing of this row's is there to record
            continue
        one, stored, collection = written
        logger.debug(
            "{}: delivered library '{}' (+{} -{} ={}) in {:.1f}s",
            profile.username,
            section.title,
            len(one.added),
            len(one.removed),
            len(one.kept),
            time.monotonic() - _one_start,
        )
        combined.added += one.added
        combined.added_keys += one.added_keys
        combined.removed += one.removed
        combined.kept += one.kept
        combined.deleted += one.deleted
        combined.created = combined.created or one.created
        combined.sort_change = "; ".join(c for c in (combined.sort_change, one.sort_change) if c)
        # Per-(row, library) breakdown for the UI: what changed in THIS library and its own picks,
        # so a run shows "added X to Movies, Y to TV" rather than one merged list.
        entry: dict | None = None
        if breakdown is not None:
            entry = {
                "delivery_id": str(uuid.uuid4()),
                "delivered_at": datetime.now(UTC).isoformat(),
                "audience": sorted(spec.audience) if spec.audience is not None else None,
                "muted": sorted(spec.muted_accounts),
                "row_slug": spec.slug,
                "row_title": one.collection_title,
                # The ledger's handle on this collection. Everything else in this entry describes
                # what CHANGED; this says WHICH Plex object it changed, which is the one thing a
                # later reconcile cannot recompute — a `{top_seed}` title is different every run.
                "rating_key": one.rating_key,
                # What these picks were chosen for, so promotion can tell this library's collection from
                # one a later season left untouched ("" for a row that is not seasonal).
                "season": spec.season.built_for if spec.season else "",
                "library_key": str(section.key),
                "library_title": getattr(section, "title", str(section.key)),
                "added": list(one.added),
                "added_keys": list(one.added_keys),
                "removed": list(one.removed),
                "kept": list(one.kept),
                "deleted": list(one.deleted),
                "duplicates_removed": combined.duplicates_removed[duplicates_before:],
                "created": one.created,
                "sort_change": one.sort_change,
                "picks": [
                    {
                        "rank": p.rank,
                        "title": p.title,
                        # The run page draws each pick's artwork from this key. Without it every
                        # pick on the one screen built to review a run showed a placeholder tile
                        # — the same shape as the bug that made the flat pick list do it, and
                        # invisible for the same reason: a missing poster looks like a title
                        # with no artwork rather than like a field nobody filled in.
                        "rating_key": p.rating_key,
                        "reason": p.reason,
                        "seed_title": p.seed_title,
                        "tmdb_id": p.tmdb_id,
                        "media_type": p.media_type.value,
                        # The run page renders THIS blob, not the picks table — so provenance
                        # has to be here too, or "why was this picked?" is unanswerable on the
                        # one screen built to answer it.
                        "sources": list(p.sources),
                        "affinity": p.affinity,
                        # Release year and TMDB score, for the same reason as provenance above:
                        # the run page renders this blob, and "is this an old title, and is it
                        # any good?" is the first thing asked of a row that looks wrong.
                        "year": p.year,
                        "rating": p.rating,
                        # `rating` is always TMDB's. `order_rating` is what a row sorted on another
                        # service (IMDb via MDBList) was ordered by — shown instead, so the order reads.
                        "rating_source": "tmdb",
                        "order_rating": p.order_rating,
                        "order_rating_source": p.order_rating_source,
                    }
                    for p in this_section
                    if one.delivered_keys is None or p.rating_key in one.delivered_keys
                ],
            }
            if retry_state is not None and not dry_run and one.rating_key > 0 and one.delivered_keys is not None:
                retry_state.confirmed(identity, entry, previous, one)
            breakdown.append(entry)
        # Recorded the instant the PMS confirms the label — if the NEXT library blows up, this
        # row still gets excluded on every other user's share this run.
        #
        # `and stored`, because a row that wrote NOTHING must not touch this. `stored_key` is the
        # person's slug, shared by every one of their rows, so a row that could not be named would
        # otherwise overwrite the real label a NAMEABLE row just recorded with "" — and
        # `desired_excludes` would merge that empty string into every other account's share filter as
        # `label!=Shortlist_bob,,Shortlist_mike`: malformed, and no exclude at all for that person
        # while it stands. This function's own docstring already promised it ("The stored label is
        # None when nothing was delivered"); the code did not keep the promise.
        if stored_labels is not None and not dry_run and stored:
            stored_labels[stored_key] = stored
            if on_label_stored is not None:
                on_label_stored()
        # AFTER the first-row exclude above, never before it: a person's first row is hidden from
        # everyone else before anything cosmetic is written to it (plex-safety rule 1). Named from the
        # same picks `_deliver_one` named the title from, so `{top_seed}` agrees with the title.
        if one.collection_title:
            record, changes = apply_row_details(
                plex,
                collection,
                spec,
                profile,
                seed_source(this_section, picks),
                display=one.collection_title,
                library_name=getattr(section, "title", "") or "",
                written=(written_details or {}).get(str(section.key), WrittenDetails()),
                dry_run=dry_run,
            )
            if entry is not None:
                entry["summary_written"] = record.summary
                entry["title_sort_written"] = record.title_sort
                entry["details_changed"] = changes


def _library_picks(
    section: Any, section_picks: dict[str, list[Pick]], section_index: dict[str, dict[int, int]]
) -> list[Pick]:
    """One library's own picks, under its own ratingKeys: a Plex collection holds only its library's items."""
    keys = section_index.get(str(section.key), {})
    return [
        replace(p, rating_key=keys[p.tmdb_id]) for p in section_picks.get(str(section.key), []) if p.tmdb_id in keys
    ]


def remove_row(
    plex: PlexClient,
    profile: UserProfile,
    config: EngineConfig,
    spec: RowSpec,
    *,
    dry_run: bool,
    diff: CollectionDiff,
    sections: list,
    delivered_keys: dict[str, int] | None = None,
    other_rows: list[RowSpec] | None = None,
    other_rows_keys: dict[str, frozenset[int]] | None = None,
    removed_in: list[str] | None = None,
) -> list[str]:
    """Delete a user's collection for a row they've muted or that a cold start skips, in every library.

    Muting means "you don't get this row" — but a row delivered BEFORE the mute still exists on the
    server, so it must be removed, not merely skipped on the next run. The same is true of a row whose
    `cold_start` is "skip" for someone whose history has thinned out. Deleting only makes the server
    strictly more private (the row's `shortlist_<slug>` label keeps it excluded on every other share
    until it's gone), so this is always safe.

    Static-titled rows — the default row and most custom rows — match on their rendered title. A row
    whose title depends on its picks (a `{top_seed}` template) renders to NOTHING with no picks, and
    per-person rows share one label and are told apart by title ONLY — so there is no title to match
    on at all. A made-up substitute such as "✨ Picked for You" must never be matched: it would find and
    delete whatever else is titled that: the user's live default row, in every library, every run.
    `_retired_rows` guards the identical collision for
    DISABLED rows (`context_builder._retired_rows`).

    ``delivered_keys`` ({section key -> ratingKey}, from the delivery ledger) is how such a row is
    removed anyway: Plex IDENTITY, not a computed title, which is the only handle on a row whose title
    was different every run. Same mechanism `remove_row_collections` uses, and still scoped to
    ``wanted_label``, so identity narrows the search and never widens ownership. Without it an
    unrenderable row is left for a later sweep — which has to mean left ALONE.

    A key that points at a collection wearing a name only another row builds under is not believed
    (`titles_only_others_build`).

    It is used ONLY for an unrenderable title, never as a second matcher for a row that titles fine —
    with one narrower exception: a title another of this person's rows builds under in that library
    (``other_rows``) needs the key AS WELL as the title, so there it only ever removes less.
    ratingKeys are rowids that Plex reuses, and no delete path here prunes the ledger, so a stale key
    can name a live object; scoped to this label that object would be one of this user's OTHER rows.
    Restricting the key to the case that has no other handle bounds that to rows whose title genuinely
    cannot be computed, where doing nothing is the only alternative. `context_builder.delivered_keys`
    additionally drops any ratingKey two rows both claim, so an ambiguous key selects nothing at all.

    ``other_rows`` is every per-person row the run knows (this one may be among them). A title another
    of them builds under in a library is that row's collection, never this one's, so it is matched only
    when the ledger names it as this row's too (issue #121) — see `titles_other_rows_build`.

    ``other_rows_keys`` ({section key -> ratingKeys} the ledger gives this person's OTHER rows) are never
    matched by title: a row whose rename failed on Plex still wears a name the ledger, not config, ties to it.

    Returns the section keys a collection was actually deleted in, so the caller can have those ledger
    entries forgotten — a key whose collection is gone must not be re-presented on the next run.
    Empty in a dry run: nothing was deleted, so nothing may be forgotten. ``removed_in`` is the
    caller's own list for them, filled as each delete returns, so it survives a later library failing.
    """
    removed_in = [] if removed_in is None else removed_in
    wanted_label = spec.label or f"{LABEL_PREFIX}_{profile.slug}"
    marker = row_marker(0) if spec.shared else row_marker(profile.plex_account_id)
    template = resolve_row_template(spec, profile, config)
    raw_template = raw_row_template(spec, profile, config)

    # Look in every library, not just the row's current targets: if its library_keys changed, an
    # earlier copy may linger in a library it no longer targets, and a muted row must leave them all.
    claimed = titles_other_rows_build(sections, profile, config, other_rows or [], spec.slug)
    only_others = titles_only_others_build(sections, profile, config, other_rows or [], spec)
    for section in sections:
        # Render the title with THIS library's name so a {library_name} row matches its own per-library
        # collection (delivery wrote "✨ Movies Picked for You" in Movies, "✨ TV Shows …" in TV).
        display = render_row_name(
            template, profile, [], library_name=getattr(section, "title", "") or "", fallback_name=spec.fallback_name
        )
        # `or None`: a ledger key of 0 means "the PMS never gave us one" (a dry run records 0), and
        # `_rating_key` also returns 0 for a collection carrying no key — so a 0 would match every
        # keyless collection under this label. Only a real key may ever select an object for deletion.
        ledger_key = (delivered_keys or {}).get(str(section.key)) or None
        # "" IS the unrenderable signal: `render_row_name` answers with no substitute name, so
        # "unnameable" is never inferred from a title that merely LOOKS like the default (a row
        # deliberately titled exactly "✨ Picked for You" is a real name, not one to leave for a sweep).
        # A `{top_seed}` template is unrenderable HERE whatever its fallback says. This function
        # renders with no picks, so a row with a fallback renders the FALLBACK title — but a seeded
        # user's collection wears "Because you watched X", so matching on it finds nothing (a muted
        # or cold-skipped row silently stops being removed) or finds a SIBLING row that happens to
        # be titled the fallback and deletes that instead. The ledger key is the only handle that
        # survives a title which differs per person, which is exactly what a fallback creates.
        # A seasonal name is the same case from the other side: it renders tonight's season, and the
        # collection may still wear the last one it was built for.
        unrenderable = not display or names_a_seed(template) or uses_season(raw_template) or uses_theme(raw_template)
        if unrenderable and ledger_key is None:
            # This row has no title to match on — a `{top_seed}` template (which renders per person,
            # so no title computed here is anyone's) or one that renders blank. Per-person rows share
            # one label and are told apart by title ONLY, so matching on a title we invented would
            # find and DELETE whatever else wears it, in this library, every run.
            #
            # Tested per LIBRARY, not once up front: a `{library_name}` template renders to the bare
            # default only when there is no library name, and here there always is — so a legitimate
            # "✨ Movies Picked for You" removal still happens.
            logger.debug(
                "{}: row '{}' has no renderable title in '{}' and no ledger key — left for a sweep "
                "rather than matched, which would delete a different row",
                profile.username,
                spec.slug,
                section.title,
            )
            continue
        title = display + marker
        for collection in plex.find_owned_collections(section, wanted_label):
            # EITHER/OR, never both. The ledger is the fallback for a title that cannot be computed —
            # it is not a second chance at a row whose title renders fine. Letting a key match those
            # too would mean a STALE key (ratingKeys are rowids and Plex reuses them) could select a
            # sibling collection under this same label — the user's live default row — and delete it,
            # logged as an ordinary removal. `removed_in` below is what keeps a key from GOING stale.
            # The claimed-title branch is the one place a titled row consults the key, and only as a
            # second condition on top of the title — safe because `delivered_keys` has already dropped
            # any key two rows hold, which is exactly the key a same-titled sibling would share.
            if unrenderable:
                if _rating_key(collection) != ledger_key:
                    continue
                if (str(section.key), strip_marker(collection.title)) in only_others:
                    continue
            elif collection.title != title or _rating_key(collection) in (other_rows_keys or {}).get(
                str(section.key), ()
            ):
                continue
            elif (str(section.key), display) in claimed and (
                ledger_key is None or _rating_key(collection) != ledger_key
            ):
                # Another of this person's rows builds here under this very title (issue #121), so the
                # title alone names THAT row's collection. Only this row's ledger entry can say otherwise.
                continue
            # The collection's OWN title, not the computed one — for a `{top_seed}` row matched by identity
            # the computed name is empty or the fallback, which would misreport what was deleted.
            removed_title = strip_marker(collection.title)
            if dry_run:
                logger.info(
                    "[dry-run] {}: would remove row '{}' in '{}'", profile.username, removed_title, section.title
                )
            else:
                plex.delete_owned_collection(collection)
                logger.info("{}: removed row '{}' in '{}'", profile.username, removed_title, section.title)
                # Only on a REAL delete: a dry run leaves the collection there, so its ledger entry
                # is still the truth and forgetting it would blind the next real reconcile.
                removed_in.append(str(section.key))
            diff.deleted.append(removed_title)
    return removed_in


def remove_row_collections(
    plex: PlexClient,
    *,
    label: str,
    displays: set[str] | None,
    dry_run: bool,
    in_sections: set[str] | None = None,
    rating_keys: set[int] | None = None,
    claimed_titles: set[tuple[str, str]] | None = None,
    other_rows_keys: dict[str, frozenset[int]] | None = None,
    gone: list[tuple[str, str]] | None = None,
) -> list[str]:
    """Delete Shortlist collections carrying ``label`` — an on-demand reconcile OUTSIDE a run (a
    config change, or a manual "remove from Plex").

    ``displays`` pins WHICH collections go: with a set, only those whose human title (marker stripped)
    is in it — a specific per-person row, since all of a user's rows share their label and differ only
    by title. With ``None``, every collection under the label — a shared row's own label, or a user's
    whole label when the user is removed.

    ``rating_keys`` matches by Plex IDENTITY instead, from the delivery ledger, and is unioned with
    ``displays`` rather than replacing it. It is the only thing that can find a ``{top_seed}`` row,
    whose title is different every run and so matches no computed ``displays`` entry. Both are still
    scoped to ``label``, so neither can reach another user's row or a foreign (Kometa) collection —
    identity narrows the search, it never widens ownership.

    ``claimed_titles`` (``{(section key, display)}``, from `titles_other_rows_build`) are titles another
    of this person's rows builds under in that library, so ``displays`` never matches them there (issue
    #121): all of a person's rows share this label, and there the title is that other row's. It limits
    the title match only — ``rating_keys`` is identity, not a title. ``other_rows_keys`` limits it the same
    way, by identity: see `remove_row`.

    ``in_sections`` (section keys) limits WHERE: used when a row is narrowed rather than removed —
    its ``media`` changed from both to movie, or a library was dropped from ``library_keys`` — so only
    the collections in libraries it no longer targets go, and the ones it still uses stay. ``None``
    means every library, which is right for a removal.

    Removal only — it never creates or promotes, so it can never leak: deleting a row can only make
    the server more private. Scans EVERY library by default,
    so a copy left in a library the row no longer targets is still removed. ``delete_owned_collection``
    refuses anything without a ``shortlist_`` label, so a foreign (Kometa) collection is never touched.
    Returns the display titles removed (or, in a dry run, that would be). ``gone`` is the caller's own
    list of ``(section key, display title)``, appended as each real delete returns: it survives an
    exception part-way through, so the caller can still audit and forget exactly what went (rule 10). A
    dry run adds nothing to it.
    """
    if not owner_labels([label]):
        # Lowercased because `find_owned_collections` matches case-insensitively and `User.label`
        # stores the Plex TITLE-CASED form ("Shortlist_sarah") — a caller passing that would
        # otherwise get a silent empty list back and leave the collections on Plex for ever.
        # This function DELETES, and `find_owned_collections` matches a tag exactly — so the bare
        # `shortlist` label every row now carries would select every Shortlist collection on the
        # server and remove the lot. No caller builds that label today; this is the guard that keeps
        # it that way, and it is the one place where getting it wrong is unrecoverable.
        logger.warning("refusing to remove collections under a non-row label {!r}", label)
        return []
    removed: list[str] = []
    for section, collection, display in _row_collections(
        plex,
        label=label,
        displays=displays,
        claimed_titles=claimed_titles,
        other_rows_keys=other_rows_keys,
        rating_keys=rating_keys,
        in_sections=in_sections,
    ):
        removed.append(display)
        if dry_run:
            logger.info("[dry-run] would remove '{}' in '{}' (label {})", display, section.title, label)
        else:
            plex.delete_owned_collection(collection)
            logger.info("removed '{}' in '{}' (label {})", display, section.title, label)
            if gone is not None:
                gone.append((str(section.key), display))
    return removed


def _row_collections(
    plex: PlexClient,
    *,
    label: str,
    displays: set[str] | None,
    claimed_titles: set[tuple[str, str]] | None,
    other_rows_keys: dict[str, frozenset[int]] | None,
    rating_keys: set[int] | None,
    in_sections: set[str] | None = None,
) -> Iterator[tuple[LibrarySection, Collection, str]]:
    """Each ``(section, collection, display title)`` under ``label`` that one row's on-demand reconcile
    covers, matched as `remove_row_collections` describes. The one matcher for removal and poster reset."""
    for section in plex.sections():
        if in_sections is not None and str(section.key) not in in_sections:
            continue
        for collection in plex.find_owned_collections(section, label):
            display = strip_marker(collection.title)
            claimed = (str(section.key), display) in (claimed_titles or set())
            theirs = _rating_key(collection) in (other_rows_keys or {}).get(str(section.key), ())
            by_title = displays is None or (display in displays and not claimed and not theirs)
            # A key pointing at a name that is another row's and not this one's is a reused ratingKey.
            by_key = (
                bool(rating_keys)
                and _rating_key(collection) in (rating_keys or set())
                and not (claimed and display not in (displays or set()))
            )
            if by_title or by_key:
                yield section, collection, display


def reset_row_posters(
    plex: PlexClient,
    *,
    label: str,
    displays: set[str] | None,
    dry_run: bool,
    failed: list[str],
    claimed_titles: set[tuple[str, str]] | None = None,
    other_rows_keys: dict[str, frozenset[int]] | None = None,
    rating_keys: set[int] | None = None,
) -> list[str]:
    """Revert a row's collection(s) to Plex's own artwork — used when a row switches back to 'Plex
    default' after having had a custom poster. Cosmetic and privacy-neutral (the hiding label and
    promotion are untouched). Which collections is matched exactly as `remove_row_collections` matches
    them: ``displays`` (None = every collection under ``label``, a shared row's single membership), less
    ``claimed_titles`` and ``other_rows_keys``, plus ``rating_keys``.

    One collection Plex will not reset does not stop the rest: it is logged and appended to the caller's
    ``failed`` as ``"library (error type and status)"``. Returns the library titles reset (or that would be).
    """
    if not owner_labels([label]):
        # Lowercased like the other two guards — Plex stores the label title-cased, and a
        # case-sensitive test would turn a legitimate reset into a silent no-op. Defensive: both
        # callers build the label lowercase today.
        # Underscore-scoped for the same reason as the rename guard: the bare constant label matches
        # every Shortlist collection on the server, not one row's.
        logger.warning("refusing to reset posters under a non-Shortlist row label {!r}", label)
        return []
    reset: list[str] = []
    for section, collection, display in _row_collections(
        plex,
        label=label,
        displays=displays,
        claimed_titles=claimed_titles,
        other_rows_keys=other_rows_keys,
        rating_keys=rating_keys,
    ):
        if dry_run:
            logger.info("[dry-run] would reset poster on '{}' in '{}'", display, section.title)
        else:
            try:
                plex.reset_poster(collection)
            except Exception as exc:
                reason = failure_summary(exc)  # never the message: it can carry a tokened URL (rule 9)
                logger.warning("could not reset the poster on '{}' in '{}' ({})", display, section.title, reason)
                failed.append(f"{section.title} ({reason})")
                continue
            logger.info("reset poster on '{}' in '{}'", display, section.title)
        reset.append(section.title)
    return reset


def _rating_key(collection) -> int:
    """A collection's Plex ratingKey as an int, or 0 when the PMS didn't give one.

    Never raises: the ledger is a convenience for later reconciles, and failing a delivery over a
    missing key would trade a real row for a bookkeeping detail.
    """
    try:
        return int(getattr(collection, "ratingKey", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _apply_shortlist_label(plex: PlexClient, collection, username: str, *, group_code: int | None = None) -> None:
    """Add the constant ``shortlist`` label, alongside the row's own ``shortlist_<user>`` one.

    One label a co-managing tool can be pointed at. Agregarr and Kometa both take a list of labels to
    leave alone, and ours are per PERSON — a 46-account server has 46 of them, plus one per shared
    row, and the list goes stale the moment somebody joins or leaves. This one never changes.

    **`addLabel` is not additive on the wire.** plexapi builds the new tag list as
    ``getattr(self, "labels", []) + items`` (``mixins/edit.py:294``) and PUTs it as an ABSOLUTE set.
    The owner label therefore survives only because it is re-sent from the client's in-memory
    ``collection.labels``. If that list were empty — rule 4's read that succeeds carrying no
    ``<Label>`` — this call would PUT exactly ``shortlist`` and DELETE ``shortlist_<user>``. No
    ``label!=shortlist_<user>`` exclude would match the row any more, so it would be visible to every
    shared account until the next run's sweep removed it, and nothing verifies hiding after the fact.

    Hence the guard: the collection must already show its owner label in memory, and every group label of
    `group_code` when the owner has one (the group labels are what hides the row from trimmed accounts). That is a free
    check — the caller has just run `stored_label` on the same object, which guarantees it — and it
    turns a silent leak into a skipped cosmetic label if that ever stops being true.

    Never fatal. A row is found, hidden and managed entirely through ``shortlist_<user>``; without
    THIS one all that happens is a co-managing tool keeps reordering this one row. Swallowing is not
    about the create path's delete-on-failure (this runs outside that ``try``) — it is that a label
    which only affects shelf tidiness must never fail a delivery that already reached Plex.
    """
    known = [t.tag for t in getattr(collection, "labels", []) or []]
    if not owner_labels(known):
        # Either a genuinely unlabelled collection (which we never create) or an empty label read.
        # Both mean the PUT below would drop whatever is really on the row.
        logger.warning(
            "{}: not adding the '{}' label to '{}' — its owner label is not in the labels Plex "
            "returned, and the write would replace the label set rather than add to it",
            username,
            LABEL_PREFIX,
            getattr(collection, "title", "?"),
        )
        return
    shown = {t.lower() for t in known}
    if group_code is not None and not set(row_group_labels(group_code)) <= shown:
        logger.warning(
            "{}: not adding the '{}' label to '{}' — its group labels are not in the labels Plex returned, "
            "and the write would replace the label set rather than add to it",
            username,
            LABEL_PREFIX,
            getattr(collection, "title", "?"),
        )
        return
    if any(t.lower() == LABEL_PREFIX.lower() for t in known):
        return  # already there — no write, and no log line every run for every row
    try:
        plex.stored_label(collection, LABEL_PREFIX)
        # Said out loud because the FIRST run after upgrading applies this to every existing
        # collection, one write each — and an unexplained slow run is its own bug report. How much
        # slower is NOT measured: the ~17s figure this codebase quotes elsewhere is a MEMBERSHIP
        # write on a large TV library, and a label is a metadata PUT, which may be far cheaper. The
        # log line is what turns "the first night was long" into an answerable question.
        logger.info("{}: added the '{}' label to '{}'", username, LABEL_PREFIX, getattr(collection, "title", "?"))
    except Exception as e:
        logger.warning(
            "{}: could not add the '{}' label to '{}' ({}) — the row is fine, but a co-managing "
            "tool may keep reordering it",
            username,
            LABEL_PREFIX,
            getattr(collection, "title", "?"),
            type(e).__name__,
        )


def _create_labelled_collection(row: _RowWrite) -> tuple[str, object, list[int]]:
    """Create the collection, apply its label, and delete it if the label doesn't stick.

    With `row.plex_sort` the collection is a smart row over the ids of the picks Plex still holds, sorted by
    Plex, so it is never queued for the ordering pass.

    A collection with no shortlist_* label is invisible to every label lookup, so no share filter can
    hide it and only the sweep can find it, by its title marker. Create and label therefore succeed
    together, or the row is deleted here.
    Returns the stored (Plex title-cased) label, the new collection — whose ratingKey is the ledger's
    handle on it, and the only one that survives a title the next run renders differently — and the
    ratingKeys of picks that had vanished from Plex, which the new collection does not hold.
    """
    plex, section, profile, picks = row.plex, row.section, row.profile, row.picks
    title, label, display, plex_sort = row.title, row.label, row.display, row.plex_sort
    items, vanished = plex.fetch_items([p.rating_key for p in picks])
    if vanished:
        # Deleted from the library since the picks were made. The row is created from the survivors;
        # naming them keeps the audit trail honest about what it actually contains (rule 10).
        gone = {p.title for p in picks if p.rating_key in set(vanished)}
        logger.warning(
            "{}: {} pick(s) vanished from Plex before '{}' was created: {}",
            profile.username,
            len(vanished),
            display,
            ", ".join(sorted(gone)),
        )
    if picks and not items and vanished:
        # Every pick for this library was deleted from Plex between curation and the read above.
        # `create_collection(section, title, [])` reaches plexapi's `Collection._create`, which raises
        # `BadRequest('Must include items to add when creating new collection')` before issuing any
        # request — naming neither the person, the row nor the library, so placing it cost a full
        # investigation once already.
        #
        # This raises in the same place for the same reason, so behaviour is unchanged: their row is not
        # built tonight and the next run rebuilds it. Deliberately NOT "return nothing created" — that
        # was tried and reverted, because on the repair path it let an already-deleted row be reported
        # as a success with a ledger entry still naming the deleted ratingKey.
        #
        # Gated on `vanished` as well as the empty `items`: "no items and nothing vanished" is a
        # different situation that must keep whatever behaviour it had.
        raise RuntimeError(
            f"{profile.username}: all {len(picks)} pick(s) for '{display}' in "
            f"'{getattr(section, 'title', '?')}' vanished from Plex before the row could be created. "
            "It is not built tonight and the next run rebuilds it"
        )
    if row.on_write is not None:
        row.on_write({"row": display, "library": section.title, "creating": len(items)})
    collection = create_or_remove_stray(
        plex,
        section,
        title,
        create=lambda: (
            plex.create_smart_collection(section, title, [item.ratingKey for item in items], plex_sort)
            if plex_sort is not None
            else plex.create_collection(section, title, items)
        ),
        delete=lambda stray: plex.delete_owned_collection(stray),
    )
    try:
        # BOTH labels in one PUT. A label write costs ~9.3s on a big library whatever it carries,
        # and this row is brand new — it has no labels, so the replace-semantics hazard that
        # `_apply_shortlist_label` guards against cannot apply here (nothing to drop). That guard
        # still stands for EXISTING rows, which is where the hazard lives.
        stored = plex.stored_label(collection, label, extra=LABEL_PREFIX, required=_required_group_labels(profile))
    except Exception as error:
        # An unlabelled row must not be allowed to outlive this call.
        logger.error(
            "{}: could not label the new row in '{}' ({}) — removing it",
            profile.username,
            section.title,
            failure_summary(error),
        )
        try:
            collection.delete()
        except Exception as exc:
            # Two PMS failures back to back. The label may still have landed (`stored_label` can raise after
            # its write), so this does not claim the row has none. The sweep finds it by its title marker.
            logger.error(
                "{}: the new row '{}' (ratingKey {}) in '{}' could not be labelled, and Shortlist could not delete it "
                "({}). If it has no label, other people may see it until the next sweep deletes it.",
                profile.username,
                display,
                getattr(collection, "ratingKey", "?"),
                section.title,
                failure_summary(exc),
            )
        raise
    # Normally a FREE no-op now: the label went on in the create write above, so this sees it in the
    # reloaded label list and returns without touching Plex. Kept rather than deleted because it is
    # the second chance when that write fell back to the critical label alone — and it brings its own
    # guard, so the retry is the safe read-modify-write rather than a bare replace.
    _apply_shortlist_label(plex, collection, profile.username, group_code=profile.group_code)
    # A person's FIRST row has no `label!=` exclude in anyone's share filter until
    # `pipeline._exclude_first_rows` merges one, as soon as this library's write returns. Set the
    # browse-hiding mode promote() sets now rather than then. It does not cover the Collections tab — only
    # the exclude does (tests/fixtures/pms_collections_tab_filter_visibility.json). Best-effort: promote()
    # hides it again.
    try:
        plex.hide_from_browse(collection)
    except Exception as e:
        logger.warning(
            "{}: could not hide the new row in '{}' from library browse ({}) — it is hidden when promoted",
            profile.username,
            section.title,
            type(e).__name__,
        )
    if row.order_work is not None and plex_sort is None:
        row.order_work.append((collection, [p.rating_key for p in picks]))
    apply_poster(
        plex, collection, row.poster, profile, picks, library_name=section.title, artist=row.artist, dry_run=False
    )
    logger.info(
        "{}: delivered '{}' to '{}' ({} items, label {})",
        profile.username,
        display,
        section.title,
        len(items),
        stored,
    )
    return stored, collection, vanished


def _remove_row_duplicates(
    plex: PlexClient,
    section,
    owned: list,
    keep,
    *,
    title: str,
    marker: str,
    shared: bool,
    wants_smart: bool,
    dry_run: bool,
    who: str,
    audit: list[str],
) -> None:
    """Delete the other copies of a row, keeping the collection already resolved as the row.

    Two shapes leave a second copy of one row in a library, and this one function settles both:

    - **Both kinds under one title.** A switch between hand-picked and Plex-sorted creates the new row before it
      deletes the old one, so a failed delete leaves both. When `keep` is of the kind the row wants, the other
      kind's copies of `title` are the strays. When it is not, nothing is deleted here: the caller rebuilds the
      row and the rebuild deletes the old copy.
    - **A shared row's unmarked leftovers.** A rename from the rename screen before 2026-09-15 took a shared
      row's ``row_marker(0)`` off its title, so the next run could not find that collection and built a second,
      marked one beside it. Both carry the shared label, so ``promote_shared_row`` keeps both on shared Home and
      the audience sees the row twice (#124 review).

    **Why here and not in ``sweep_broken_rows``.** An Architecture Review blocked the sweep version on
    2026-09-18: there the only evidence available is a title suffix, and a leftover name-freeing helper
    carries the shared label AND ``row_marker(0)``, so it counted as the sibling that authorised the
    delete — and the live row was destroyed with it, twice, in a reproduction against the real sweep. By
    this point ``_find_this_rows_collection`` has already resolved which collection IS the row, so everything
    else under the same label in the same library is the leftover, and the two cases the sweep owns are handed
    back to it rather than judged twice.

    **Never another row's collection.** ``owned`` holds none the delivery ledger gives this person's OTHER rows
    (`_deliver_one`). Two of their rows can render one title in a library (`row_pools` warns about it), and the other
    row's collection looks exactly like a stray of this one. Deleting it would make the two rows rebuild each
    other every night.

    **Opportunistic, and only as far as the row is resolved.** It runs only on a run that actually
    delivers this row to THIS library, so a duplicate survives a run where the row got no picks for the
    library, was scoped out, was dormant or out of season, or had no audience. It is also skipped when the
    row cannot be resolved at all.

    Never raises: this is cosmetic housekeeping, and a failed delete of a duplicate must not cost the
    row. The sweep's placement made the opposite true — an unmarked target makes
    ``delete_owned_collection`` fall back to a label re-read, an empty answer raises, and
    ``_sweep_phase`` turns any raise into a whole-run abort.

    Args:
        plex: The Plex client.
        section: The library the row was delivered to.
        owned: The collections carrying this row's label in ``section``, other rows' left out.
        keep: The collection resolved as this row — never deleted.
        title: This row's full title, marker included.
        marker: This row's invisible marker (``row_marker(0)`` for a shared row). Passed rather than
            re-derived so that a caller which ever reached here for a per-person row would delete
            NOTHING, instead of every other row of that person in this library.
        shared: Whether this is a shared row, which also clears its unmarked leftovers.
        wants_smart: Whether the row is meant to be a smart row Plex sorts.
        dry_run: Log the would-be delete and change nothing.
        who: For the log line only.
        audit: The caller's run-wide accumulator (``CollectionDiff.duplicates_removed``). Each title is
            appended the moment its delete returns, because the row's own write comes next and may raise,
            and a delete that happened must still reach the audit trail (rule 10). A dry run appends what it
            would delete. A failed delete is not appended: the duplicate is still on Plex, and the WARNING
            says why.
    """
    keep_key = _rating_key(keep)

    def is_another_row_or_keep(other) -> bool:
        # The MARKER check in `_shared_row_leftovers` is the load-bearing one for a shared row: every path in
        # `_find_this_rows_collection` requires `endswith(marker)`, so a resolved row is always marked and can
        # never be selected as an unmarked leftover. The ratingKey check is redundancy in case that ever
        # changes; do not drop the marker check because this one looks sufficient.
        return other is keep or _rating_key(other) == keep_key

    candidates = [c for c in owned if not is_another_row_or_keep(c) and plex.matches_section(c, section)]
    # `matches_section` false: wrong type for this library, which the sweep deletes as a leak (unhidable).
    strays = _other_kind_twins(candidates, keep, title, wants_smart) + (
        _shared_row_leftovers(candidates, marker) if shared else []
    )
    _delete_strays(plex, section, strays, title=title, dry_run=dry_run, who=who, audit=audit)


def _other_kind_twins(candidates: list, keep, title: str, wants_smart: bool) -> list:
    """Copies of `title` of the kind the row does NOT want, when `keep` is of the kind it wants."""
    if is_smart(keep) != wants_smart:
        return []  # the caller rebuilds the row and the rebuild deletes the old copy
    return [c for c in candidates if c.title == title and is_smart(c) != is_smart(keep)]


def _shared_row_leftovers(candidates: list, marker: str) -> list:
    """A shared row's unmarked copies. Name-freeing helpers are `sweep_broken_rows`'s."""
    return [c for c in candidates if not c.title.endswith(marker) and not is_name_freeing_helper(c.title)]


def _delete_strays(
    plex: PlexClient,
    section,
    strays: list,
    *,
    title: str,
    dry_run: bool,
    who: str,
    audit: list[str],
) -> None:
    """Delete each stray (or log that it would be) and record its title in `audit` as soon as it is gone."""
    for other in strays:
        if dry_run:
            logger.info(
                "[dry-run] {}: would delete a duplicate of '{}' in '{}' (ratingKey {})",
                who,
                log_title(strip_marker(title)),
                getattr(section, "title", "?"),
                _rating_key(other),
            )
        else:
            try:
                plex.delete_owned_collection(other)
            except Exception as exc:
                # Rule 9: `failure_summary` keeps the message, which can carry a tokened URL, out of the log.
                logger.warning(
                    "{}: could not delete a duplicate of '{}' in '{}' (ratingKey {}, {}). The row is still "
                    "labelled, so it stays hidden from everyone else; the next run tries again.",
                    who,
                    log_title(strip_marker(title)),
                    getattr(section, "title", "?"),
                    _rating_key(other),
                    failure_summary(exc),
                )
                continue
        audit.append(strip_marker(other.title))


def _find_this_rows_collection(
    plex: PlexClient,
    section,
    owned: list,
    title: str,
    marker: str,
    delivered_key: int | None,
    sole_row: bool,
    who: str,
) -> Collection | None:
    """Which (if any) of this user's OWNED collections in `section` is this row.

    A user can have several rows, all carrying their label and told apart by title, so the right one is
    the labelled collection whose title matches. When it does NOT match — a changed name template, a
    renamed library, a nickname edit — the row has to be recognised some other way or it is orphaned
    and rebuilt, leaving a stale duplicate nothing sweeps.

    Two answers, in order, once the title match fails:

    1. ``delivered_key`` — the ratingKey the LEDGER says this row put in this library. An identity, so
       it is right for a multi-row user and cannot be confused by a title that no longer renders.
    2. ``sole_row`` and exactly one labelled collection — the legacy fallback, for rows delivered
       before the ledger existed (nothing backfills it; there is no source to backfill from), for
       direct engine/CLI runs, and whenever a ledger entry was dropped as ambiguous. Safe only because
       `sole_row` now counts every row that could HAVE a collection here. Counting was the sole answer
       once, and it was wrong three ways: it read the run's SCOPE rather than the user's rows, it
       ignored muted rows whose unrenderable collections cannot be removed, and it could not help a
       multi-row user at all. See jobs-and-runs-design.md, "Row identity".

    The key is exactly as right as the ledger is — it is not magic. Both fallbacks bound the damage to
    ANOTHER ROW OF THE SAME PERSON (every candidate comes from `owned`, this user's own label), never
    another user's row and never a foreign collection.

    Finally, a match of the wrong Plex type (the sweep already caught it, or will) is treated as no
    match at all: the caller must rebuild, since Plex won't re-type a collection in place.

    Args:
        plex: The Plex client, used only for `matches_section`.
        section: The library section this row is being delivered to.
        owned: This user's currently OWNED (our-label) collections in `section`, less the ones the ledger
            gives their other rows.
        title: The exact marked title this row would be given (display name + invisible marker).
        marker: This user's invisible per-account marker — bounds the ledger/sole-row fallbacks to
            collections already exclusively theirs.
        delivered_key: The ratingKey the ledger recorded for this row in this library, or None.
        sole_row: Whether this is the only row this user could have in this library.
        who: The username, for the log lines only. A run narrates 45 people through this function and
            every one of them can render the same row title, so the log is unreadable without it.

    Returns:
        The matching Collection, or None when this row has no existing collection here (the caller
        must create one).
    """
    # Several can carry the title (a switch whose old-row delete failed leaves one of each kind): the ledger's
    # own is the row.
    titled = [c for c in owned if c.title == title]
    # The ledger names the exact object this row built here. If it is still under our label, it IS this
    # row — whatever it is currently called, and however many rows the user has.
    #
    # `endswith(marker)` is the same clause the sole_row branch below insists on, and for the same
    # reason: a pre-marker collection shares its tag with other users, so retitling one would hand this
    # person exclusive ownership of an object holding several people's picks. The sweep removes those
    # before delivery, but that guarantee lives in another module — restate it here.
    ledgers = None
    if delivered_key:
        ledgers = next((c for c in owned if _rating_key(c) == delivered_key and c.title.endswith(marker)), None)
    collection = ledgers if ledgers in titled else next(iter(titled), ledgers)
    if collection is not None and collection is ledgers and ledgers not in titled:
        logger.debug(
            "{}: matched '{}' in '{}' by ledger ratingKey {} — retitling in place",
            who,
            log_title(title),
            section.title,
            delivered_key,
        )
    if collection is None and sole_row and len(owned) == 1 and owned[0].title.endswith(marker):
        # The sole row was renamed by a template change but still carries this account's marker, so
        # its membership is its own: update it in place rather than leave a stale duplicate. Only
        # when there's exactly one (otherwise we can't tell which row moved) and only a MARKED row —
        # a pre-marker row shares its tag with others and must be rebuilt, never renamed.
        collection = owned[0]

    if collection is not None and not plex.matches_section(collection, section):
        # The sweep already deleted this one (or, in a dry run, already reported that it would),
        # so treat it as gone — the caller builds a fresh, correctly-typed row in its place. Plex will
        # not re-type a collection: swapping its contents leaves the old subtype, and the row goes on
        # being visible to everyone. It must be rebuilt, never edited.
        logger.info("{}: rebuilding a row in '{}' — the old one was the wrong type", who, section.title)
        return None

    return collection


def _kept_row_diff(
    plex: PlexClient, old, label: str, profile: UserProfile, items: list
) -> tuple[CollectionDiff, str, object]:
    """The result for a row left exactly as it is tonight: no membership write, its label confirmed.

    Recorded under the title Plex holds, not tonight's rendering: the reconcile finds a `{top_seed}` row by its
    recorded title, and the sort title is built from it.
    """
    diff = CollectionDiff(
        kept=[i.title for i in items],
        collection_title=strip_marker(old.title),
        rating_key=_rating_key(old),
        membership_unchanged=True,
    )
    diff.delivered_keys = [i.ratingKey for i in items]
    return diff, plex.stored_label(old, label, required=_required_group_labels(profile)), old


def _prefer_wanted_kind(
    plex: PlexClient,
    section,
    owned: list,
    collection: Collection | None,
    title: str,
    *,
    wants_smart: bool,
) -> Collection | None:
    """The row's collection, preferring the copy of the kind the row wants when a library holds both kinds.

    `_find_this_rows_collection` makes the ledger's pick; this swaps it for a same-title twin of the wanted kind.
    The deleting is `_remove_row_duplicates`'s.
    """
    if collection is None or is_smart(collection) == wants_smart:
        return collection
    twin = next(
        (
            c
            for c in owned
            if c.title == title
            and c is not collection
            and is_smart(c) == wants_smart
            and plex.matches_section(c, section)
        ),
        None,
    )
    return twin or collection


def _switch_who_sorts(row: _RowWrite, old) -> tuple[CollectionDiff, str, object | None]:
    """A row that is hand-picked while Plex should sort it, or smart while Shortlist should: rebuild it.

    A dry run says so and writes nothing. A real run creates and labels the new row first and deletes the old
    one after, so a failed create keeps the old row exactly as it was (it holds tonight's membership no longer,
    and heals on the next run).

    The old row's titles are read for the audit. A timeout or 5xx on that read goes to the delivery retry. Any
    other failure still allows the rebuild, but if the rebuild fails too this raises: a kept row whose titles
    are unknown would be recorded as holding none. The old collection and its label are untouched either way.

    The new row exists unlabelled for the length of the create-then-label gap. That is the same window a
    person's first row has and the one the accepted rename rebuild has, and it cannot be closed here: a smart
    row cannot be created empty, labelled and then filled. A smart row created with a blank or non-matching id
    list holds no titles, and a later PUT of real ids to it is refused with HTTP 400 (measured 2026-12-13).
    """
    plex, section, profile, picks, display = row.plex, row.section, row.profile, row.picks, row.display
    sorter = "Plex" if row.plex_sort is not None else "Shortlist"
    diff = CollectionDiff(
        added=[p.title for p in picks],
        added_keys=[p.rating_key for p in picks],
        collection_title=display,
        created=True,
    )
    if row.dry_run:
        logger.info(
            "[dry-run] {}: would rebuild '{}' in '{}' so {} sorts it", profile.username, display, section.title, sorter
        )
        apply_poster(plex, old, row.poster, profile, picks, library_name=section.title, artist=row.artist, dry_run=True)
        return diff, row.label, old
    unread: Exception | None = None
    try:
        old_items = old.items()
    except Exception as exc:  # the audit loses what the old row held; the rebuild itself does not need it
        if is_pms_overload(exc):
            raise
        logger.warning(
            "{}: could not read '{}' before rebuilding it ({})", profile.username, display, failure_summary(exc)
        )
        unread, old_items = exc, []
    wanted = {p.rating_key for p in picks}
    logger.info(
        "{}: rebuilding '{}' in '{}' so {} sorts it (replacing ratingKey {})",
        profile.username,
        display,
        section.title,
        sorter,
        _rating_key(old),
    )
    reasons: list[str] = []
    rebuilt = _rebuild_under_name(
        row, old, removed=[i.title for i in old_items if i.ratingKey not in wanted], on_failure=reasons.append
    )
    if rebuilt is not None:
        return rebuilt
    logger.warning(
        "{}: could not rebuild '{}' in '{}' so {} sorts it ({}). Keeping the old row as it is.",
        profile.username,
        display,
        section.title,
        sorter,
        reasons[0],
    )
    if unread is not None:
        raise unread
    return _kept_row_diff(plex, old, row.label, profile, old_items)


def _create_row(row: _RowWrite) -> tuple[CollectionDiff, str, object | None]:
    """Create this row's collection in a library that has none of its own, labelled and in pick order."""
    plex, section, profile, picks = row.plex, row.section, row.profile, row.picks
    wanted_titles = [p.title for p in picks]
    diff = CollectionDiff(
        added=wanted_titles,
        added_keys=[p.rating_key for p in picks],
        collection_title=row.display,
        created=True,
    )
    if row.dry_run:
        logger.info(
            "[dry-run] {}: would create '{}' in '{}' with {} items",
            profile.username,
            row.display,
            section.title,
            len(picks),
        )
        apply_poster(
            plex, None, row.poster, profile, picks, library_name=section.title, artist=row.artist, dry_run=True
        )
        return diff, row.label, None
    stored, collection, vanished = _create_labelled_collection(row)
    diff.rating_key = _rating_key(collection)
    diff.delivered_keys = [p.rating_key for p in picks if p.rating_key not in set(vanished)]
    if vanished:
        # Deleted from Plex between the picks being made and the row being created. The row holds
        # the survivors, so the diff must name only those — otherwise the run reports having
        # delivered a title the row does not contain (plex-safety rule 10).
        dead = set(vanished)
        diff.added = [p.title for p in picks if p.rating_key not in dead]
        diff.added_keys = [p.rating_key for p in picks if p.rating_key not in dead]
    return diff, stored, collection


def _deliver_one(
    plex: PlexClient,
    section,
    profile: UserProfile,
    picks: list[Pick],
    template: str,
    wanted_label: str,
    marker: str,
    sole_row: bool,
    *,
    title_picks: list[Pick] | None = None,
    fallback_name: str = "",
    delivered_key: int | None = None,
    claimed_keys: frozenset[int] = frozenset(),
    claimed_names: frozenset[str] = frozenset(),
    dry_run: bool,
    duplicates_audit: list[str],
    poster: PosterSpec | None = None,
    artist: PosterArtist | None = None,
    order_work: list[tuple] | None = None,
    on_write: Callable[[dict], None] | None = None,
    plex_sort: str | None = None,
    removals: dict[tuple[int, int], bool] | None = None,
) -> tuple[CollectionDiff, str, object | None] | None:
    """Upsert one library's collection to exactly `picks`, in order. Returns (diff, stored label, collection).

    `plex_sort` set means Plex sorts this row: it is a smart collection over a fixed id list, and an update
    rewrites that list and sort with one PUT instead of adding, removing and moving items. A row of the other
    kind is rebuilt once, new row first (`_rebuild_under_name`). `claimed_keys` are the ratingKeys this person's
    other rows hold in this library: none of those is ever this row's to write, rebuild or delete. When this row
    has no collection of its own and one of them still wears its name, the library is left for a later run and
    this returns None: creating a second would share the other's Plex tag. `claimed_names` are names other rows
    build under here with no key to say which collection is theirs: `delivered_key` never retitles one of those.

    Finds this row's existing collection via `_find_this_rows_collection` (title match, then the
    ledger's ratingKey, then the sole-row fallback — see its docstring for why, in that order), then
    applies whichever of three write strategies fits: create, in-place update, or a no-op when
    membership already matches. `wanted_label` is this user's own label, so every candidate the
    identity match can land on is one of THEIR rows — never another user's row and never a foreign
    (e.g. Kometa) collection, which never carries our label at all.

    An existing row is ALWAYS updated in place, however much of it changes (issue #119). Deleting and
    recreating it is faster on a huge library, but the new collection gets a new ratingKey, and every
    tool that keys on that (agregarr's custom summary and sort title) loses its settings for
    the row. It also leaves the new collection unlabelled — hidden by no share filter — until its label
    write lands. `on_write` is told what is about to change before the membership writes, because an
    in-place update on a big library takes minutes.
    """
    # This library's own name fills {library_name}; every match/promote/retire caller renders with the
    # same section title, so the titles stay in lockstep (a mismatch would leave a row unhidden).
    #
    # This library's OWN picks name the row when they carry a seed — a `{top_seed}` row spanning two
    # libraries follows a different watch in each, and each title says which (pinned by
    # test_pipeline_shelf.py::TestPlacement::test_a_top_seed_row_records_a_placement_title_per_library).
    #
    # `title_picks` — the ROW's whole pick list — is the fallback BEFORE the default title, and that
    # is issue #84. Rendering only from `picks` meant a `movies & shows` row whose seeds were all
    # films got "Car vous avez regardé Conjuring" in Movies and the bare English default in TV, from
    # ONE row: two differently-titled collections for the same person, the second colliding with the
    # title every other seedless row already carries. `{top_seed}` names something the PERSON
    # watched, and what they watched is not confined to the library a pick happens to live in — so
    # borrowing the row's own seed is truer than giving up and calling it "Picked for You".
    seed_picks = seed_source(picks, title_picks if title_picks is not None else picks)
    display = render_row_name(
        template, profile, seed_picks, library_name=getattr(section, "title", "") or "", fallback_name=fallback_name
    )
    if not display:
        # This row has no name for this person and the operator has given none, so it does not get
        # built for them (issue #84). Returning an empty diff rather than raising: their OTHER rows
        # must still be delivered, and a person who cannot be named is a configuration answer, not a
        # failure.
        #
        # A copy an earlier version wrote is LEFT IN PLACE, deliberately. Deleting rows as a
        # side-effect of a naming change is what made the first attempt at this issue unshippable
        # (reverted in 33ba725). It keeps its label, so it stays hidden from everyone else; it simply
        # stops being updated. Muting the row, or setting it to skip a cold start, removes it through
        # the paths that exist for removing things.
        logger.info(
            "{}: row has no name for them in '{}' — not built (its name needs a watch and they have "
            "none; set a fallback name on the row to give them one)",
            profile.username,
            getattr(section, "title", "?"),
        )
        return CollectionDiff(), "", None
    # What Plex is told to call it: the same thing, plus an invisible marker that makes it unique
    # in this library. Without it, every user's row is the same collection tag and holds everyone's
    # picks. Users see `display`; only the PMS ever sees the marker.
    title = display + marker
    label = wanted_label
    labelled = plex.find_owned_collections(section, label)
    owned = [c for c in labelled if _rating_key(c) not in claimed_keys]
    if any(
        _rating_key(c) == delivered_key and c.title != title and strip_marker(c.title) in claimed_names for c in owned
    ):
        logger.warning(
            "{}: the ledger names ratingKey {} in '{}' for this row, but it wears another of their rows' names — "
            "leaving it alone",
            profile.username,
            delivered_key,
            section.title,
        )
        delivered_key = None
    collection = _find_this_rows_collection(
        plex, section, owned, title, marker, delivered_key, sole_row, profile.username
    )
    collection = _prefer_wanted_kind(plex, section, owned, collection, title, wants_smart=plex_sort is not None)
    if collection is not None:
        _remove_row_duplicates(
            plex,
            section,
            owned,
            collection,
            title=title,
            marker=marker,
            shared=is_shared_label(label),
            wants_smart=plex_sort is not None,
            dry_run=dry_run,
            who=profile.username,
            audit=duplicates_audit,
        )
    elif other := next((c for c in labelled if c.title == title and plex.matches_section(c, section)), None):
        logger.warning(
            "{}: not building '{}' in '{}' on this run: another of their rows still has that name (ratingKey {}). "
            "It is built once that row has been renamed, or give one of the two a different name.",
            profile.username,
            display,
            section.title,
            _rating_key(other),
        )
        return None

    row = _RowWrite(
        plex=plex,
        section=section,
        profile=profile,
        picks=picks,
        title=title,
        label=label,
        display=display,
        poster=poster,
        artist=artist,
        order_work=order_work,
        on_write=on_write,
        plex_sort=plex_sort,
        dry_run=dry_run,
    )
    if collection is None:
        return _create_row(row)

    if is_smart(collection) != (plex_sort is not None):
        return _switch_who_sorts(row, collection)

    existing_items = cast(
        "list[Any]", collection.items()
    )  # ONE read of current membership, reused for the diff AND set_items
    wanted_keys = [p.rating_key for p in picks]
    current_keys = {i.ratingKey for i in existing_items}
    wanted_set = set(wanted_keys)
    # Diff by ratingKey — the identity Plex actually writes on — never by title. A show's Plex title can
    # carry a year suffix ("Archer (2009)") the pick's title ("Archer") lacks, so a by-title diff would
    # report the SAME show as removed AND re-added every run even though membership never changed. The
    # write below already diffs by key (so nothing actually churned), but the run stats and per-row diff
    # were showing that phantom turnover. Titles are only for the human-readable report.
    title_by_key = {p.rating_key: p.title for p in picks}
    diff = CollectionDiff(
        added=[title_by_key.get(k, str(k)) for k in wanted_keys if k not in current_keys],
        added_keys=[k for k in wanted_keys if k not in current_keys],
        removed=[i.title for i in existing_items if i.ratingKey not in wanted_set],
        kept=[title_by_key.get(k, str(k)) for k in wanted_keys if k in current_keys],
        collection_title=display,  # the human title: the marker is Plex's business, not the owner's
    )
    # A Plex-sorted row's sort can change with no membership change, which would otherwise leave no trace.
    sort_note = ""
    if plex_sort is not None and (current_sort := smart_row_sort(collection)) != plex_sort:
        diff.sort_change = _sort_change_words(current_sort, plex_sort)
        sort_note = f", sort {diff.sort_change}"
    to_add_keys = [k for k in wanted_keys if k not in current_keys]
    to_remove_count = sum(1 for i in existing_items if i.ratingKey not in wanted_set)

    if dry_run:
        logger.info(
            "[dry-run] {}: would update '{}' in '{}' (+{} -{} ={}{})",
            profile.username,
            display,
            section.title,
            len(diff.added),
            len(diff.removed),
            len(diff.kept),
            sort_note,
        )
        apply_poster(plex, collection, poster, profile, picks, library_name=section.title, artist=artist, dry_run=True)
        return diff, label, collection

    if collection.title != title:
        outcome = rename_or_keep(
            plex,
            collection,
            title,
            profile,
            section,
            label=label,
            marker=marker,
            spare_item=existing_items[0] if existing_items else None,
        )
        if outcome == REBUILD:
            reasons: list[str] = []
            rebuilt = _rebuild_under_name(row, collection, on_failure=reasons.append)
            if rebuilt is not None:
                return rebuilt
            _log_kept(
                profile,
                collection,
                title,
                section,
                f"rebuilding the row under it failed ({reasons[0]})",
            )
            outcome = KEPT
        if outcome in (KEPT, HELD):
            # The run page and the ledger say what Plex holds: the reconcile finds a `{top_seed}` row by
            # its recorded title, and "the run says X" must not be a name the row does not have.
            diff.collection_title = strip_marker(collection.title)

    if not to_add_keys and to_remove_count == 0 and (plex_sort is None or smart_row_sort(collection) == plex_sort):
        # Membership already IS the wanted set — skip the add/remove/sortUpdate writes entirely. An
        # unchanged row would otherwise fire a sortUpdate every run (a real write on a slow library, for
        # nothing). The deferred order pass still runs via order_work, so a refresh-night re-rank is still
        # applied and the collection keeps its custom sort from prior runs.
        # A row Plex sorts is never queued: Plex keeps its order, and the ordering pass skips it.
        if order_work is not None and plex_sort is None:
            order_work.append((collection, wanted_keys))
        apply_poster(plex, collection, poster, profile, picks, library_name=section.title, artist=artist, dry_run=False)
        stored = plex.stored_label(collection, label, required=_required_group_labels(profile))
        _apply_shortlist_label(plex, collection, profile.username, group_code=profile.group_code)
        diff.rating_key = _rating_key(collection)
        diff.delivered_keys = wanted_keys
        diff.membership_unchanged = True
        logger.info(
            "{}: '{}' in '{}' unchanged ({} items) — no membership write",
            profile.username,
            display,
            section.title,
            len(picks),
        )
        return diff, stored, collection

    # Fetch ONLY the items being added (the delta), not all N picks — most are already in the
    # collection on a steady run, so this is a handful of items instead of the whole row. An empty
    # delta short-circuits inside `fetch_items`, which also absorbs the case where every key in the
    # delta has been deleted from the library since the picks were made.
    add_items, vanished = plex.fetch_items(to_add_keys)
    if vanished:
        # A partial miss is silent (a 200 with the dead keys omitted), so without this the run
        # reports having added titles the row does not contain — "25 added" while Plex holds 23 —
        # and `titles_added` in the run stats inherits the same lie (plex-safety rule 10).
        dead = set(vanished)
        gone = {title_by_key.get(k, str(k)) for k in vanished}
        # Rebuilt from KEYS, like every other diff here. Filtering the title list by a set of dead
        # TITLES also drops a live pick that happens to share one — a remake, or a film and its 4K
        # edition under one name — which is the same "the audit disagrees with the row" fault this
        # block exists to prevent, in the other direction (release review 2026-08-18).
        diff.added = [title_by_key.get(k, str(k)) for k in to_add_keys if k not in dead]
        diff.added_keys = [k for k in to_add_keys if k not in dead]
        wanted_keys = [k for k in wanted_keys if k not in dead]
        logger.warning(
            "{}: {} pick(s) vanished from Plex before delivery of '{}': {}",
            profile.username,
            len(vanished),
            display,
            ", ".join(sorted(gone)),
        )
    if plex_sort is not None and not wanted_keys:
        # A Plex row whose rule names no ids holds nothing, and a later PUT of real ids is refused (HTTP 400): never
        # empty one. Only reachable when every pick vanished from Plex since it was made.
        logger.warning(
            "{}: every pick for '{}' in '{}' vanished from Plex, so its rule would be empty. Keeping the row as it is.",
            profile.username,
            display,
            section.title,
        )
        return _kept_row_diff(plex, collection, label, profile, existing_items)
    if on_write is not None and (add_items or to_remove_count):
        on_write({"row": display, "library": section.title, "adding": len(add_items), "removing": to_remove_count})
    try:
        if plex_sort is not None:
            # One PUT swaps the whole rule: no per-item removals, no sortUpdate, no ordering pass.
            plex.set_smart_items(collection, wanted_keys, plex_sort, attempts=_ROW_WRITE_ATTEMPTS)
        else:
            plex.set_items(
                collection, existing_items, add_items, wanted_keys, attempts=_ROW_WRITE_ATTEMPTS, removals=removals
            )
    except CollectionRejectedItems:
        # A Plex collection can end up in a state where it refuses EVERY add. Observed on a real
        # server (one user, a large production server, runs 21 and 22): an empty collection of ours 400'd on a batch of
        # 30 valid shows AND on a single one, while a sibling collection accepted the very same item
        # a second later. Same library, same subtype, same machineIdentifier, every ratingKey
        # resolving — the object itself was broken, and it stayed broken run after run, so that
        # person's row was empty and would never have refilled.
        #
        # `set_items` raises this ONLY for the add, so a 400 from its removeItems or sortUpdate calls
        # cannot land here — those are different endpoints and a rebuild would not fix them.
        #
        # Two guards before deleting anything, because this is a delete path (rule 4). The row must
        # be EMPTY — a populated one has something to lose and a different fault — and Plex must
        # AGREE it is empty. `existing_items` alone is not enough: plexapi returns [] for a 200
        # carrying no children, which is indistinguishable from a failed read, and rule 4 is explicit
        # that an empty read never authorises a delete. `childCount` comes off the listing object
        # already in hand, so this costs no extra call.
        try:
            plex_says = int(getattr(collection, "childCount", 0) or 0)
        except (TypeError, ValueError):
            plex_says = 1  # unreadable count -> assume it has items, so this fails CLOSED
        if existing_items or plex_says:
            raise
        logger.warning(
            "{}: Plex refused every item for '{}' in '{}' and the row is empty — rebuilding it. "
            "A collection can end up in a state that rejects all adds; recreating is the only repair.",
            profile.username,
            display,
            section.title,
        )
        plex.delete_owned_collection(collection)
        stored, collection, vanished = _create_labelled_collection(row)
        diff.rating_key = _rating_key(collection)
        diff.delivered_keys = [p.rating_key for p in picks if p.rating_key not in set(vanished)]
        if vanished:
            dead = set(vanished)
            diff.added = [p.title for p in picks if p.rating_key not in dead]
            diff.added_keys = [p.rating_key for p in picks if p.rating_key not in dead]
        return diff, stored, collection
    if order_work is not None and plex_sort is None:
        order_work.append((collection, wanted_keys))
    apply_poster(plex, collection, poster, profile, picks, library_name=section.title, artist=artist, dry_run=False)

    stored = plex.stored_label(collection, label, required=_required_group_labels(profile))
    _apply_shortlist_label(plex, collection, profile.username, group_code=profile.group_code)
    diff.rating_key = _rating_key(collection)
    diff.delivered_keys = wanted_keys
    # Promotion is deliberately NOT done here: the pipeline promotes only after every user's
    # share filters have been merged, so a new row is never PROMOTED before its exclusions exist
    # (see plex-safety rule 1 on the Collections tab).
    logger.info(
        "{}: delivered '{}' to '{}' ({} items, label {}{})",
        profile.username,
        display,
        section.title,
        len(wanted_keys),
        stored,
        sort_note,
    )
    return diff, stored, collection


def _confirm_orphan_twice(plex: PlexClient, collection, delay_s: float) -> bool:
    """Two independent "still no label" answers, `delay_s` apart, before a row may be deleted.

    A single `confirm_unlabelled` defeats a one-off flaky read but not a hiccup that is still live a
    moment later, and both reads go to the same server through the same client — so back-to-back they
    tend to fail together. Waiting between them is discriminating power a same-instant re-read does
    not have: a PMS mid library-index rebuild recovers within seconds, while a genuine orphan's label
    never appears however long you wait.

    Fails closed and cheaply: if the first read says "labelled", there is no delay and no second
    round-trip, which is the common case on every healthy server.

    This does not make the delete provably safe — a fault lasting longer than the delay still ends in
    a deletion, because the sweep holds no state across nights to compare against. It converts a
    sub-second race into one that has to survive real wall-clock time.
    """
    if not plex.confirm_unlabelled(collection):
        return False
    if delay_s:
        time.sleep(delay_s)
    return plex.confirm_unlabelled(collection)


def sweep_broken_rows(
    plex: PlexClient,
    config: EngineConfig,
    *,
    markers: dict[str, str] | None = None,
    dry_run: bool = False,
    deleted: dict[str, list[str]] | None = None,
    on_delete: Callable[[str, str], None] | None = None,
) -> dict[str, list[str]]:
    """Delete every Shortlist row on the SERVER that is broken beyond repair-in-place.

    Two kinds, and both are only fixable by rebuilding:

    * **Unhidable** — its type doesn't match its library, so neither `filterMovies` nor
      `filterTelevision` can match it and EVERY account can see it.
    * **Shared-tag** — its title lacks its owner's marker, so it shares a collection tag with the
      other rows in that library and holds their picks as well as its owner's. Its owner opens
      "Picked for You" and reads other people's recommendations.

    `markers` maps slug -> the invisible marker that row's title must end with. A slug that isn't
    in it belongs to an account Shortlist can't identify — it could not rebuild that row, so it leaves
    it alone rather than destroy something it cannot replace.

    Returns slug -> titles.

    `deleted` lets the caller own the accumulator, so that what was ALREADY deleted survives an
    exception part-way through the walk. Deleting rows and then losing the record of it because
    the next PMS call timed out would leave "whose row did you delete at 03:31" unanswerable —
    which is the one question the audit trail exists to answer (plex-safety rule 10).
    `on_delete` is told (slug, title) of each as it is recorded, so it survives the process dying too.

    A row whose type doesn't match its library is matched by neither `filterMovies` nor
    `filterTelevision`. Its `label!=` exclude does nothing, so it is visible to EVERY user on the
    server for as long as it exists — that is how the rows an older version stranded in the wrong
    library keep leaking, and removing them is the only reason this deletes anything. A well-typed
    row is never touched: it still carries its label, so the excludes still hide it. It is stale,
    not leaking.

    Two things about the scope, both load-bearing:

    It walks the SERVER, not tonight's user list. Whether a row can be hidden has nothing to do
    with whether its owner is enabled, paused, or included in this run — so a leak belonging to a
    user we are not processing (or a run where `paused_all` means we process nobody) must still be
    cleaned up. Scoping this to `users` would make one click of "pause" turn a leak permanent.

    It runs BEFORE anything that can fail. Recommendations depend on TMDB, plex.tv and the PMS,
    any of which can raise — and a leaking row must not survive the night because a rate limit
    stopped us from computing what to put in the row that replaces it.
    """
    markers = markers or {}
    slug_by_marker = {marker: slug for slug, marker in markers.items()}  # attribute an unlabelled orphan
    deleted = {} if deleted is None else deleted

    def record(slug: str, title: str) -> None:
        deleted.setdefault(slug, []).append(title)
        if on_delete is not None:
            on_delete(slug, title)

    # Whether ANY of our labels came back at all this pass. The per-collection re-read below defeats a
    # transient miss, but not a SYSTEMIC one: a PMS mid library-index rebuild, or a version that stops
    # serving labels, answers both reads the same way, and then every marked row looks like an orphan
    # and this loop deletes the lot. So the aggregate is the second guard, exactly as the privacy sync
    # already reasons ("an EMPTY enumeration is not evidence of absence"): if the server has rows of
    # ours and NONE of them read as labelled, that is a read failure, not a server full of orphans.
    walked: list[tuple] = []
    labelled_seen = 0
    for section in plex.sections():
        for collection in section.collections():
            label = next(iter(owner_labels(t.tag for t in collection.labels)), None)
            labelled_seen += label is not None
            walked.append((section, collection, label))
    orphan_candidates = sum(1 for _s, c, label in walked if label is None and has_marker(c.title))
    # A lone candidate is STILL waved through: `> 1` here is the same `<= 1` clause the old
    # `trust_labels` had, spelled the other way round. What changed is not the population considered
    # but the EVIDENCE required of it.
    #
    # Why that clause was never safe on its own: it can only be satisfied when there is at most ONE
    # Shortlist collection on the entire server, so it fired exactly when there was nothing to
    # corroborate the read against — the case with the LEAST evidence, not the safest. On a
    # single-row deployment (the documented 5 -> 15 -> 40 rollout guarantees one exists for days on
    # every install) one PMS hiccup during the sweep answered both reads "no label", and a genuine,
    # months-old, correctly labelled row was deleted for good while the run reported success.
    #
    # Nothing here can tell that apart from a real fresh orphan on a single read. So nothing here
    # decides on a single read any more — see `_confirm_orphan_twice`, which is what makes this path
    # strictly stronger than before rather than merely differently worded.
    systemic_failure = labelled_seen == 0 and orphan_candidates > 1
    if systemic_failure:
        logger.error(
            "the PMS returned NO labels for any of {} collection(s) that are ours by title — treating "
            "that as a failed read, NOT as {} orphans. Nothing will be deleted this pass.",
            orphan_candidates,
            orphan_candidates,
        )

    for section, collection, label in walked:
        if label is None:
            # No shortlist label. If the title still carries our invisible marker, it's an ORPHAN —
            # a per-user row whose label write never landed (an interrupted run). With no label, NO
            # `label!=` share filter can hide it, so EVERY user sees it: the exact leak that stranded
            # unlabelled "Picked for You" rows on a large production server. The marker proves it's ours, so delete it;
            # the next successful run rebuilds the owner's row, labelled. A collection with no marker
            # is genuinely foreign (Kometa and friends) — leave it alone (rule 4).
            if not has_marker(collection.title) or systemic_failure:
                continue
            # Ask the server again before destroying anything. A real PMS returns no labels in
            # the section listing, so the `collection.labels` above is only populated by a
            # silent plexapi re-read — and a read that SUCCEEDS carrying no <Label> is
            # indistinguishable from a genuinely unlabelled row. `confirm_unlabelled` is an
            # explicit second read whose failure means "leave it".
            if not _confirm_orphan_twice(plex, collection, config.orphan_confirm_delay_s):
                logger.warning(
                    "{}: looked unlabelled in the collection list but the server says it is labelled — NOT deleting it",
                    log_title(collection.title),
                )
                continue
            orphan_slug = (
                slug_by_marker.get(collection.title[-MARKER_LENGTH:]) or f"orphan:{marker_account(collection.title)}"
            )
            if is_name_freeing_helper(collection.title):
                # Stopped between the helper's rename and its label: not a row of this person's either.
                orphan_slug = f"{FREED_NAME_HELPER_KEY}{orphan_slug}"
            # The key, type, size and creation time are what trace a stray to whatever made it: Plex has
            # created one itself mid-run, and the PMS log that could say why rotates within hours.
            logger.warning(
                "{}{}: removing an UNLABELLED orphan row in '{}' — no label, so no share filter can "
                "hide it (visible to everyone) [key {}, subtype {}, {} items, added {}]",
                "[dry-run] " if dry_run else "",
                orphan_slug,
                section.title,
                collection.ratingKey,
                collection.subtype,
                collection.childCount,
                collection.addedAt,
            )
            title = collection.title
            if not dry_run:
                plex.delete_owned_collection(collection)
            record(orphan_slug, title)
            continue
        slug = label[len(LABEL_PREFIX) + 1 :].lower()
        marker = markers.get(slug)
        unhidable = not plex.matches_section(collection, section)
        shares_tag = marker is not None and not collection.title.endswith(marker)
        leftover_helper = is_name_freeing_helper(collection.title)
        if not unhidable and not shares_tag and not leftover_helper:
            continue
        if unhidable:
            reason = "it is the wrong type for that library, so no share filter can hide it and every user can see it"
        elif shares_tag:
            reason = "it shares a collection tag with other users' rows, so it holds their picks too"
        else:
            reason = "it is a helper a stopped run left behind while freeing a row's name"
        logger.warning(
            "{}{}: removing their row in '{}' — {}", "[dry-run] " if dry_run else "", slug, section.title, reason
        )
        # Delete THEN record, so the audit says what actually happened: recording first would
        # report a deletion that a failing PMS call never made. (Read the title first — after
        # the delete the object no longer refers to anything on the server.)
        title = collection.title
        if not dry_run:
            plex.delete_owned_collection(collection)
        record(f"{FREED_NAME_HELPER_KEY}{slug}" if leftover_helper and not (unhidable or shares_tag) else slug, title)
    return deleted
