"""Placing promoted rows on the recommended shelf, in the order and at the anchors the rows ask for."""

from __future__ import annotations

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_shelf import TOP, ShelfWriteError
from shortlist.engine.context import EngineContext
from shortlist.engine.models import (
    HubAnchor,
    RowSpec,
    RunReport,
    ShelfChanged,
    ShelfRecord,
)
from shortlist.engine.row_targets import target_sections


def live_delivered_keys(ctx: EngineContext, report: RunReport) -> dict[tuple[str, str, str], int]:
    """The delivery ledger with THIS run's own deliveries laid over the top.

    ``(user_slug, row_slug, library_key) -> ratingKey``. ``ctx.delivered_keys`` is a SNAPSHOT taken
    when the context was built — before this run delivered anything — so a row created tonight (a
    first delivery, or a repair that recreates one: wrong type, or refusing every add) has a ratingKey
    the snapshot cannot know. The overlay replays the adapter's ledger write in ITS order: forget what
    the run removed, then record what it delivered. Recording alone is not the same write — Plex
    ratingKeys are rowids and get reused, so an id freed by an in-run removal can be handed to a
    collection created later in the same run, and keeping the dead entry claims one collection for two
    rows.

    Shared rows come through here too: their report is filed under `shared_<row slug>`, the same
    string the ledger's `user_slug` holds for them, so the overlay replaces rather than duplicates.

    A dry run carries ``rating_key: 0`` and contributes nothing, which is right — it created no
    collection.
    """
    keys: dict[tuple[str, str, str], int] = dict(ctx.delivered_keys)
    for user in report.users:
        for entry in user.removed_deliveries or []:
            keys.pop((user.slug, entry.get("row_slug") or "", str(entry.get("library_key") or "")), None)
    for user in report.users:
        for entry in user.breakdown or []:
            rating_key = int(entry.get("rating_key") or 0)
            row_slug, library_key = entry.get("row_slug") or "", str(entry.get("library_key") or "")
            if rating_key and row_slug and library_key:
                keys[(user.slug, row_slug, library_key)] = rating_key
    return keys


def _row_keys_by_slug(ctx: EngineContext, report: RunReport, section_key: str) -> dict[str, set[int]]:
    """row slug -> the Plex ratingKeys that row's collections have in this library: the DURABLE
    delivery ledger, with THIS run's own deliveries laid over the top.

    The ledger is the base, not this run's report, on purpose: a run with no users (`engine_run(ctx, [])`,
    every `privacy.sync`) delivered nothing, and still has a shelf to order. Past runs wrote the ledger,
    so it answers for them too.

    The overlay of this run's own deliveries, and why it replays both the forget and the record steps
    in that order, lives in `live_delivered_keys` — this function is only about grouping the result
    per library.
    """
    keys = live_delivered_keys(ctx, report)
    out: dict[str, set[int]] = {}
    for (_user_slug, row_slug, key), rating_key in keys.items():
        if key == section_key and rating_key:
            out.setdefault(row_slug, set()).add(rating_key)
    return out


def order_phase(ctx: EngineContext, report: RunReport) -> None:
    """Place each library's Shortlist rows in its Recommended shelf, per that row's own placement.

    Each row carries its placement per library (``RowSpec.hub_anchors``); a row with none configured
    defaults to the top. There is no global per-library default any more — it was a second source of
    truth for the same decision, and it disagreed with the screen that set it: "Wherever Plex puts
    them" wrote no entry, and no entry anywhere meant "top of the shelf", while the moment one
    library WAS configured every other one silently meant "leave alone".
    """
    if not ctx.config.manage_shelf_order:
        # The owner turned shelf ordering off (a co-managing tool like agregarr/Kometa owns the order),
        # so leave the Recommended shelf exactly as it is — deliver + hide + promote still ran above.
        logger.debug("shelf ordering is off — leaving the Recommended shelf order to Plex / a co-managing tool")
        return
    _apply_shelf_anchors(ctx, report)


def _anchor_of(entry: HubAnchor) -> tuple[str, str]:
    """The ``(anchor_row, anchor_title)`` this entry is placed against, at most one of them set, by
    `HubAnchor`'s precedence: ``to_top`` ignores both, and ``anchor_row`` wins over ``anchor_title``."""
    if entry.to_top:
        return "", ""
    if entry.anchor_row:
        return entry.anchor_row, ""
    return "", entry.anchor_title


