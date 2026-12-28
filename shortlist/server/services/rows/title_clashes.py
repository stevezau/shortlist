"""Whether two rows would want one Plex title, so a name can be refused before anything is renamed or removed."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from shortlist.engine.models import (
    RowSeason,
    UserProfile,
    UserType,
    in_audience,
)
from shortlist.engine.rows.placeholders import (
    fill_season,
    fill_theme,
    season_renderings,
    uses_theme,
)
from shortlist.engine.rows.targets import rows_can_share_a_library
from shortlist.engine.rows.titles import render_row_name
from shortlist.engine.themes.seasons import Catalogue, Season
from shortlist.engine.themes.themes import ThemeSpec
from shortlist.server.db.models import DEFAULT_SLUG, Collection, Theme, ThemeHistory, User
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.services.runs.context_builder import ContextBuilder
from shortlist.server.services.themes.season_catalogue import load_catalogue
from shortlist.server.services.themes.theme_store import spec_from_row
from shortlist.server.settings_store import SettingsStore


def row_template(session, slug: str, secrets=None) -> str:
    """The name template a row's collections are titled from, resolved the way delivery resolves it.

    The DEFAULT row deliberately has no per-collection template — its title IS the global
    ``row.name_template`` setting, because a per-collection one would beat each user's own
    ``row_name_tpl`` override. Every other row uses its own template, falling back to its plain name.
    Empty when the row no longer exists (already deleted): the caller then has only the recorded titles.
    """
    collection = session.query(Collection).filter_by(slug=slug).first()
    if slug == DEFAULT_SLUG:
        return SettingsStore(session, secrets).get("row.name_template") or ""
    return (collection.name_template or collection.name) if collection else ""


#: A library name no real library has, for `title_key`. NOT the empty string: an empty library would key
#: "✨ {library_name} Picked for You" (the DEFAULT row's own template) the same as a row literally named
#: "✨ Picked for You", which it never matches in a real library. `_library_pattern` also needs the marker
#: to build its wildcard.
_PROBE_LIBRARY = "\x00library\x00"


#: Stub whose only job is to let `render_row_name` resolve `{user}`. A non-empty username stops a
#: "{user}" template collapsing to empty — same stub `context_builder._retired_rows` uses.
_PROBE_PROFILE = UserProfile(username="_probe_", plex_account_id=0, user_type=UserType.SHARED)


#: A season no real one is called, for `title_key`, for the same reason as `_PROBE_LIBRARY`: left
#: unfilled, every name using `{season}` renders to "" and every seasonal row would clash with every other.
_PROBE_SEASON = RowSeason(slug="_probe_", name="\x00season\x00", emoji="\x00emoji\x00", anchor=date(2000, 1, 1))


def title_key(template: str) -> str:
    """The identity two rows collide on: what ``template`` RENDERS to, case-folded.

    Rendering rather than comparing the raw template, because `render_row_name` maps several distinct
    templates onto ONE title and each of those pairs is a real collision the raw comparison missed:

    * a ``{top_seed}`` template has no seed here, and a blank or whitespace-only one nothing to say, so
      both render to "" (issue #84 — no name is invented): a title that cannot be rendered, which clashes
      with nothing;
    * whitespace is collapsed for a ``{library_name}`` template, so "{library_name}  Picks" and
      "{library_name} Picks" render identically.

    Both are template-local — no Plex read, no library list. What it still cannot see is two
    templates that differ only OUTSIDE the placeholder and happen to agree in one library
    ("{library_name} Picks" vs "Movies Picks"), which would need the real library names.
    """
    probe = fill_season(template or "", _PROBE_SEASON)
    return render_row_name(probe, _PROBE_PROFILE, [], library_name=_PROBE_LIBRARY).casefold()


def _library_pattern(key: str) -> re.Pattern[str] | None:
    """``key`` with its `{library_name}` standing in for any library name, or None when it has none."""
    if _PROBE_LIBRARY not in key:
        return None
    return re.compile(".+".join(re.escape(part) for part in key.split(_PROBE_LIBRARY)), re.DOTALL)


def clashing_keys(mine: Iterable[str], theirs: Iterable[str]) -> list[str]:
    """The keys in ``mine`` that a key in ``theirs`` collides with: equal, or, when one is a `{library_name}`
    title, equal in SOME library. "✨ {library_name} Picked for You" renders "✨ Movies Picked for You" in the
    Movies library, so a row literally named that shares the default row's collection there (#121). Library
    names are not known here, so any name in the placeholder's place counts: refusing a title too many is
    recoverable, two rows on one collection is not."""
    theirs = list(theirs)
    clashing = []
    for key in sorted(mine):
        own = _library_pattern(key)
        for other in theirs:
            pattern = _library_pattern(other)
            # Two `{library_name}` titles are told apart by the text around it; only a literal is matched
            # against a pattern, or "{library_name} Picks" would swallow "✨ {library_name} Picks".
            if key == other or (own is not None and pattern is None and own.fullmatch(other)):
                clashing.append(key)
                break
            if pattern is not None and own is None and pattern.fullmatch(key):
                clashing.append(key)
                break
    return clashing


def title_keys(template: str, *, catalogue: Catalogue, theme: ThemeSpec | None = None) -> set[str]:
    """Every key ``template`` can collide on: `title_key` itself, plus, for a seasonal name, the title it
    renders to in each season. In December `{season} picks` IS "Christmas picks", so a plain row with that
    name would share its collection. Every catalogue season rather than only the row's own: refusing a
    few names too many is recoverable, one collection for two rows is not.

    An AI row's `{theme}` is filled from ITS theme (#138), not probed: two rows on different themes wear
    different titles, so only a row on the same theme (or a plain row named like it) can clash. A name using
    `{theme}` with no theme to fill it renders no title at all."""
    template = template or ""
    if uses_theme(template):
        if theme is None:
            return set()
        template = fill_theme(template, theme)
    keys = {title_key(template)} | {title_key(rendering) for rendering in season_renderings(template, catalogue)}
    return {key for key in keys if key}


def season_title(template: str, season: Season) -> str:
    """``template`` as a row following ``season`` is titled in it: the one rendering `title_keys` checks per
    season, for a check about one season — a row newly ticking it, or the season being named (#137 I-2)."""
    return season_renderings(template or "", {season.slug: season})[0]


def theme_of(session, collection: Collection) -> ThemeSpec | None:
    """The theme an AI row follows, as the engine reads it, or None."""
    row = session.get(Theme, collection.theme_id) if collection.theme_id is not None else None
    return None if row is None else spec_from_row(row)


def row_title_keys(session, collection: Collection, secrets, *, catalogue: Catalogue) -> set[str]:
    """Every title this row can end up with: from its own template, and from its fallback name.

    Both, because a row now has two ways to be named (issue #84) and either can collide. Empties are
    dropped — a `{top_seed}` row with no fallback renders to nothing for a person with no watch, and
    "no title" cannot clash with "no title": neither row is built for them.
    """
    template = row_template(session, collection.slug, secrets)
    keys = title_keys(template, catalogue=catalogue, theme=theme_of(session, collection)) | {
        title_key(collection.fallback_name or "")
    }
    # An explore row wears each person's OWN theme (#138), so the title a person's collection really has is
    # not the base theme's. Every person's current and queued theme counts, audience aside: refusing a name
    # too many is recoverable, two rows on one collection is not (#121).
    for person_theme in _person_theme_specs(session, collection):
        keys |= title_keys(template, catalogue=catalogue, theme=person_theme)
    return {k for k in keys if k}


class RowTitles:
    """The titles every row can end up with, each row's read once: checking a whole language of season names against
    rows read afresh each time held the database for seconds."""

    def __init__(self, session, secrets=None) -> None:
        self.catalogue = load_catalogue(session)
        self.rows: list[Collection] = session.query(Collection).all()
        self._session = session
        self._secrets = secrets
        self._keys: dict[str, set[str]] = {}

    def keys(self, row: Collection) -> set[str]:
        if row.slug not in self._keys:
            self._keys[row.slug] = row_title_keys(self._session, row, self._secrets, catalogue=self.catalogue)
        return self._keys[row.slug]


def _person_theme_specs(session, collection: Collection) -> list[ThemeSpec]:
    """The themes people hold on an explore row as `current` or `next`; empty for any other row."""
    if not collection.has_person_themes:
        return []
    themes = (
        session.query(Theme)
        .join(ThemeHistory, ThemeHistory.theme_id == Theme.id)
        .filter(ThemeHistory.collection_id == collection.id, ThemeHistory.state.in_(("current", "next")))
        .all()
    )
    return [spec_from_row(theme) for theme in {t.id: t for t in themes}.values()]


@dataclass(frozen=True)
class RowView:
    """What decides a row's title for one person, as the row is now or as an edit would leave it."""

    slug: str
    name: str
    template: str
    fallback_name: str
    media: str
    library_keys: tuple[str, ...]
    #: Plex account ids the row builds for; None is everyone.
    audience: frozenset[int] | None
    base_theme: ThemeSpec | None
    explore: bool
    row_id: int | None

    def is_for(self, plex_account_id: int) -> bool:
        return in_audience(self.audience, plex_account_id)


def row_view(session, collection: Collection, secrets, account_by_user, audience_by_collection) -> RowView:
    return RowView(
        slug=collection.slug,
        name=collection.name,
        template=row_template(session, collection.slug, secrets),
        fallback_name=collection.fallback_name or "",
        media=collection.media or "both",
        library_keys=tuple(str(k) for k in collection.library_keys or []),
        audience=frozenset_or_none(ContextBuilder.subset_audience(collection, account_by_user, audience_by_collection)),
        base_theme=theme_of(session, collection),
        explore=collection.has_person_themes,
        row_id=collection.id,
    )


def frozenset_or_none(accounts) -> frozenset[int] | None:
    return None if accounts is None else frozenset(accounts)


def _held_themes(session) -> dict[tuple[int, int], list[ThemeSpec]]:
    """{(row id, user id) -> the themes that person holds on that row as current or queued next}."""
    held: dict[tuple[int, int], list[ThemeSpec]] = {}
    query = session.query(ThemeHistory, Theme).join(Theme, Theme.id == ThemeHistory.theme_id)
    for entry, theme in query.filter(ThemeHistory.state.in_(("current", "next"))):
        held.setdefault((entry.collection_id, entry.user_id), []).append(spec_from_row(theme))
    return held


def _titles_for(view: RowView, user: User, held, catalogue: Catalogue) -> dict[str, str]:
    """{title key -> the title as shown} the row wears for this person: with each theme they hold on it when it
    explores (none held means the row's own theme), else with the row's theme."""
    themes: list[ThemeSpec | None] = list(held.get((view.row_id, user.id), [])) if view.explore else []
    themes = themes or [view.base_theme]
    titles: dict[str, str] = {}
    for theme in themes:
        shown = fill_theme(view.template, theme) if theme is not None else view.template
        for key in title_keys(view.template, catalogue=catalogue, theme=theme):
            titles.setdefault(key, shown)
    # The name for people with nothing watched yet is a real title too (#84).
    if fallback := title_key(view.fallback_name):
        titles.setdefault(fallback, view.fallback_name)
    return titles


def person_clashes(session, secrets, edited: RowView) -> dict[tuple[str, int], str]:
    """{(other row slug, user id) -> the title} where ``edited`` and that other row would wear one title for
    that person in a library both build in. The edit is judged by comparing this before and after, so only
    a clash the edit ADDS is refused and a row that already clashes stays editable."""
    account_by_user, audience_by_collection = ContextBuilder.audience_maps(session)
    others = [
        row_view(session, c, secrets, account_by_user, audience_by_collection)
        for c in session.query(Collection).filter_by(enabled=True, build="per_person")
        if c.slug != edited.slug
    ]
    others = [o for o in others if rows_can_share_a_library(edited.media, edited.library_keys, o.media, o.library_keys)]
    if not others:
        return {}
    catalogue = load_catalogue(session)
    held = _held_themes(session)
    found: dict[tuple[str, int], str] = {}
    users = session.query(User).filter(*BUILT_FOR)
    for user in users:
        if not edited.is_for(user.plex_account_id):
            continue
        mine = _titles_for(edited, user, held, catalogue)
        for other in others:
            if not other.is_for(user.plex_account_id):
                continue
            shared = clashing_keys(mine.keys(), _titles_for(other, user, held, catalogue).keys())
            if shared:
                found[(other.slug, user.id)] = mine[shared[0]]
    return found


def new_person_clash(session, secrets, collection: Collection, after: RowView) -> tuple[Collection, User, str] | None:
    """The first clash for one person that saving ``collection`` as ``after`` would add, or None."""
    account_by_user, audience_by_collection = ContextBuilder.audience_maps(session)
    before = row_view(session, collection, secrets, account_by_user, audience_by_collection)
    existing = person_clashes(session, secrets, before)
    for (slug, user_id), title in person_clashes(session, secrets, after).items():
        if (slug, user_id) not in existing:
            return (
                session.query(Collection).filter_by(slug=slug).one(),
                session.get(User, user_id),
                title,
            )
    return None


def person_title_clash(session, secrets, collection: Collection, user: User, theme: ThemeSpec) -> Collection | None:
    """Another row of THIS person's that already wears the title ``theme`` would give ``collection``, or None.

    An explore row is titled from each person's own theme, so no row follows a person's theme as its base and
    `rows_titled_from` cannot see it (#121 again). The check is that person's: another row counts only if it
    builds for them, in a library the two could share, under any theme they hold on it, current or queued next.
    """
    template = collection.name_template or collection.name
    if not uses_theme(template):
        return None
    catalogue = load_catalogue(session)
    wanted = title_keys(template, catalogue=catalogue, theme=theme)
    if not wanted:
        return None
    account_by_user, audience_by_collection = ContextBuilder.audience_maps(session)
    held = _held_themes(session)
    for other in session.query(Collection).filter_by(enabled=True, build="per_person"):
        if other.slug == collection.slug:
            continue
        view = row_view(session, other, secrets, account_by_user, audience_by_collection)
        if not view.is_for(user.plex_account_id):
            continue
        if not rows_can_share_a_library(
            collection.media or "both", collection.library_keys or [], view.media, view.library_keys
        ):
            continue
        if clashing_keys(wanted, _titles_for(view, user, held, catalogue).keys()):
            return other
    return None


def rows_titled_from(
    session,
    template: str,
    *,
    secrets=None,
    exclude_slug: str = "",
    build: str = "",
    fallback_name: str = "",
    media: str = "both",
    library_keys=(),
    theme: ThemeSpec | None = None,
    titles: RowTitles | None = None,
) -> list[Collection]:
    """The rows whose collections are ALREADY titled from ``template`` in a library this row could reach.

    The clash test for every path that sets a row title. Two rows resolving to one template render to
    one title, and `delivery._find_this_rows_collection` matches a per-person row by title alone (they
    all share the `shortlist_<userslug>` label) — so the second row to deliver finds the first's
    collection and overwrites its picks, `context_builder.delivered_keys` drops the ratingKey both now
    claim, and removing either row deletes the collection the other is still using.

    Compares the EFFECTIVE template via `row_template`, never the `name` column, because for the
    DEFAULT row those are two different strings: its column reads "✨ Picked for You" (migration 0001)
    while its title comes from the global `row.name_template`, "✨ {library_name} Picked for You". A
    column-level check therefore saw no clash when the row-template gallery's "Picked for You" tile —
    which writes that global string into `name` — was added to a server that still had the default row,
    and the two silently shared one collection per user per library.

    ``exclude_slug`` is the row being edited, which must not clash with itself.

    ``theme`` is the incoming row's theme, which fills its `{theme}` (#138).

    ``titles`` is what the rows are titled, for a caller checking several templates; read here when not given.

    ``media`` and ``library_keys`` are where the incoming row builds; a row that can never build in any
    of the same libraries is skipped (issue #121). A title identifies a per-person row only within one
    library: delivery matches within the library it writes to, and the removal, rename, poster and
    placement paths refuse a title another row builds under there. The defaults ("both", every
    library) overlap everything, which is the old server-wide check. `rows_can_share_a_library` is
    static and errs towards "they can", so a library added to the server later cannot reopen the trap.

    ``build`` is the build of the row being written; a row of the OTHER build is skipped. A shared row
    and a per-person row cannot become one collection however alike their titles: they carry different
    invisible markers (`row_marker(0)` vs `row_marker(account_id)`) and file under
    different labels (`shortlist__shared_<slug>` vs `shortlist_<userslug>`), and
    `_find_this_rows_collection` only ever searches within one label. Refusing that pair was a false
    positive whose message asserted a collision that cannot happen. Two rows of the SAME build are
    still refused — including two shared rows, whose labels do differ, because one Plex library
    holding two identically-titled collections is a trap for the owner even when the engine copes.

    What this cannot see: the per-user `row_name_tpl` override, which `resolve_row_template` places
    between a row's own template and the global one. It applies only to the default row, and only for
    the one user who set it, so a clash through that door is per-user and invisible to a server-wide
    check.
    """
    # Both of the incoming row's possible titles, for the same reason `row_title_keys` collects both.
    titles = titles or RowTitles(session, secrets)
    wanted_keys = title_keys(template, catalogue=titles.catalogue, theme=theme) | {
        k for k in (title_key(fallback_name),) if k
    }
    # An unrenderable template has no title to collide on. That includes every
    # `{top_seed}` template, which renders to "" without picks: rendering the same substitute name
    # would refuse them against each other and against any row genuinely titled that. A `{top_seed}` row's real
    # collision is between two PEOPLE-less renders at delivery time, which `run_user` logs when it happens.
    if not wanted_keys:
        return []
    clashes: list[Collection] = []
    for other in titles.rows:
        if other.slug == exclude_slug:
            continue
        if build and other.build and other.build != build:
            continue
        if not rows_can_share_a_library(media, library_keys, other.media or "both", other.library_keys or []):
            continue
        if clashing_keys(wanted_keys, titles.keys(other)):
            clashes.append(other)
    return clashes
