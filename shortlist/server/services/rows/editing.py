"""Row validation, serialisation and patching, shared by the collections API and the assistant.

Below both transports so neither imports the other. The request models (`CollectionIn`) live here because the
checks read them; the HTTP routes and their response models stay in `shortlist.server.api.collections`."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from loguru import logger
from sqlalchemy import func, text
from sqlalchemy.orm import Session

import shortlist.server.services.runs.context_builder as context_builder
from shortlist.engine.models import (
    COLD_STARTS,
    LANGUAGE_MODES,
    PLEX_SORTS,
    SONARR_MONITOR_MODES,
    SORTED_BY_PLEX,
    SORTERS,
    RowSpec,
    dedupe_slug,
    is_language_code,
    max_row_size,
    normalise_languages,
)
from shortlist.engine.picking.candidates import KNOWN_SOURCES
from shortlist.engine.picking.just_finished import SOURCE as JUST_FINISHED
from shortlist.engine.picking.web_guidance import INSTRUCTION_MODES
from shortlist.engine.rows.placeholders import refusal
from shortlist.engine.rows.targets import target_sections
from shortlist.engine.themes import seasons as seasons_mod
from shortlist.engine.themes.themes import ThemeSpec
from shortlist.server.db.models import (
    DEFAULT_SLUG,
    Collection,
    CollectionAudience,
    Delivery,
    Job,
    PickRow,
    RequestCandidate,
    RowDeliverySnapshot,
    RunSharedRow,
    SharedRowWatch,
    Theme,
    ThemeHistory,
    User,
)
from shortlist.server.scheduler import NEVER_RUNS, crontab_trigger, never_runs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.rows import poster_service, title_clashes
from shortlist.server.services.rows.changes import (
    RowChange,
)
from shortlist.server.services.rows.models import (
    AUDIENCES,
    BUILDS,
    MEDIA,
    ORDERS,
    PLACEMENTS,
    POSTER_MODES,
    AiInstructionsIn,
    CollectionIn,
    size_refusal,
)
from shortlist.server.services.rows.rule_error import RuleError
from shortlist.server.services.rows.views import current_name
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.themes.season_catalogue import load_catalogue
from shortlist.server.services.themes.year_range import refuse_reversed_years
from shortlist.server.services.trailers import answers
from shortlist.server.settings_store import SettingsStore

# Slugs reserved by the engine: `shared` prefixes every shared collection's label, and `probe` is
# kept reserved for backward compatibility. A user-defined collection may not claim either.
RESERVED_SLUGS = {"probe", "shared"}


PLEX_ORDER_REFUSAL = (
    "Plex can only sort by rating, release date or shuffle. Pick one of those orders, or let Shortlist sort the row."
)


def stored_instructions(body: AiInstructionsIn) -> dict[str, str]:
    """What `Collection.prompt` holds: {} for the default, so an untouched row stores exactly what it did."""
    if body.mode == "default":
        return {}
    return {"mode": body.mode, "text": body.text.strip()}


def validate_row(body: CollectionIn) -> None:
    if body.ai_instructions.mode not in INSTRUCTION_MODES:
        raise RuleError("AI instructions must be default, add or own", safe_to_show=True)
    # A row that names its sources without AI web search has no instructions field on screen to fill in.
    web_search_off = bool(body.candidate_sources) and "llm_web" not in body.candidate_sources
    if body.ai_instructions.mode != "default" and not body.ai_instructions.text.strip() and not web_search_off:
        raise RuleError("Write the AI instructions, or choose Use the default.", safe_to_show=True)
    if body.build not in BUILDS:
        raise RuleError(f"build must be one of {sorted(BUILDS)}", safe_to_show=True)
    if body.audience not in AUDIENCES:
        raise RuleError(f"audience must be one of {sorted(AUDIENCES)}", safe_to_show=True)
    if body.media not in MEDIA:
        raise RuleError(f"media must be one of {sorted(MEDIA)}", safe_to_show=True)
    if body.size > max_row_size(body):
        raise RuleError(size_refusal(body), safe_to_show=True)
    unknown = [s for s in body.candidate_sources if s not in KNOWN_SOURCES and s != JUST_FINISHED]
    if unknown:
        raise RuleError(f"unknown candidate source(s) {unknown}; valid: {sorted(KNOWN_SOURCES)}", safe_to_show=True)
    refuse_reversed_years(body.min_year, body.max_year)
    if body.pick_order not in ORDERS:
        raise RuleError(f"pick_order must be one of {sorted(ORDERS)}", safe_to_show=True)
    if body.sorted_by not in SORTERS:
        raise RuleError(f"sorted_by must be one of {sorted(SORTERS)}", safe_to_show=True)
    if body.sorted_by == SORTED_BY_PLEX:
        if body.requests_row:
            raise RuleError("Plex can't sort a requests row. Set Who sorts this row to Shortlist.", safe_to_show=True)
        if body.trailer_row and body.pick_order != "shuffle":  # every clip has the same release date and no rating
            raise RuleError(
                "Plex can only shuffle a Titles to ask for row. Set its order to shuffle.", safe_to_show=True
            )
        if body.pick_order not in PLEX_SORTS:
            raise RuleError(PLEX_ORDER_REFUSAL, safe_to_show=True)
    if body.hide_watched and (body.sorted_by != SORTED_BY_PLEX or body.rewatch or body.trailer_row):
        raise RuleError(
            "Hiding watched titles needs a row Plex sorts that is not a watch it again or Titles to ask for row. "
            "Turn off Hide titles each person has watched.",
            safe_to_show=True,
        )
    if body.cold_start is not None and body.cold_start not in COLD_STARTS:
        raise RuleError(f"cold_start must be null or one of {sorted(COLD_STARTS)}", safe_to_show=True)
    if body.req_sonarr_monitor is not None and body.req_sonarr_monitor not in SONARR_MONITOR_MODES:
        raise RuleError(f"req_sonarr_monitor must be null or one of {sorted(SONARR_MONITOR_MODES)}", safe_to_show=True)
    if body.req_language_mode is not None and body.req_language_mode not in LANGUAGE_MODES:
        raise RuleError(f"req_language_mode must be null or one of {sorted(LANGUAGE_MODES)}", safe_to_show=True)
    if body.req_preferred_languages is not None:
        bad = [c for c in body.req_preferred_languages if not is_language_code(str(c))]
        if bad:
            more = f" (+{len(bad) - 5} more)" if len(bad) > 5 else ""
            raise RuleError(
                # Only the first few, but the rest are COUNTED — otherwise an owner fixes what they
                # were shown and is rejected again for values the message implied were fine.
                (f"req_preferred_languages must be ISO 639-1 codes (two letters, e.g. 'en'); got {bad[:5]}{more}"),
                safe_to_show=True,
            )
        # Normalised on the way IN as well as on the way out. This is defence in depth, not a guard
        # anything currently depends on: `serialize_row` normalises this column on the way out, so the
        # editor never sees a raw value and the run reads through `row_languages_or_inherit` anyway.
        # It is here so the stored value matches what every reader assumes, for anything that reaches
        # the column without going through those — a SQL query, a support bundle, a future consumer.
        body.req_preferred_languages = list(normalise_languages(body.req_preferred_languages))
    if body.req_skip_library_keys is not None:
        keys = (str(key).strip() for key in body.req_skip_library_keys)
        body.req_skip_library_keys = list(dict.fromkeys(key for key in keys if key))
    if body.placement not in PLACEMENTS:
        raise RuleError(f"placement must be one of {sorted(PLACEMENTS)}", safe_to_show=True)
    if body.placement_friends not in PLACEMENTS:
        raise RuleError(f"placement_friends must be one of {sorted(PLACEMENTS)}", safe_to_show=True)
    if body.poster.mode not in POSTER_MODES:
        raise RuleError(f"poster mode must be one of {sorted(POSTER_MODES)}", safe_to_show=True)
    if body.schedule.strip():
        try:
            crontab_trigger(body.schedule.strip())
        except ValueError as e:
            raise RuleError(
                f"Invalid schedule. It needs a 5-field cron (e.g. '30 3 * * *'): {e}", safe_to_show=True
            ) from e
    for lib, anchor in body.hub_anchor.items():
        if not anchor.enabled:
            continue  # "never position this row" needs no anchor of any kind
        if not anchor.top and not anchor.anchor.strip() and not anchor.row.strip():
            raise RuleError(f"hub_anchor[{lib}]: needs 'top', a 'row' slug, or a non-empty 'anchor'", safe_to_show=True)
        if anchor.row.strip() and anchor.anchor.strip():
            # The engine resolves `row` first, so accepting both would silently ignore one of them and
            # leave the editor showing a placement that is not the one in force.
            raise RuleError(f"hub_anchor[{lib}]: set either 'row' or 'anchor', not both", safe_to_show=True)
    validate_pairing(rewatch=body.rewatch, unstarted_only=body.unstarted_only, media=body.media)
    validate_agent(body)
    validate_just_finished(body)
    validate_trigger_gap(body)
    pattern = body.requests_tag_pattern.strip()
    if pattern and "{username}" not in pattern and "{name}" not in pattern:
        raise RuleError("Tag pattern needs {username} or {name} in it", safe_to_show=True)
    validate_trailer_row(body)
    validate_ledger_row(
        requests_row=body.requests_row,
        watchlist_row=body.watchlist_row,
        build=body.build,
        rewatch=body.rewatch,
        seasons=body.seasons,
        has_theme=body.theme_id is not None,
    )


#: A shared row that changes minutes after a finish hints at who did the watching.
SHARED_MIN_GAP_MINUTES = 60


def validate_schedule_runs(schedule: str, *, saved: str = "") -> None:
    """Refuse a new schedule that names no real date. A row already holding one can still be edited for anything else.

    Args:
        schedule: A cron ``validate_row`` has accepted, or blank.
        saved: The row's schedule before this edit.

    Raises:
        RuleError: the schedule would never run.
    """
    wanted = schedule.strip()
    if wanted and wanted != saved.strip() and never_runs(wanted):
        raise RuleError(f"This schedule {NEVER_RUNS}", safe_to_show=True)


def validate_trailer_row(body: CollectionIn) -> None:
    """422 for a setting a trailer row cannot have, or only it can. ``body`` is the merged row."""
    if not body.trailer_row:
        if body.titles_from != "rows":
            raise RuleError("Only a Titles to ask for row can have AI find its titles.", safe_to_show=True)
        return
    if body.build != "per_person":
        raise RuleError("A Titles to ask for row is always one row per person.", safe_to_show=True)
    if (
        body.requests_row
        or body.watchlist_row
        or body.rewatch
        or body.seasons
        or body.theme_id is not None
        or body.theme_mode != "fixed"
    ):
        raise RuleError(
            "A Titles to ask for row can't also be a rewatch, requests, watchlist, seasonal or AI row.",
            safe_to_show=True,
        )
    if body.media != "both" or body.library_keys:
        raise RuleError(
            "A Titles to ask for row builds in the libraries chosen under Settings, Requests, Titles to ask for.",
            safe_to_show=True,
        )


def validate_trigger_gap(body: CollectionIn) -> None:
    """422 for a shared row set to refresh more than once an hour. ``body`` is the merged row."""
    gap = body.trigger_gap_minutes
    if body.build == "shared" and gap is not None and gap < SHARED_MIN_GAP_MINUTES:
        raise RuleError("A shared row can refresh at most once an hour.", safe_to_show=True)


def validate_just_finished(body: CollectionIn) -> None:
    """422 for the ``just_finished`` source anywhere but a "Because you just finished" row. ``body`` is the
    merged row."""
    if JUST_FINISHED not in body.candidate_sources:
        return
    if set(body.candidate_sources) - {JUST_FINISHED, "ai_similar"}:
        raise RuleError(
            "The only source you can add to a Because you just finished row is AI names similar titles.",
            safe_to_show=True,
        )
    if body.build != "per_person":
        raise RuleError("A Because you just finished row is one row per person.", safe_to_show=True)
    if body.rewatch or body.requests_row or body.watchlist_row or body.seasons or body.theme_id is not None:
        raise RuleError(
            "A Because you just finished row can't also be a rewatch, requests, watchlist, seasonal or AI row.",
            safe_to_show=True,
        )
    if body.theme_mode != "fixed":
        raise RuleError("A Because you just finished row can't also be an AI row.", safe_to_show=True)


AGENT_PROMPT_MIN = 10
AGENT_COLUMNS = (
    "agent_prompt",
    "agent_scope",
    "agent_tools",
    "agent_max_steps",
    "agent_max_tokens",
    "agent_max_searches",
    "agent_history",
    "agent_ask_missing",
)


def _end_person_themes(session: Session, collection_id: int) -> None:
    """Stop showing the lists each person has here: they were made for what the row did before its change."""
    entries = session.query(ThemeHistory).filter(ThemeHistory.collection_id == collection_id)
    entries.filter(ThemeHistory.state == "next").delete(synchronize_session=False)
    entries.filter(ThemeHistory.state == "current").update({"state": "past"}, synchronize_session=False)


def validate_agent(body: CollectionIn) -> None:
    """422 for an AI agent row that cannot work. ``body`` is the merged row."""
    if body.theme_mode != "agent":
        return
    if len(body.agent_prompt.strip()) < AGENT_PROMPT_MIN:
        raise RuleError(f"Say what the row should do, in at least {AGENT_PROMPT_MIN} characters.", safe_to_show=True)
    if body.agent_scope == "everyone" and body.build != "shared":
        raise RuleError("A row with one AI list for everyone is a shared row.", safe_to_show=True)
    if body.agent_scope == "everyone" and "watchlist" in body.agent_tools:
        raise RuleError("Only a list for each person can read a Watchlist.", safe_to_show=True)
    if body.agent_scope == "person" and body.build != "per_person":
        raise RuleError("A row with an AI list for each person is one row per person.", safe_to_show=True)
    if body.seasons:
        raise RuleError("An AI row can't also follow seasons.", safe_to_show=True)
    if body.rewatch:
        raise RuleError("An AI row can't also be a rewatch row", safe_to_show=True)
    if body.requests_row:
        raise RuleError(ai_row_refusal("requests"), safe_to_show=True)
    if body.watchlist_row:
        raise RuleError(ai_row_refusal("watchlist"), safe_to_show=True)
    if body.agent_scope == "everyone" and (
        body.refresh_share is not None or body.repeat_cooldown_days is not None or body.avoid_rows
    ):
        raise RuleError("Those controls are for rows built per person.", safe_to_show=True)


def refuse_movie_night_edit(session: Session, collection: Collection, body: CollectionIn, sent: set[str]) -> None:
    """A movie night's people, list and mood are fixed: its titles were chosen for exactly those.

    Someone added later would see a row nothing checked for them. The editor re-sends every field, so only a
    changed value is refused.
    """
    if not collection.movie_night:
        return
    fixed = ("build", "audience", "media", "theme_mode", "theme_id", "seasons", "rewatch", "agent_prompt")
    changed = any(field in sent and getattr(body, field) != getattr(collection, field) for field in fixed)
    if not changed and "audience_user_ids" in sent:
        stored = session.query(CollectionAudience.user_id).filter_by(collection_id=collection.id)
        changed = set(body.audience_user_ids) != {user_id for (user_id,) in stored}
    if changed:
        raise RuleError("A movie night keeps its people, mood and films. End it and make a new one instead.")


def ai_row_refusal(kind: str) -> str:
    """Why an AI row can't be a "requests" or "watchlist" row, worded once for both checks that refuse it."""
    return f"An AI row can't also be a {kind} row"


