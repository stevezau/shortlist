"""Build a row from a ranked candidate pool — the one path every run uses, with no LLM in it.

The AI providers are used only to FIND titles (web search). Everything after that is code: ranking
(``ranking.score``/``pre_rank``), spreading picks across tastes (``ranking.diversify_by_seed``), and
the per-pick "why" line. This module is where the pool becomes the final, ordered list of Picks.

Reasons are templates built from data the pool already carries (the seeding title + its genres).
They're shown only on the owner's dashboard and run report — never written to Plex — so a plain,
honest template is all they need to be; there is nothing an LLM could add here worth a token.
"""

from __future__ import annotations

import re
from collections.abc import Callable

from shortlist.engine.models import Candidate, Pick, Seed, TitleKey
from shortlist.engine.picking import ranking

# Why a seedless pick is here, by the source that produced it. A seedless candidate has no "because
# you watched X" to point at, but the reason must still be TRUE to its source — a blanket
# "Popular in your library" would be wrong for all three (web picks aren't from the library at all) and
# contradict the provenance line shown right beneath it. The web line does not say "AI" either:
# with Exa the source runs with no AI provider at all, so claiming one on the row was untrue.
_SEEDLESS_REASON = {
    # No genre claim: a season candidate is admitted on season FIT (weighted 0.5-1.0 in
    # `candidates.py`), which lets in titles sharing no genre with anything they watch, and a failed
    # genre lookup left the claim empty for the whole row.
    "season": "Right for the season",
    # Only a placeholder: a theme pick's line names the theme, which `theme_reason` knows and this table does not.
    "theme": "Fits the theme",
    "llm_web": "Found by web search",
    "tmdb_discover": "In genres you watch a lot",
}
# Explicit precedence for a candidate whose sources include MORE THAN ONE of the above (e.g. found by
# both llm_web and tmdb_discover) — a plain `.items()` walk would pick whichever happened to be
# inserted first in the dict literal, silently coupling the reason shown to the user to source order.
# `season` before the search sources: on a seasonal row, being right for the season is why a title is there.
_SEEDLESS_SOURCE_PRECEDENCE = ("season", "theme", "llm_web", "tmdb_discover")
_SEEDLESS_REASON_DEFAULT = "Similar to what you watch"


def reason_for(candidate: Candidate) -> str:
    """A one-line "why you're seeing this" built from the candidate's own data.

    Names the seeding title and the genres it shares with it ("Because you watched Dune: more science fiction
    and adventure"), falls back to the bare seed title, and — for a seedless pick (discover / web /
    season) — to a per-source line that matches how it was actually found.

    "Watched", never "liked": a seed is a title from their history, weighted by recency alone. Ratings only
    ever REMOVE a seed (`history.disliked_seed_keys`) — nothing in the engine marks a title as liked, so claiming
    it would be a guess dressed up as a fact.
    """
    seed = candidate.top_seed
    if not seed:
        for source in _SEEDLESS_SOURCE_PRECEDENCE:
            if source in candidate.sources:
                return _SEEDLESS_REASON[source]
        return _SEEDLESS_REASON_DEFAULT
    genres = _genres_to_name(candidate, seed)
    base = f"Because you watched {seed.title}"
    if genres:
        base = f"{base}: more {genres}"
    causes = _extra_causes(candidate)
    while causes:
        sentence = base + ("; " if genres else ": ") + ", and ".join(causes)
        if len(sentence) <= _REASON_MAX_CHARS:
            return sentence
        causes.pop()
    return base


def _genres_to_name(candidate: Candidate, seed: Seed) -> str:
    """The genres the reason may claim ``candidate`` shares with ``seed``, or "" when it may claim none.

    `candidates.mark_shared_genres` records them for everything a gather returns. A candidate with no record
    was never compared, so nothing is claimed for it.
    """
    compared = [a for a in candidate.attributions if a.signal == "genre"]
    return next((a.detail for a in compared if a.seed_tmdb_id == seed.tmdb_id), "")


#: A theme pick's whole line, AI sentence included, is cut to this.
THEME_REASON_MAX_CHARS = 160
#: Below this an AI sentence cut to fit is a few words and an ellipsis, so the hook goes alone.
_MIN_AI_LINE_CHARS = 20
_MARKUP = re.compile(r"[*_`#\[\]{}<>|~\\]")


def sanitise_ai_reason(text: str) -> str:
    """An AI-written sentence made safe to show: no markdown, no ``{placeholders}``, one line.

    The text is model output, so it is never trusted to be plain; a stray ``{top_seed}`` must not be mistaken
    for a placeholder further on, and a newline must not break the row's line.
    """
    return " ".join(_MARKUP.sub(" ", text).split())


