"""The library indexes a run reads once: which TMDB id each title in each library has, cached between runs."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping

from loguru import logger

from shortlist.engine.clients.plex_pms import content_sections, section_kind
from shortlist.engine.context import EngineContext, emit
from shortlist.engine.library import reader
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import (
    MediaType,
    UserProfile,
)
from shortlist.engine.rows.targets import target_sections

# The real invalidation is the section SIGNATURE (item count + last-updated + Agregarr trailers): the moment the library
# changes, the key changes and this is bypassed. This TTL is only a backstop for the rare change the
# signature can't see (a 1-for-1 swap that doesn't bump updatedAt); 7 days matches the TMDB/Trakt
# caches — a 1-for-1 swap that never bumps updatedAt is rare enough that a fortnight-scale backstop
# still self-heals it, and the signature catches every real change immediately regardless.
INDEX_CACHE_TTL_S = 7 * 24 * 3600


def index_cache_key(section_key: object, signature: str) -> str:
    """The cross-run cache key of one library's index at one change signature."""
    # v3 key: the payload regained an envelope, this time to carry the genre tally beside the index.
    # A new prefix makes any older entry a clean miss (re-scan) rather than a parse crash — the same
    # move v2 made when it dropped the original {"index", "episodes"} envelope.
    return f"index3:{section_key}:{signature}"


def encode_index_entry(index: dict[int, int], genres: Mapping[str, int], *, tallied: bool) -> str:
    """The cached payload for one library: its index, and the genre tally taken from the same listing.

    ``tallied`` records whether a tally was TAKEN, which is not the same as whether it found anything.
    """
    return json.dumps({"index": {str(k): v for k, v in index.items()}, "genres": dict(genres), "tallied": tallied})


def decode_index_entry(raw: str) -> tuple[dict[int, int], dict[str, int], bool]:
    """``(index, genres, tallied)`` from `encode_index_entry`'s payload (JSON keys are strings)."""
    payload = json.loads(raw)
    return {int(k): v for k, v in payload["index"].items()}, payload.get("genres", {}), bool(payload.get("tallied"))


def _library_index(
    ctx: EngineContext, section, genre_counts: Counter[str] | None = None, table: LibraryTable | None = None
) -> dict[int, int]:
    """This section's ``tmdb_id -> ratingKey`` index — from the cross-run cache when unchanged.

    Keyed on the section + a change signature (item count + last-updated + Agregarr trailers, one small PMS
    read per section per run, `PlexClient.section_signature`); a signature change
    (a title added/removed/edited) misses and re-scans. JSON object keys are strings, so tmdb ids
    round-trip through ``str()``/``int()``. A missing signature or NullCache just always re-scans.

    ``genre_counts``, when given, is also filled with this section's genre tally. It has to ride the
    CACHE as well as the scan: genres come free from the listing, but only when the listing is
    actually fetched, and a cache hit fetches nothing — so a cached section would otherwise
    contribute an empty tally and silently skew the baseline toward whichever libraries happened to
    miss.

    ``table``, when given and out of date for this section, is rebuilt from the listing read here, or from
    one listing of its own when the index came from the cache.
    """
    signature = ctx.plex.section_signature(section)
    # The library table is built from the same listing as the index, so a library is never listed twice.
    stale_table = table if table is not None and reader.is_stale(table, section.key, signature) else None
    cache_key = index_cache_key(section.key, signature) if signature else None
    if cache_key and (cached := ctx.index_cache.get(cache_key)):
        cached_index, cached_genres, tallied = decode_index_entry(cached)
        # A run with the dial OFF writes no tally under this same key. Serving that to a later run
        # with the dial ON is worse than useless: with every section cached the tally is empty and the
        # dial silently does nothing, and with only SOME sections re-scanned the baseline becomes
        # whichever libraries happened to miss — so movie candidates get scored against a TV-only
        # population and are demoted on arithmetic derived from the wrong library.
        #
        # Gated on `tallied`, which records that a tally was TAKEN — not on the tally being non-empty.
        # Those differ for a real library whose items simply carry no <Genre> children (or whose
        # `.genres` raises per item, which `build_library_index` suppresses): a full index and an
        # empty tally. Inferring from emptiness would make such a section miss on every single run,
        # for ever — a complete `section.all()` walk per run, which is exactly the "thousands of PMS
        # reads" `build_indexes` avoids. Entries written before this key existed carry no `tallied`,
        # so they miss once and self-heal.
        if genre_counts is None or tallied:
            if genre_counts is not None:
                genre_counts.update(cached_genres)
            emit(ctx, section.title, "indexed (cached)", {"items": len(cached_index)})
            if stale_table:
                reader.refresh_section(stale_table, ctx.plex, section, signature)
            return cached_index
    emit(ctx, section.title, "indexing", {})
    section_genres: Counter[str] = Counter()
    # Only ask for the tally when someone wants it. Passing `genre_counts=` unconditionally would
    # make the call signature-sensitive for every caller and stub, for a value nobody reads when the
    # dial is off — an owner who never enables this makes exactly the call they always did.
    listing: list = []
    wanted: dict = {"listing": listing} if stale_table else {}
    since = stale_table.revision() if stale_table else None
    if genre_counts is None:
        index = ctx.plex.build_library_index(section, **wanted)
    else:
        index = ctx.plex.build_library_index(section, genre_counts=section_genres, **wanted)
        genre_counts.update(section_genres)
    if stale_table:
        reader.refresh_section(stale_table, ctx.plex, section, signature, listing=listing, since=since)
    if cache_key:
        ctx.index_cache.set(
            cache_key,
            encode_index_entry(index, section_genres, tallied=genre_counts is not None),
            INDEX_CACHE_TTL_S,
        )
    emit(ctx, section.title, "indexed", {"items": len(index)})
    return index