def validate_ledger_row(
    *, requests_row: bool, watchlist_row: bool, build: str, rewatch: bool, seasons: list[str], has_theme: bool = False
) -> None:
    """The shapes a "Your requests" or "From your watchlist" row cannot take. What a person asked for or saved
    is theirs alone, so the row is always per-person; it holds titles they have NOT seen, so it cannot lead
    with finished ones; a title arrives when it arrives, so no season decides whether the row shows; and it
    has one source, so it is neither the other ledger kind nor an AI row.

    Keyword-only like `validate_pairing`, and for the same reason: a PATCH judges the MERGED row, so flipping
    `rewatch` on a requests row is refused as surely as flipping `requests_row` on a rewatch row.
    """
    if requests_row and watchlist_row:
        raise RuleError("A watchlist row can't also be a requests row", safe_to_show=True)
    if requests_row:
        kind, whenever = "requests", "what they asked for whenever it lands"
    elif watchlist_row:
        kind, whenever = "watchlist", "what they saved whenever it arrives"
    else:
        return
    if build != "per_person":
        raise RuleError(f"A {kind} row is always one row per person", safe_to_show=True)
    if rewatch:
        raise RuleError(f"A {kind} row can't also be a rewatch row", safe_to_show=True)
    if seasons:
        raise RuleError(f"A {kind} row can't be seasonal. It shows {whenever}.", safe_to_show=True)
    if has_theme:
        raise RuleError(ai_row_refusal(kind), safe_to_show=True)