def _shelf_sequence(
    rows_here: list[RowSpec],
    key: str,
    keys_by_slug: dict[str, set[int]],
    section_title: str,
    names: dict[str, str],
    report: RunReport,
) -> list[tuple[str, object]]:
    """The wanted arrangement of this library's shelf, top first, as ``place_rows`` takes it.

    Two entries per row: a POSITION marker — ``("anchor", title)``, ``("anchor_before", title)`` or
    ``("top", "")`` — followed by that row's block, ``("rows", ratingKeys)``. A row's collections are a
    SET: one per person, nobody sees anyone else's, so their order among themselves is not a thing to
    maintain.

    It is one sequence, not a series of ``move(after=…)`` calls: an anchored move halves the float gap
    between two hubs, so a shelf dies after ~50 of them. ``place_rows`` builds the whole shelf from the
    bottom instead.
    """
    placements: dict[str, HubAnchor] = {}
    for spec in rows_here:
        # NO entry means the shipped default: on, at the top. Not "leave it alone" — Plex appends a
        # new hub at the BOTTOM, so a new row nothing positions starts out of sight. Opting out is
        # `enabled=False`, which the owner sets deliberately per row.
        #
        entry = spec.hub_anchors.get(key) or HubAnchor(to_top=True)
        if not entry.enabled:
            continue
        if not keys_by_slug.get(spec.slug):
            if spec.dormant:
                continue  # out of season: it has nothing here by design
            # Nothing delivered for this row here yet. Said out loud and recorded, because an
            # unplaced row does not stay put — Plex appends new hubs at the bottom.
            logger.info(
                "hub order: row '{}' has nothing recorded in {} yet, so it is not placed this run",
                spec.slug,
                section_title,
            )
            report.hub_orderings.append(
                ShelfRecord(
                    library=section_title,
                    repositioned=0,
                    placed=False,
                    row=names.get(spec.slug, spec.slug),
                    reason="row not in the delivery ledger, so it was not placed this run",
                    # Expected for a row nobody qualifies for yet, so it is recorded without a warning.
                    nothing_built=True,
                )
            )
            continue
        placements[spec.slug] = entry

    if not placements:
        return []

    # Row order: a row placed relative to ANOTHER row follows (or precedes) it; everything else keeps
    # the owner's own row order. A cycle is impossible to honour, so it is reported and the rows fall
    # back to declaration order rather than being dropped — an unplaced row sinks to the bottom.
    declared = [spec.slug for spec in rows_here if spec.slug in placements]

    def follows(slug: str, ancestor: str) -> bool:
        """Whether ``slug`` is somewhere in ``ancestor``'s chain of followers.

        The sibling scan below needs the whole SUBTREE, not the direct children: with two rows
        following one row and one of them carrying a follower of its own, scanning past direct
        children only inserted the second sibling INSIDE the first one's subtree, breaking that
        deeper row's "right after <row>" silently.
        """
        seen: set[str] = set()
        current = target_of(slug)
        while current and current not in seen:
            if current == ancestor:
                return True
            seen.add(current)
            current = target_of(current)
        return False

    def target_of(slug: str) -> str:
        """The row this one is placed against, or "" — a row naming ITSELF included.

        The editor refuses self-reference for the row being saved but deliberately tolerates one
        further down a chain it did not create, so it reaches here and must not be followed.
        """
        target, _title = _anchor_of(placements[slug])
        return target if target and target != slug and target in placements else ""

    # Built by INSERTION, not by settling a fixpoint. A row is placed next to its target's group as
    # soon as that target has a place, so "after X" is expressed by construction — immediately so,
    # unless two rows name the same target, which no single arrangement can satisfy for both; they
    # then sit together on the named side in the owner's row order. Asking
    # for it as an index could not express two rows following one target — that is unsatisfiable for
    # two distinct positions, so the loop oscillated, burned its passes, and reported the owner's
    # perfectly legal config as a placement cycle before dropping both followers ABOVE their target.
    order: list[str] = []
    pending = list(declared)
    while pending:
        progress = False
        for slug in list(pending):
            target = target_of(slug)
            if not target:
                order.append(slug)  # a landmark of its own, or none — keeps the owner's row order
            elif target in order:
                at = order.index(target)
                if placements[slug].before:
                    # Immediately above the target — which is the target's own index, so an earlier
                    # sibling that also sits above it stays above this one, in the owner's row order.
                    order.insert(at, slug)
                else:
                    at += 1
                    # Below the target, and below everything already following it — its whole
                    # subtree, so several rows sharing one target keep the order the Rows page has
                    # them in without either of them landing inside the other's chain.
                    while at < len(order) and follows(order[at], target) and not placements[order[at]].before:
                        at += 1
                    order.insert(at, slug)
            else:
                continue  # its target has no place yet — settle that first
            pending.remove(slug)
            progress = True
        if not progress:
            # Nothing left can be resolved, so the remainder point at each other. A cycle cannot be
            # honoured; dropping the rows would let them sink to the bottom, so they take the owner's
            # row order — recorded, not just logged, because a setting doing nothing has to be
            # answerable from the UI (plex-safety rule 10).
            logger.warning(
                "hub order: the row placements in {} refer to each other in a loop — using your row order instead",
                section_title,
            )
            report.hub_orderings.append(
                ShelfRecord(
                    library=section_title,
                    repositioned=0,
                    placed=False,
                    row=", ".join(names.get(slug, slug) for slug in pending),
                    reason="these rows are placed relative to each other in a loop. Put them in row order instead",
                )
            )
            order.extend(pending)
            pending = []

    def marker_for(slug: str) -> tuple[str, str]:
        """This row's POSITION marker: its own landmark, or the one at the head of its chain.

        A row placed relative to ANOTHER row names no landmark itself, so it has to adopt whatever
        the chain it belongs to ends at. `order` above has already put chain members next to each
        other in the right sequence, and `place_rows` accumulates repeated markers for one anchor in
        sequence order, so repeating the head's marker realises the whole chain.

        Every block gets its own marker: a block without one would take whatever position the block
        before it had.

        A chain that leads nowhere Shortlist places — the head is on Top, or names a row whose own
        placement is off, or one with nothing in this library yet — means the top of the shelf, in
        your row order. NOT "left alone": Plex appends new hubs at the bottom.
        """
        seen: set[str] = set()
        current = slug
        while current not in seen:
            seen.add(current)
            entry = placements[current]
            target, title = _anchor_of(entry)
            if title:
                return ("anchor_before" if entry.before else "anchor", title)
            if not target or target == current or target not in placements:
                break
            current = target
        return (TOP, "")

    # One POSITION marker per block, always, and never de-duplicated. `place_rows` accumulates
    # repeats of the same anchor correctly, whereas dropping a repeated marker made that block
    # inherit whatever position the block before it had.
    sequence: list[tuple[str, object]] = []
    for slug in order:
        sequence.append(marker_for(slug))
        sequence.append(("rows", keys_by_slug[slug]))
    return sequence


