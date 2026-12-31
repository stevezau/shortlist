"""What a row is called: its title template and the watch a "Because you watched" title names."""

from __future__ import annotations

from shortlist.engine.models import (
    EngineConfig,
    Pick,
    RowSpec,
    UserProfile,
)
from shortlist.engine.rows import placeholders
from shortlist.engine.rows.placeholders import (
    fill_season,
    fill_theme,
    names_a_seed,
    needs_a_run,
    uses_season,
    uses_theme,
)


def named_seed_pick(picks: list[Pick]) -> Pick | None:
    """The pick a `{top_seed}` title names: the best-matching (lowest `rank`) pick that HAS a seed.

    One definition, because two questions must get the same answer: what the title says
    (`top_seed_of`), and whether the watch it names has since moved (`rows.cadence.has_seed_moved`). The move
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
    title Plex is given; `rows.personal.run_user` re-renders it to stamp `placement_titles`, which is how the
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
        .replace(placeholders.USER, profile.row_user_name)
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