def followed_rows(hub_anchor: object) -> dict[str, str]:
    """Section key -> the row each stored ``hub_anchor`` entry positions its row against.

    Read with the engine's own parser, so an entry that is switched off or set to top follows nothing,
    whatever ``row`` it still carries.
    """
    parsed = context_builder.ContextBuilder.parse_hub_anchors(hub_anchor)
    return {library: anchor.anchor_row for library, anchor in parsed.items() if anchor.anchor_row}


def validate_anchor_rows(session: Session, body: CollectionIn, editing_slug: str) -> None:
    """Refuse a row anchor that names a row which doesn't exist, itself, or a cycle.

    Checked HERE and not only in the engine because the engine's only sane response to a cycle is to
    drop the placement and fall back to the library default — so the row lands somewhere the owner
    did not choose. It is recorded (`placed: False` in the run's shelf audit) rather than silent, but
    the moment to say "these two rows point at each other" is still while someone is looking at the
    screen that created it.

    ``editing_slug`` is "" when creating: a brand-new row has no slug yet and nothing can point at it,
    so it cannot be part of a cycle — only its own outgoing edges need checking.
    """
    wanted = followed_rows({lib: a.model_dump() for lib, a in body.hub_anchor.items()})
    if not wanted:
        return
    rows = {c.slug: followed_rows(c.hub_anchor) for c in session.query(Collection).all()}
    for lib, target in wanted.items():
        if target == editing_slug:
            raise RuleError(f"hub_anchor[{lib}]: a row can't be positioned after itself", safe_to_show=True)
        if target not in rows:
            raise RuleError(f"hub_anchor[{lib}]: there's no row called '{target}'")
        # Walk the chain this edge would create. Every row's own anchor for THIS library is the next
        # hop; landing back on the row being edited means the chain closes on itself.
        seen, hop = set(), target
        while hop:
            if hop == editing_slug:
                raise RuleError(f"hub_anchor[{lib}]: that would make a loop. '{target}' already leads back here")
            if hop in seen:
                # A loop further down the chain that this edit did not create. Refusing here would
                # blame the person for someone else's tangle and give them nothing to act on; the
                # engine already declines to place a cycle, and this edit is genuinely fine.
                logger.warning(
                    "row placement: library {} already contains a loop at '{}' — leaving it to the engine "
                    "to skip; the row being saved is not part of it",
                    lib,
                    hop,
                )
                break
            seen.add(hop)
            hop = rows.get(hop, {}).get(lib, "")