def _apply_shelf_anchors(ctx: EngineContext, report: RunReport) -> None:
    """Put each library's Recommended shelf into the arrangement the owner configured."""
    names = {spec.slug: (spec.name_template or ctx.config.row_name_template or spec.slug) for spec in ctx.config.rows}
    for section in ctx.delivery_sections:
        recorded = len(report.hub_orderings)
        _order_library(ctx, report, section, names)
        # Per library, so a run that dies on a later one keeps the record of the shelves already moved.
        for record in report.hub_orderings[recorded:]:
            ctx.on_write(ShelfChanged(record))


def _order_library(ctx: EngineContext, report: RunReport, section, names: dict[str, str]) -> None:
    """Order one library's shelf, adding what happened to ``report.hub_orderings``."""
    key = str(section.key)
    rows_here = [spec for spec in ctx.config.rows if target_sections([section], spec)]
    if not rows_here:
        return
    keys_by_slug = _row_keys_by_slug(ctx, report, key)
    sequence = _shelf_sequence(rows_here, key, keys_by_slug, section.title, names, report)
    if not sequence:
        logger.debug("hub order: nothing to place in {} — leaving its shelf alone", section.title)
        return
    _apply_placement(ctx, report, section, sequence)


def _apply_placement(ctx: EngineContext, report: RunReport, section, sequence: list[tuple[str, object]]) -> None:
    """One best-effort placement call plus its audit.

    A shelf reorder is cosmetic and privacy-neutral — the hubs are already promoted and already
    covered by the share-filter excludes, and the only Plex call made here changes a position — so a
    failure never fails the run; the next run re-applies it.
    """
    try:
        with ctx.write_lock:
            result = ctx.plex.place_rows(
                section,
                sequence=sequence,
                dry_run=ctx.config.dry_run,
            )
        # One record per anchor we could not use, naming it. `place_rows` refuses only the rows
        # pointed at that anchor and places the rest, so several can be refused in one pass and the
        # owner needs to know WHICH of their settings is doing nothing — the single joined `anchor`
        # string could not say.
        for title in result.refused:
            report.hub_orderings.append(
                ShelfRecord(
                    library=section.title, repositioned=0, placed=False, anchor=title, reason="anchor not found"
                )
            )
        # Then the pass itself, gated on WORK rather than on our titles: a bottom-build moves the
        # backbone too, and when our only row here is already the shelf's last hub the move loop skips
        # it — so `moved` comes back empty while real hub moves went to Plex. Gating on `moved` left
        # those unaudited, including the `verified: False` shape this whole change exists to fix
        # (plex-safety rule 10). Both facts can hold at once — hubs moved AND a placement refused —
        # so this runs alongside the loop above rather than instead of it.
        if not result.skipped and (result.moved or result.repositioned):
            report.hub_orderings.append(result.record(section.title))
    except Exception as e:
        cause, moves = (e.__cause__ or e, e.repositioned) if isinstance(e, ShelfWriteError) else (e, None)
        logger.warning("{}: hub ordering failed ({}) — left Plex's order", section.title, describe_error(cause))
        # A raise can land MID-SEQUENCE: some hubs moved, the rest not. Recorded, because the events
        # feed otherwise says the run touched no shelf at all (plex-safety rule 10).
        report.hub_orderings.append(
            ShelfRecord(
                library=section.title,
                repositioned=moves,
                placed=False,
                reason=f"the shelf write failed part-way ({type(cause).__name__}), so the order is left as Plex has it",
            )
        )