def _use_indexes(ctx: EngineContext, indexed: list[tuple]) -> tuple[dict[int, int], dict[MediaType, dict[int, int]]]:
    """The seed and library indexes made of each section's own, which becomes ``ctx.section_index``."""
    seed_index: dict[int, int] = {}
    library_index: dict[MediaType, dict[int, int]] = {MediaType.MOVIE: {}, MediaType.SHOW: {}}
    for section, index in indexed:
        seed_index.update({rating_key: tmdb_id for tmdb_id, rating_key in index.items()})
        # Every library of a deliverable type is both a recommendation source (union) and a possible
        # delivery target (its own per-section index) — a row picks which ones under library_keys.
        library_index[section_kind(section)].update(index)
    ctx.section_index = {str(section.key): index for section, index in indexed}
    return seed_index, library_index


def film_indexes_from_table(
    ctx: EngineContext, sections: list
) -> tuple[dict[int, int], dict[MediaType, dict[int, int]]] | None:
    """`build_indexes` for a preview of films, from the library table as it last was. Reads nothing from Plex.

    Listing a big library takes half a minute, and it is due again whenever one title in it changes. A preview can do
    without the last few titles; the run that follows reads the library itself.

    Returns:
        The two indexes, or None when the table lacks one of ``sections``.
    """
    table = ctx.library_table
    if table is None or not sections or {str(section.key) for section in sections} - table.section_keys():
        return None
    indexed = []
    for section in sections:
        rows = table.search(
            media=MediaType.MOVIE, section_keys=[str(section.key)], limit=table.count_media(MediaType.MOVIE)
        )
        indexed.append((section, {row.tmdb_id: row.rating_key for row in rows}))
        if ctx.config.genre_avoidance > 0:
            ctx.library_genre_counts[MediaType.MOVIE].update(table.genre_counts(section.key))
    ctx.delivery_sections = list(sections)
    return _use_indexes(ctx, indexed)


def _tidy_library_table(ctx: EngineContext, sections: list, indexed: set[str]) -> None:
    """Keep the rest of the library table true: libraries no row targets that it already holds, and gone ones.

    Never raises: the table is a copy, and a run does not depend on it.
    """
    table = ctx.library_table
    if table is None:
        return
    try:
        sections = content_sections(sections)
        held = table.section_keys() - indexed
        reader.refresh_library(table, ctx.plex, [s for s in sections if str(s.key) in held])
        table.drop_sections({str(section.key) for section in sections})
    except Exception as e:
        logger.warning("library table: could not tidy it ({}: {})", type(e).__name__, e)