def anchored_to(hub_anchor: object, gone: str) -> set[str]:
    """The libraries where a stored ``hub_anchor`` positions its row relative to row ``gone``.

    The single definition of that match, so the DELETE preview's warning and the delete that carries
    it out cannot disagree about which rows lose their placement. Only an entry that FOLLOWS the row
    counts: an off or top entry with a leftover ``row`` stays, because dropping it would put the row at
    the top of a library the owner said never to position it in. A placement anchored to a foreign
    collection TITLE names no row and survives the delete.
    """
    return {library for library, target in followed_rows(hub_anchor).items() if target == gone}


def rows_anchored_to(session: Session, gone: str) -> list[str]:
    """Slugs of the rows whose shelf placement is positioned relative to row ``gone`` — read only."""
    return [row.slug for row in session.query(Collection).all() if anchored_to(row.hub_anchor, gone)]


def validate_pairing(*, rewatch: bool, unstarted_only: bool, media: str) -> None:
    """Refuse the two combinations of these three fields that a row cannot honour.

    Its own function because a PATCH must check the MERGED row, not the request body — `CollectionIn`
    hands `validate_row` its DEFAULTS for anything the request omitted, so a row already set to rewatch
    could be sent `unstarted_only: true` alone, `body.rewatch` would read as its default False, no
    contradiction would be seen, and the invalid pair would land in the database one field at a time.
    Same for `unstarted_only` surviving a narrowing to a movies-only row.
    """
    # Contradictory, and it fails SILENTLY rather than loudly: `unstarted_only` leaves the pool holding
    # only never-opened series, so the rewatch ordering finds nothing finished to lead with and the row
    # fills entirely with new titles — a shelf of unseen shows under a "things you've already seen"
    # title. Refusing is the only outcome that can't mislead.
    if rewatch and unstarted_only:
        raise RuleError(
            "A rewatch row can't also exclude everything already started. They ask for opposite things.",
            safe_to_show=True,
        )
    # "Shows only" in the field's own docs, and structurally: `started_shows` yields only show keys, so
    # on a movies row the flag is inert. Storing an inert setting the editor won't even show is how a
    # row ends up behaving unlike what its settings say.
    if unstarted_only and media == "movie":
        raise RuleError("unstarted_only applies to shows only.", safe_to_show=True)


def reject_season_name_without_seasons(template: str, seasons: list[str], *, row_has_theme: bool = False) -> None:
    """Refuse a name that uses the season on a row that follows none, or the theme on a row that is not an AI
    row: it could never be filled in, so the row would never be built for anyone (discussion #124, #138)."""
    if why := refusal(template or "", "row_name", row_has_seasons=bool(seasons), row_has_theme=row_has_theme):
        raise RuleError(why, safe_to_show=True)


def validate_theme(
    session: Session,
    theme_id: int | None,
    *,
    build: str,
    seasons: list[str],
    rewatch: bool = False,
    requests_row: bool = False,
    watchlist_row: bool = False,
    trusted_theme: Theme | None = None,
) -> Theme | None:
    """The theme an AI row follows, or None for an ordinary row; 422 for a row a theme cannot drive.

    Keyword-only on what the row will be, like `validate_ledger_row`: a PATCH judges the MERGED row.
    AI rows are per-person in v1, and a theme has no calendar, so a season is refused too.
    """
    if trusted_theme is not None:
        from sqlalchemy import inspect

        if theme_id is not None or not inspect(trusted_theme).transient:
            raise ValueError("A trusted theme projection must be transient and cannot replace a saved theme ID.")
    if theme_id is None and trusted_theme is None:
        return None
    theme = trusted_theme if trusted_theme is not None else session.get(Theme, theme_id)
    if theme is None:
        raise RuleError("That theme doesn't exist. Write or pick one first.", safe_to_show=True)
    if build != "per_person":
        raise RuleError("An AI row is always one row per person.", safe_to_show=True)
    if seasons:
        raise RuleError("An AI row can't also follow seasons.", safe_to_show=True)
    if rewatch:
        raise RuleError("An AI row can't also be a rewatch row", safe_to_show=True)
    if requests_row:
        raise RuleError(ai_row_refusal("requests"), safe_to_show=True)
    if watchlist_row:
        raise RuleError(ai_row_refusal("watchlist"), safe_to_show=True)
    return theme


EXPLORE_DEFAULTS = {
    "theme_mode": "fixed",
    "explore_brief": "",
    "theme_days": None,
    "min_titles": None,
    "refresh_share": None,
    "repeat_cooldown_days": None,
    "avoid_rows": None,
}


EXPLORE_COLUMNS = tuple(EXPLORE_DEFAULTS)


def themeless_columns(row: Any) -> frozenset[str]:
    """The `EXPLORE_COLUMNS` a row without a theme may set, by its kind (a `Collection` or a `CollectionIn`)."""
    if row.trailer_row:
        return frozenset({"min_titles"})
    if row.build == "per_person" and not (row.requests_row or row.watchlist_row or row.rewatch):
        return frozenset({"avoid_rows"})
    return frozenset()