def theme_reason(candidate: Candidate | None, theme_name: str, ai_reason: str | None, *, named: bool = True) -> str:
    """Why a theme pick is here: the theme it fits and, when it has one, the AI's line before the hook.

    A title the theme did not name (a tag or genre match filling the row) only shares its genres, so it never
    claims to fit the theme by name (``named=False``).

    ``{ai_reason} · {personal hook}``, at most 160 characters. The hook is what makes it theirs, so it is
    the AI sentence that gives way; the hook is cut only when it is over the limit by itself.
    """
    seed = candidate.top_seed if candidate else None
    fits = f"Fits {theme_name}" if named else "Shares its genres"
    # No watched-genre claim, as for a season: a theme title is admitted on theme fit and may share no genre
    # with anything they watched.
    hook = _cut(f"{fits}, like {seed.title}, which you watched" if seed else fits, THEME_REASON_MAX_CHARS)
    line = sanitise_ai_reason(ai_reason) if ai_reason else ""
    separator = " \u00b7 "
    room = THEME_REASON_MAX_CHARS - len(separator) - len(hook)
    if not line or (len(line) > room and room < _MIN_AI_LINE_CHARS):
        return hook
    return f"{_cut(line, room)}{separator}{hook}"


def _cut(text: str, limit: int) -> str:
    """``text`` in at most ``limit`` characters, ending in an ellipsis when some of it was left off."""
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


#: Beyond this the line stops being an explanation and becomes a list.
_MAX_EXTRA_CAUSES = 2
#: Longest whole reason that may name a franchise or a cast. Past it the last cause named is left off, never cut
#: mid-word, because a long line buries the part that mattered.
_REASON_MAX_CHARS = 180


def _extra_causes(candidate: Candidate) -> list[str]:
    """The signals BEYOND the plain seed match to name, the most telling first; usually none.

    Only franchise and cast: "similarity" is what the sentence already said, and repeating it as
    "…and is similar to Dune" would pad every reason on the server for no information.
    """
    extras: list[str] = []
    for attribution in candidate.attributions:
        if attribution.signal == "franchise":
            name = attribution.detail or "the same series"
            extras.append(f"also part of {name}")
        elif attribution.signal == "cast" and attribution.detail:
            extras.append(f"shares {attribution.detail} with {attribution.seed_title}")
        if len(extras) == _MAX_EXTRA_CAUSES:
            break
    return extras


def partition(
    candidates: list[Candidate], leads: Callable[[Candidate], bool]
) -> tuple[list[Candidate], list[Candidate]]:
    """The candidates ``leads`` is true for, and the rest, each still best first."""
    return [c for c in candidates if leads(c)], [c for c in candidates if not leads(c)]


def build_picks(
    candidates: list[Candidate],
    k: int,
    *,
    theme_name: str | None = None,
    theme_reasons: dict[TitleKey, str] | None = None,
    theme_named: frozenset[TitleKey] = frozenset(),
    seeded_first: bool = False,
) -> list[Pick]:
    """The top ``k`` picks for a row: spread across the tastes that seeded them, each with a reason.

    ``candidates`` is the already-ranked pool (``ranking.pre_rank`` output — best first). In the final
    selection, ``diversify_by_seed`` keeps one
    heavily-watched title from swallowing the whole row, and the top-scoring pick still leads.

    ``theme_name`` is an AI row's theme: a candidate the ``theme`` source found gets the theme's reason,
    with ``theme_reasons``'s AI line for it when there is one.

    ``theme_named`` is the titles the theme's AI or owner named: they fill the row first, and the rest of the
    pool only tops up what they leave short. Each group keeps its own best-first, seed-spread order.

    ``seeded_first`` does the same for a row named after a watch, unless ``theme_named`` is given: what was
    found through one of the row's watches fills it, and titles found only by genre top it up. Without it those
    titles are one more queue in the spread, which beside a single watch is every other slot of a row called
    "Because you watched X".
    """
    theme_reasons = theme_reasons or {}
    chosen: list[Candidate] = []
    if k > 0 and (theme_named or seeded_first):
        leads, rest = partition(candidates, lambda c: c.key in theme_named if theme_named else bool(c.seeds))
        chosen = ranking.diversify_by_seed(leads, k)
        if len(chosen) < k:
            chosen = [*chosen, *ranking.diversify_by_seed(rest, k - len(chosen))]
    elif k > 0:
        chosen = ranking.diversify_by_seed(candidates, k)
    picks: list[Pick] = []
    for c in chosen:
        # The seed that NAMES the row, never one only the AI web search credited (#152): a name and the
        # decision to rebuild it follow the similarity sources, as they did before that credit.
        seed = c.naming_seed
        reason = c.reason
        if not reason and theme_name and "theme" in c.sources:
            reason = theme_reason(c, theme_name, theme_reasons.get(c.key), named=c.key in theme_named)
        picks.append(
            Pick(
                tmdb_id=c.tmdb_id,
                rating_key=c.rating_key or 0,
                title=c.title,
                rank=len(picks) + 1,
                reason=reason or reason_for(c),
                media_type=c.media_type,
                seed_tmdb_id=seed.tmdb_id if seed else None,
                seed_title=seed.title if seed else None,
                sources=sorted(c.sources | {"theme_named"} if c.key in theme_named else c.sources),
                affinity=c.affinity,
                rating=c.rating,
                year=c.year,
            )
        )
    return picks