def build_indexes(
    ctx: EngineContext, users: list[UserProfile], sections: list
) -> tuple[dict[int, int], dict[MediaType, dict[int, int]]]:
    """Build the library indexes a run reads from.

    Three indexes, because they answer different questions.

    Only the libraries the rows actually TARGET are read (their media type + ``library_keys``), so a
    library no row uses — a Sports library, a music library mis-typed as a show — is never scanned or
    shown in the activity log. The privacy sweep walks EVERY library independently (it deletes leaking
    rows regardless of targeting), so narrowing here never weakens hiding.

    `seed_index` (ratingKey -> tmdb_id, across every TARGETED library) turns what a user WATCHED into a
    TMDB id, and people watch films in "4K Movies" too. It is keyed by ratingKey, not by tmdb_id,
    because that is the direction it is READ in: the same film in two movie libraries is ONE tmdb id
    and TWO ratingKeys, so a tmdb-keyed index would keep only the last library scanned — and every
    watch in the other library would resolve to nothing, leaving that user seedless with an empty row
    and a run that still reported success. A watch in a library no row targets simply doesn't seed
    (nothing could be recommended from it anyway).

    `library_index` (per media type) decides what may be RECOMMENDED: a title is deliverable if it
    lives in ANY library of its type, since a row can target any of them. A pick in no delivery
    library could never be shown to anyone.

    `ctx.section_index` (per section key) decides WHERE a pick can go: a Plex collection lives in one
    library and can only hold that library's items (its ratingKeys), so delivering a row into a
    specific library needs that library's ratingKey for each pick.
    """
    # Read only the libraries some row targets (media type + library_keys). Retired rows are included
    # so a disabled row is still curated/indexed where it lives; the mute/retire CLEANUP scans every
    # library independently (row_delivery.remove_muted_and_retired), and the leak sweep covers everything else
    # independently too. A library no row uses (e.g. a Sports library) is skipped entirely.
    #
    # The EFFECTIVE specs — per_person_rows() synthesizes the legacy default row when rows aren't
    # managed, so an unconfigured run still reads every library (it targets them all).
    wanted_keys = {
        str(section.key)
        for spec in (*ctx.config.per_person_rows(), *ctx.config.shared_rows(), *ctx.config.retired_rows)
        for section in target_sections(sections, spec)
    }
    # WHICH libraries rows live in, and WHETHER to walk their contents, are two different questions.
    # One list for both would leave a run with no users — `engine_run(ctx, [])`, i.e. every
    # `privacy.sync` — with `delivery_sections = []`, and the shelf-ordering phase would iterate nothing
    # at all: even with the right rows to move, there would be no libraries to move them in, so a job
    # could never repair a large server's shelf.
    # Naming the sections is pure in-memory filtering of a list we already hold; it is the INDEXING
    # below that costs thousands of PMS reads, and that is what stays gated on there being users.
    ctx.delivery_sections = [section for section in sections if str(section.key) in wanted_keys]
    # Only when there is someone to recommend to. The indexes are read only inside run_user, so with
    # no users they are thousands of PMS reads thrown away, in front of the sweep, on the one path (a
    # closed gate) where the sweep and merge are the entire point.
    index_sections = content_sections(ctx.delivery_sections) if users else []
    # Only tally genres when something will actually read them. An owner who has never turned
    # genre avoidance on pays nothing — not even the dict churn.
    want_genres = ctx.config.genre_avoidance > 0
    indexed = []
    for section in index_sections:
        genres: Counter[str] | None = Counter() if want_genres else None
        indexed.append((section, _library_index(ctx, section, genres, ctx.library_table)))
        if want_genres:
            # The table first: a listing names two genres of each title (`pms_listing_first_tags.json`), while a
            # person's watched titles are counted with all of theirs.
            whole = ctx.library_table.genre_counts(section.key) if ctx.library_table else None
            ctx.library_genre_counts[section_kind(section)].update(whole or genres)
    seed_index, library_index = _use_indexes(ctx, indexed)
    if users:
        _tidy_library_table(ctx, sections, {str(section.key) for section in index_sections})
    return seed_index, library_index