def validate_explore(
    session: Session,
    values: dict,
    *,
    theme_id: int | None,
    own_slug: str,
    only: set[str] | None = None,
    already_avoided: tuple[str, ...] = (),
    has_theme: bool | None = None,
    themeless: frozenset[str] = frozenset(),
    stored: dict | None = None,
) -> None:
    """422 for Explore settings or over-time controls a row cannot use (#138).

    ``values`` is the merged row. They need a theme, apart from the ``themeless`` ones the row's kind takes
    (`themeless_columns`). ``only`` limits that check to the fields a PATCH actually sent, and one it re-sends
    as ``stored`` passes: the editor sends every field, and a kind switch clears what the new kind can't have
    (`apply_row_patch`). ``avoid_rows`` must name other, existing
    per-person rows, but only a slug the request newly ADDS is checked: ``already_avoided`` are the row's stored
    ones, which a row deleted since then must not make unsavable.
    """
    if not (theme_id is not None if has_theme is None else has_theme):

        def kept_as_stored(column: str) -> bool:
            if stored is None:
                return False
            if column == "avoid_rows":  # a deleted row drops out of what the editor was shown
                return set(values[column] or []) <= set(stored[column] or [])
            return values[column] == stored[column]

        stray = {
            c
            for c in (only if only is not None else EXPLORE_COLUMNS)
            if c not in themeless and values[c] != EXPLORE_DEFAULTS[c] and not kept_as_stored(c)
        }
        if stray == {"avoid_rows"}:
            raise RuleError(
                "Only a row for each person that picks from your library can keep other rows' titles out. "
                "Untick the rows under “Keep out titles already in”.",
                safe_to_show=True,
            )
        if stray == {"min_titles"}:
            raise RuleError(
                "Only an AI row or a “Titles to ask for” row can be hidden for having too few titles. "
                "Turn off “Hide the row when it has too few titles”.",
                safe_to_show=True,
            )
        if stray:
            raise RuleError(
                "Explore and the over-time controls only apply to an AI row. Give the row a theme.", safe_to_show=True
            )
    for slug in values["avoid_rows"] or []:
        if slug in already_avoided:
            continue
        if slug == own_slug:
            raise RuleError(f"A row can't keep out its own titles (“{slug}”).", safe_to_show=True)
        other = session.query(Collection).filter(Collection.slug == slug).first()
        if other is None:
            raise RuleError(f"There is no row “{slug}” to keep out.")
        if other.build != "per_person":
            raise RuleError(f"“{slug}” is a shared row. Only per-person rows can be kept out.")


def unattributed_theme_tokens(session: Session, theme: Theme | None, *, exclude_id: int | None) -> int:
    """The tokens a theme cost that no row has been charged for yet: all of them while no other row follows it.

    A new row's list is saved before the row exists, so those tokens had no row to land on. Computed, not
    stored: a theme another row already follows has had its tokens counted by that row, and counting them
    again would double them.
    """
    if theme is None or not theme.ai_tokens:
        return 0
    others = session.query(Collection.id).filter(Collection.theme_id == theme.id)
    if exclude_id is not None:
        others = others.filter(Collection.id != exclude_id)
    return 0 if others.first() else int(theme.ai_tokens)


def reject_duplicate_name(
    session: Session,
    secrets: SecretBox | None,
    template: str,
    *,
    exclude_slug: str = "",
    build: str = "",
    fallback_name: str = "",
    media: str = "both",
    library_keys: Iterable[str | int] = (),
    already_clashing: frozenset[str] = frozenset(),
    theme: ThemeSpec | None = None,
) -> None:
    """Refuse a row title another row is already titled from — see `title_clashes.rows_titled_from` for
    what "already titled from" means and why the `name` column is the wrong thing to compare.

    ``template`` is the EFFECTIVE template being proposed (`name_template or name`), not the raw name:
    a row that carries its own template is titled from that, so changing only its `name` cannot clash
    with anything, and changing only its `name_template` very much can.

    ``media``/``library_keys`` are where the row builds: a title only has to be unique among rows that
    could build in one library with it (issue #121). ``already_clashing`` holds the slugs this row
    clashed with BEFORE the edit, which are not refused again — the rule is "no NEW clashes".
    """
    clash = next(
        (
            row
            for row in title_clashes.rows_titled_from(
                session,
                template,
                secrets=secrets,
                exclude_slug=exclude_slug,
                build=build,
                fallback_name=fallback_name,
                media=media,
                library_keys=library_keys,
                theme=theme,
            )
            if row.slug not in already_clashing
        ),
        None,
    )
    if clash is None:
        return
    # Name the row by SLUG as well. The clashing row's `name` is usually the very string being
    # rejected, so the message read "'Friday Films' is already the title of the row 'Friday Films'" —
    # a tautology that named nothing the owner could go and find.
    whose = (
        "your default row, whose title is the template in Settings → Defaults"
        if clash.slug == DEFAULT_SLUG
        else f"the row {clash.name!r} ({clash.slug})"
    )
    # Name the FIELD that collided, not just the row. Quoting only the row name ("'More like {top_seed}' is already
    # the title of …") on a fallback clash sends the operator to the box that isn't the problem.
    culprit = template
    where = "name"
    if fallback_name and title_clashes.title_key(fallback_name) in title_clashes.row_title_keys(
        session, clash, secrets, catalogue=load_catalogue(session)
    ):
        culprit = fallback_name
        where = "\u201cName for new people\u201d"
    raise RuleError(
        f"{culprit!r} is already the title of {whose}, which can build in the same library. "
        f"Rows in one library need different titles. Pick a different {where} "
        "or build the two rows in different libraries."
    )


#: PATCH fields that can move a row's title for a person, or the libraries and people it shares with another row.
TITLE_MOVING_FIELDS = {
    "name",
    "name_template",
    "media",
    "library_keys",
    "audience",
    "audience_user_ids",
    "theme_mode",
    "theme_id",
    "agent_scope",
    "enabled",
    "fallback_name",
}


def reject_new_person_title_clash(
    session: Session,
    secrets: SecretBox | None,
    collection: Collection,
    body: CollectionIn,
    sent: set[str],
    *,
    media: str,
    library_keys: list[str],
    theme: ThemeSpec | None,
) -> None:
    """422 when this edit would give one person two rows of one title in a library both build in.

    An explore row wears each person's own theme, which the server-wide title check never sees (#121). So the
    edit is judged per person: the clashes that exist now against those that would exist after it. Only a clash
    the edit ADDS is refused, so a row that already clashes stays editable for anything unrelated.
    """
    account_by_user, audience_by_collection = context_builder.ContextBuilder.audience_maps(session)
    audience_sent = bool(sent & {"audience", "audience_user_ids"})
    if audience_sent:
        subset = (body.audience if "audience" in sent else collection.audience) == "subset"
        members = audience_after_set(session, collection, body)
        accounts = frozenset(account_by_user[uid] for uid in members if uid in account_by_user) if subset else None
    else:
        accounts = title_clashes.frozenset_or_none(
            context_builder.ContextBuilder.subset_audience(collection, account_by_user, audience_by_collection)
        )
    theme_mode = body.theme_mode if "theme_mode" in sent else collection.theme_mode
    after = title_clashes.RowView(
        slug=collection.slug,
        name=collection.name,
        template=merged_template(collection, body, sent),
        fallback_name=(body.fallback_name if "fallback_name" in sent else collection.fallback_name) or "",
        media=media or "both",
        library_keys=tuple(str(k) for k in library_keys),
        audience=accounts,
        base_theme=theme,
        explore=theme_mode == "explore"
        or (
            theme_mode == "agent"
            and (body.agent_scope if "agent_scope" in sent else collection.agent_scope) == "person"
        ),
        row_id=collection.id,
    )
    clash = title_clashes.new_person_clash(session, secrets, collection, after)
    if clash is None:
        return
    other, person, title = clash
    who = person.display_name
    raise RuleError(
        f"{title!r} would be the title of this row for {who}"
        f" and of the row {other.name!r} ({other.slug}) too, in a library both build in. "
        "Rows in one library need different titles. Pick a different name, theme or library."
    )


def unique_slug(session: Session, base: str) -> str:
    """A slug no row has now AND no history still names.

    The slug is a row's identity in every history table, and deleting a row frees it in `collections`
    alone. A new row that took it over inherited the deleted row's last picks (redelivered as "not due
    to rebuild"), its delivery ledger, its shared-row picks and watch credits, and its queued requests —
    seen live on 2026-09-13. A delivered row's history is kept (run pruning leaves picks, deliveries and
    watch credits alone), so in practice its slug stays reserved for good.

    Skipped/pending run outcomes and retained delivery snapshots also reserve the identity even
    when no pick or current delivery remains. Otherwise a replacement inherits another row's reports.

    A pending `row.reconcile` for the slug counts too, including one inside `assistant.converge`.
    DELETE queues it before dropping the row, and it
    cannot start while a run is in flight — a run that still holds the old row, and persists its picks
    under the slug as each person finishes. When the job does start it removes by the slug's ledger
    keys, which would by then be the NEW row's collections.

    The default row's slug is never handed out: `picked` makes a row the default one everywhere,
    titled from the global template and credited with legacy picks stored under a blank slug.
    """
    base = base if base not in RESERVED_SLUGS | {DEFAULT_SLUG} else f"{base}_row"
    columns = (
        Collection.slug,
        PickRow.collection_slug,
        Delivery.collection_slug,
        RunSharedRow.collection_slug,
        SharedRowWatch.collection_slug,
        RequestCandidate.row_slug,
        RowDeliverySnapshot.collection_slug,
    )

    def is_taken(slug: str) -> bool:
        if any(session.query(column).filter(column == slug).first() is not None for column in columns):
            return True
        # These are structured JSON identities, not free text. Bind the exact slug so
        # punctuation and prefix matches cannot attach one row's history to another.
        histories = (
            "SELECT 1 FROM run_users, json_each(run_users.rows_considered) AS outcome "
            "WHERE outcome.key = :slug LIMIT 1",
            "SELECT 1 FROM runs, json_each(runs.stats, '$.expected_rows') AS expected "
            "WHERE expected.type = 'object' AND json_extract(expected.value, '$.slug') = :slug LIMIT 1",
            "SELECT 1 FROM jobs, json_each(jobs.payload, '$.steps') AS step "
            "WHERE jobs.kind = 'assistant.converge' AND jobs.status IN ('queued', 'running') "
            "AND step.type = 'object' AND json_extract(step.value, '$.kind') = 'row.reconcile' "
            "AND json_extract(step.value, '$.payload.slug') = :slug LIMIT 1",
        )
        if any(session.execute(text(query), {"slug": slug}).first() is not None for query in histories):
            return True
        pending_removal = session.query(Job.id).filter(
            Job.kind == "row.reconcile",
            Job.status.in_(("queued", "running")),
            func.json_extract(Job.payload, "$.slug") == slug,
        )
        return pending_removal.first() is not None

    return dedupe_slug(base, is_taken)


def set_audience(session: Session, collection: Collection, body: CollectionIn) -> None:
    """Replace this row's audience with the requested user ids, refusing any that don't exist
    (see :func:`validate_audience_ids`) before anything is deleted."""
    validate_audience_ids(session, body)
    members = audience_after_set(session, collection, body)  # read before the delete: it may be the stored list
    session.query(CollectionAudience).filter_by(collection_id=collection.id).delete()
    for user_id in members:
        session.add(CollectionAudience(collection_id=collection.id, user_id=user_id))


def audience_after_set(session: Session, collection: Collection, body: CollectionIn) -> list[int]:
    """The membership :func:`set_audience` leaves behind, deduped and in request order.

    Each half of the audience comes from the request when the request sent it and from the row when it
    did not, so a PATCH naming only the people, or only "subset", never reads the other half's default.
    """
    sent = body.model_fields_set
    if (body.audience if "audience" in sent else collection.audience) != "subset":
        return []
    if "audience_user_ids" in sent:
        return list(dict.fromkeys(body.audience_user_ids))  # dedupe, keep order
    stored = session.query(CollectionAudience.user_id).filter_by(collection_id=collection.id)
    return sorted(user_id for (user_id,) in stored)


def validate_audience_ids(session: Session, body: CollectionIn) -> None:
    """Refuse an audience naming a user who does not exist.

    Its own function so the PATCH handler can run it before its first write, and so a preview, which
    writes nothing, refuses the same ids the save would.

    Raises:
        RuleError: 422 naming the unknown ids. `CollectionAudience.user_id` is a foreign key and
            the connection runs with ``PRAGMA foreign_keys=ON``, so an unknown id otherwise surfaces
            as an `IntegrityError` at commit — an unhandled 500 carrying a SQL string, where every
            other bad input on this router is a 422. And on a SHARED row this list decides who is
            excluded from the share filter, so silently dropping an unrecognised id is the wrong
            direction to fail in.
    """
    if "audience" in body.model_fields_set and body.audience != "subset":
        return
    wanted = list(dict.fromkeys(body.audience_user_ids))
    if not wanted:
        return
    known = {user_id for (user_id,) in session.query(User.id).filter(User.id.in_(wanted)).all()}
    if unknown := [user_id for user_id in wanted if user_id not in known]:
        raise RuleError(f"No such user(s): {unknown}. The audience must be existing users.")


def known_seasons(slugs: list[str], *, catalogue: seasons_mod.Catalogue) -> list[str]:
    """Known seasons only, de-duplicated and in calendar order, so equal choices compare equal.

    In the handlers rather than a field validator on ``CollectionIn``: the catalogue holds the owner's own
    seasons (issue #137), which live in the database, and a validator has no session to read them with.
    """
    try:
        return seasons_mod.normalise_slugs(slugs, catalogue=catalogue)
    except ValueError as e:
        raise RuleError(str(e)) from None


#: This row's own request floors and Arr target; null on any of them means inherit the global. Named once
#: for create and edit alike: the create constructor listed columns by hand and missed every one of these.
REQUEST_COLUMNS = (
    "req_min_rating",
    "req_min_votes",
    "req_min_demand",
    "req_min_year",
    "req_max_year",
    "req_auto_send",
    "req_auto_min_demand",
    "req_auto_min_rating",
    "req_max_per_row",
    "req_radarr_quality_profile_id",
    "req_radarr_root_folder",
    "req_sonarr_quality_profile_id",
    "req_sonarr_root_folder",
    "req_sonarr_monitor",
    "req_season_count",
    "req_language_mode",
    "req_preferred_languages",
    "req_min_rating_other",
    "req_skip_library_keys",
    "req_auto_user_tag",
)


# Columns a PATCH may set directly, name (needs a dup check) and audience (needs shaping)
# handled separately.
PATCHABLE_COLUMNS = (
    "build",
    "audience",
    "enabled",
    "schedule",
    "size",
    "media",
    "sort_order",
    "name_template",
    "fallback_name",
    # Reach Plex on the row's next run, like its poster — they owe Plex nothing at save time.
    "description",
    "sort_title_prefix",
    "min_watchers",
    "request_tag",
    "candidate_sources",
    "watched_pct",
    "rewatch",
    "rewatch_cooldown_days",
    "requests_row",
    "requests_window_days",
    "requests_tag_pattern",
    "requests_early_refresh",
    "watchlist_row",
    "trailer_row",
    "titles_from",
    "unstarted_only",
    "refresh_days",
    "idle_hold_days",
    "recency",
    "recent_count",
    "favourite_count",
    "older_count",
    "max_seeds",
    "max_runtime",
    "min_year",
    "max_year",
    "min_rating",
    "cold_start",
    "seed_window",
    *REQUEST_COLUMNS,
    "pick_order",
    "sorted_by",
    "hide_watched",
    "popular_days",
    "triggers",
    "trigger_gap_minutes",
    "placement",
    "placement_friends",
    "show_days",
    "seasons",
    "season_lead_days",
    "season_after_days",
    "library_keys",
    "theme_id",
    *EXPLORE_COLUMNS,
    *AGENT_COLUMNS,
)


def stranded_sections(
    sections: list | None,
    *,
    old_media: str,
    old_keys: list[str],
    new_media: str,
    new_keys: list[str],
) -> set[str] | None:
    """Section keys this row USED to deliver into and no longer does.

    Narrowing a row is not the same as removing it: the collections in the libraries it still targets
    are live. So the set is a difference, computed with the engine's own `target_sections` so it can
    never drift from where delivery actually writes.

    Args:
        sections: The server's libraries, or None when they could not be read.
        old_media: The row's media before.
        old_keys: Its library keys before ([] = every library of the media type).
        new_media: The media after.
        new_keys: The library keys after.

    Returns:
        Empty when the row widened or nothing moved. None when the scope moved and ``sections`` is missing
        or empty: not knowing which libraries exist must never read as "nothing to remove" or "everything".
    """
    if (old_media, sorted(old_keys)) == (new_media, sorted(new_keys)):
        return set()
    if not sections:
        return None

    def targeted(media: str, keys: list[str]) -> set[str]:
        spec = RowSpec(slug="", name_template="", size=0, media=media, library_keys=list(keys))
        return {str(s.key) for s in target_sections(sections, spec)}

    return targeted(old_media, old_keys) - targeted(new_media, new_keys)


def apply_row_patch(
    session: Session,
    secrets: SecretBox | None,
    collection: Collection,
    body: CollectionIn,
    sent: set[str],
    *,
    is_default: bool,
    default_rename_to: str,
    actor: dict | None = None,
) -> None:
    """Write a validated PATCH onto the row. Every write the handler makes, and nothing else.

    Split out so the handler reads validate → (preview and stop) → apply: a preview must write nothing
    and hold no write transaction, so every write sits on this side of that line.

    Args:
        session: Open session; the caller commits.
        secrets: Secret store, for `SettingsStore`.
        collection: The row to write onto.
        body: The validated edit.
        sent: ``body.model_fields_set`` — only these fields move.
        is_default: Whether this is the DEFAULT row, whose title is a global setting.
        default_rename_to: The new global ``row.name_template`` a default-row rename resolved to,
            or "" for every other edit. Resolved by the caller before the preview branch.
    """
    was_requests_row = bool(collection.requests_row)  # read before the column loop overwrites it
    was_agent = (collection.theme_mode, collection.agent_scope, collection.theme_id)
    asked_for = answers.asks_for(collection)
    store = SettingsStore(session, secrets)
    old_name = current_name(collection, str(store.get("row.name_template") or ""))
    if default_rename_to:
        store.set_in_transaction("row.name_template", default_rename_to)
    elif "name" in sent and not is_default:
        collection.name = body.name
    for column in PATCHABLE_COLUMNS:
        if column in sent:
            # The DEFAULT row must never carry its own `name_template`: its title IS the global
            # `row.name_template`, written just above, and every reader takes it from there, so a
            # stored value would only go stale. The rename screen sends `name` and `name_template`
            # together, which is right for every other row, so the guard belongs here rather than
            # in one caller.
            if column == "name_template" and is_default:
                continue
            value = getattr(body, column)
            if column == "triggers":
                value = [trigger.model_dump() for trigger in value]
            setattr(collection, column, value)
    if not collection.requests_row:
        collection.requests_early_refresh = False  # only a requests row has requests to wait for
    elif not was_requests_row and "requests_early_refresh" not in sent:
        collection.requests_early_refresh = True  # a row turned into a requests row starts on
    if collection.trailer_row:
        answers.ask_again(session, collection, before=asked_for)
    if "agent" in (was_agent[0], collection.theme_mode) and was_agent[:2] != (
        collection.theme_mode,
        collection.agent_scope,
    ):
        _end_person_themes(session, collection.id)
    if collection.theme_mode == "agent":
        # Only the agent sets an agent row's theme. A row newly one, or made for someone else, starts with none.
        same = was_agent[:2] == ("agent", collection.agent_scope)
        collection.theme_id = was_agent[2] if same else None
    if collection.theme_mode != "agent" and collection.theme_id is None:
        # Not an AI row (any more): only what its kind takes without a theme stays.
        kept = themeless_columns(collection)
        for column, default in EXPLORE_DEFAULTS.items():
            if column not in kept:
                setattr(collection, column, default)
    if "schedule" in sent:
        collection.schedule = body.schedule.strip()  # a whitespace-only cron means "no schedule"
    if "poster" in sent:
        collection.poster = body.poster.model_dump()
        mode = body.poster.mode or "default"
        add_audit(session, "collection.poster", "info", slug=collection.slug, mode=mode, actor=actor)
    new_name = current_name(collection, default_rename_to or old_name)
    poster_service.follow_name(collection, old_name, new_name)
    if "ai_instructions" in sent:
        collection.prompt = stored_instructions(body.ai_instructions)
        add_audit(
            session,
            "collection.ai_instructions",
            "info",
            slug=collection.slug,
            mode=body.ai_instructions.mode,
            chars=len(body.ai_instructions.text.strip()),
            actor=actor,
        )
    if "hub_anchor" in sent:
        collection.hub_anchor = {k: v.model_dump() for k, v in body.hub_anchor.items()}
    if sent & {"audience", "audience_user_ids"}:
        set_audience(session, collection, body)


def merged_template(collection: Collection, body: CollectionIn, sent: set[str]) -> str:
    """This row's effective title template once the PATCH lands.

    Delivery renders from ``name_template or name``, and a PATCH may send either half — so both are
    taken from the request when the request sent them and off the row when it did not. One
    definition because the duplicate-title check and the rename plan must agree on the title: a check
    that disagrees with the rename is a check of nothing.
    """
    return (body.name_template if "name_template" in sent else collection.name_template) or (
        body.name if "name" in sent else collection.name
    )


def row_snapshot(session: Session, collection: Collection) -> dict:
    """The fields a row edit is judged on, read off the row as it stands right now.

    Taken once before the patch and once after, so `plan_row_changes` compares two like-for-like
    pictures instead of the handler tracking eleven "did this change?" flags down its own body.
    """
    if collection.audience == "everyone":
        # "everyone" is not a stable set — it resolves to whoever is on the roster at this moment,
        # which is what makes a row switched from a subset to everyone drop nobody.
        audience = frozenset(user_id for (user_id,) in session.query(User.id).all())
    else:
        audience = frozenset(
            a.user_id for a in session.query(CollectionAudience).filter_by(collection_id=collection.id)
        )
    return {
        "slug": collection.slug,
        "build": collection.build,
        "enabled": bool(collection.enabled),
        # Narrowing either of these — "both" media down to movies only, or dropping a library from the
        # list — leaves the collections in the libraries it walked away from with nothing to ever
        # revisit them: delivery no longer targets those libraries, so they are never refreshed, never
        # removed, and re-promoted every run by promotion's no-spec fallback.
        "media": collection.media,
        "libraries": tuple(str(k) for k in (collection.library_keys or [])),
        "audience": audience,
        "poster_mode": (collection.poster or {}).get("mode") or "",
        "show_days": tuple(collection.show_days or []),
        "calendar": (
            tuple(collection.seasons or []),
            collection.season_lead_days,
            collection.season_after_days,
        ),
    }


def projected_snapshot(session: Session, collection: Collection, body: CollectionIn, sent: set[str]) -> dict:
    """What :func:`row_snapshot` WOULD return after this PATCH, computed without touching the row.

    The dry-run counterpart to `row_snapshot`, and deliberately NOT "apply it and roll back": a
    preview must write nothing and hold no write transaction.

    Every field here is one `row_snapshot` reads, resolved the way the apply path resolves it. A
    projection that drifts is a preview that lies about a deletion, which is worse than no preview at
    all, so `test_a_dry_run_projects_exactly_what_the_real_patch_produces` runs both over the matrix
    `plan_row_changes` branches on. Every row in that matrix is `audience="everyone"`, so the subset
    branch is pinned separately in `test_api_collections_audience_merge.py`.

    Args:
        session: Open session, for resolving the audience against the roster.
        collection: The row as it stands, unmodified.
        body: The requested edit.
        sent: ``body.model_fields_set`` — a PATCH only moves the fields it actually sent.

    Returns:
        The same shape `row_snapshot` returns.

    The caller must have run `validate_audience_ids` first; this projects a VALID edit and does not
    re-check one.
    """
    before = row_snapshot(session, collection)
    # The row's `audience` column takes the request's value only when the request sent it...
    audience_kind = body.audience if "audience" in sent else collection.audience
    if audience_kind == "everyone":
        # ...and "everyone" ignores the membership table entirely, resolving to whoever is on the
        # roster right now — which is what makes a row switched to everyone drop nobody.
        audience = frozenset(user_id for (user_id,) in session.query(User.id).all())
    elif sent & {"audience", "audience_user_ids"}:
        # The same function the save writes the membership with, so the preview cannot disagree with it.
        audience = frozenset(audience_after_set(session, collection, body))
    else:
        audience = before["audience"]
    return {
        "slug": collection.slug,
        "build": body.build if "build" in sent else before["build"],
        "enabled": bool(body.enabled) if "enabled" in sent else before["enabled"],
        "media": body.media if "media" in sent else before["media"],
        "libraries": tuple(str(k) for k in body.library_keys) if "library_keys" in sent else before["libraries"],
        "audience": audience,
        "poster_mode": (body.poster.mode or "") if "poster" in sent else before["poster_mode"],
        "show_days": tuple(body.show_days) if "show_days" in sent else before["show_days"],
        "calendar": (
            tuple(body.seasons) if "seasons" in sent else before["calendar"][0],
            body.season_lead_days if "season_lead_days" in sent else before["calendar"][1],
            body.season_after_days if "season_after_days" in sent else before["calendar"][2],
        ),
    }


def row_change(
    before: dict, after: dict, *, template_before: str, template_after: str, defer_rename: bool
) -> RowChange:
    """The before/after pair the planner reads, built the same way for a save and for a preview.

    One construction site on purpose: the two paths differ only in how ``after`` was obtained, and a
    second copy of this mapping is a place for a preview to describe a different edit from the one
    the save performs.
    """
    return RowChange(
        slug=before["slug"],
        build_before=before["build"],
        build_after=after["build"],
        enabled_before=before["enabled"],
        enabled_after=after["enabled"],
        media_before=before["media"],
        media_after=after["media"],
        libraries_before=before["libraries"],
        libraries_after=after["libraries"],
        audience_before=before["audience"],
        audience_after=after["audience"],
        template_before=template_before,
        template_after=template_after,
        poster_mode_before=before["poster_mode"],
        poster_mode_after=after["poster_mode"],
        days_before=before["show_days"],
        days_after=after["show_days"],
        calendar_before=before["calendar"],
        calendar_after=after["calendar"],
        defer_rename=defer_rename,
    )
