"""Candidate ranking, all of it.

Three rules:

1. Seed provenance scales a title's score, it never zeroes it: a candidate from a seedless source
   (tmdb_discover, llm_web) must not score 0 and sort below the worst seeded title on the list.
2. Rating is not similarity. `affinity` carries "how near the top of TMDB's list for THIS seed was it",
   which is the actual claim; on vote average alone a well-rated but unrelated show beats an obviously
   similar one.
3. Each source gets a fair SHARE of the pool (`pre_rank`), then each seed gets a fair share of the
   final row (`diversify_by_seed`). Ranking by score alone cannot do this: 30 seeds x TMDB
   suggestions is hundreds of seeded candidates, so a single global sort fills every slot with
   tmdb_similar however good the rest are, and the other sources — including the web searches we
   paid for — never reach the row at all.
"""

from __future__ import annotations

import math
from dataclasses import replace
from functools import partial

from shortlist.engine.models import Candidate, MediaType, TitleKey

_UNATTRIBUTED = "_unattributed"  # a hand-built candidate carrying no source tag

# Years of age that halve a title's ranking weight at full strength. 8 rather than something
# tighter so the slider has usable RANGE: at 8, 50% still means a clear lean (16 years to half) and
# 100% is aggressive without being a ban. A smaller constant would make everything above ~40% feel
# the same. Mirrored in web/src/lib/constants.ts (RECENCY_HALF_LIFE_YEARS) — the UI draws the same
# curve it advertises, and tests/unit/repo/test_web_constant_parity.py pins the two together.
RECENCY_HALF_LIFE_YEARS = 8.0

# The older side (#174, a negative `recency`) is a bounded boost, not a mirror of the decay above: mirrored
# at an 8-year half-life a 1990 film would score 22x. The ceiling matches FRANCHISE_BOOST_MAX and
# CAST_BOOST_MAX, so it shades the order like the other positive signals and never decides it.
# OLDER_BOOST_YEARS is the time constant, chosen by replay (#174, 2026-11-01): at full strength +11% at 10 years,
# +32% at 40, and no hit lost against neutral over 230 held-out discoveries (25 years lost 2, within noise).
OLDER_BOOST_MAX = 0.5
OLDER_BOOST_YEARS = 40.0


def recency_factor(year: int | None, year_now: int, recency: float) -> float:
    """Release-date weight for a title — what ``recency`` multiplies into its score.

    ``0.5 ** (age / RECENCY_HALF_LIFE_YEARS * recency)``: exponential decay whose half-life the
    slider stretches, so ``recency`` behaves like a strength dial rather than an on/off. It is a
    weight and never a filter — an old title is only ever asked to be a better match, never excluded.

    A NEGATIVE ``recency`` leans older (#174): ``1 + OLDER_BOOST_MAX * s * (1 - exp(-age / OLDER_BOOST_YEARS))``
    with ``s = -recency``, a boost that rises with age and never passes ``1 + OLDER_BOOST_MAX``.

    Three inputs mean "no opinion", and all three return exactly ``1.0`` rather than a penalty:
    ``recency == 0`` (age-blind — how ranking worked before this existed; the SERVER default is now
    0.5 for every install, and only the engine dataclass still defaults to 0), a title with
    no known ``year`` (TMDB serves plenty; the unrated-gets-5.0 prior sets the precedent that a
    missing signal is not a bad one), and ``year_now <= 0`` (a direct engine call with no
    ``run_day``, where treating everything as two millennia old would be worse than doing nothing).

    An undated title therefore ranks as though released THIS year, which is the best weight on
    offer — not the median the unrated prior gives. Deliberate: the alternative (charging it a
    half-life or two) invents an age from nothing and silently demotes a whole class of real
    candidates the moment an owner turns this up. Undated titles are a minority of any pool and they
    still have to win on rating, seed frequency and affinity like everything else; being spared a
    penalty is not the same as being promoted past a title that outscores them.

    Leaning OLDER the same 1.0 is the lowest factor rather than the best: an undated title is treated
    as brand-new on both sides, so it gets no age boost. Accepted, not overlooked (#174 release review,
    2026-11-01): none of the 92,598 candidates in the production replay lacked a year, and inventing an
    age to boost would be the same guess this docstring rejects for the newer side.

    Args:
        year: The title's release year (a show's first-air year), or None if unknown.
        year_now: The year the run belongs to, from ``EngineContext.run_day``. 0 disables.
        recency: -1.0 (full older lean) .. 0.0 (ignore age) .. 1.0 (full decay). Values past ±1.0 clamp.

    Returns:
        A multiplier in ``(0, 1]`` leaning newer, ``[1, 1 + OLDER_BOOST_MAX]`` leaning older.
    """
    if recency == 0 or year is None or year_now <= 0:
        return 1.0
    # Clamped at 0: an unreleased title (2027 in 2026) has negative age, and `0.5 ** negative` is
    # GREATER than 1 — it would outrank everything actually watchable tonight.
    age = max(0, year_now - year)
    if recency < 0:
        return 1 + OLDER_BOOST_MAX * min(-recency, 1.0) * (1 - math.exp(-age / OLDER_BOOST_YEARS))
    return 0.5 ** (age / RECENCY_HALF_LIFE_YEARS * min(recency, 1.0))


def new_from(year_now: int, recency: float) -> int | None:
    """The first release year a lean towards newer titles leaves at least half its score (`recency_factor`).

    Args:
        year_now: The year a title's age is counted from.
        recency: -1.0 (older) to 1.0 (newer).

    Returns:
        The year, or None without a lean towards newer titles or without ``year_now``.
    """
    if recency <= 0 or year_now <= 0:
        return None
    # The small addition keeps a whole number of years that floating point leaves just short.
    return year_now - math.floor(RECENCY_HALF_LIFE_YEARS / min(recency, 1.0) + 1e-9)


def lean_words(recency: float) -> str:
    """The lean on release date in words for an AI, in three strengths; "" when age doesn't count."""
    if not recency:
        return ""
    strength = abs(recency)
    lean = "Lean a little towards" if strength <= 0.33 else "Prefer" if strength <= 0.66 else "Strongly prefer"
    return f"{lean} {'newer' if recency > 0 else 'older'} titles"


#: The floor for ALL negative signals COMBINED — deliberately one number for the whole family, not
#: one per signal. Matches `candidates.genre_coherence`'s existing 0.5 for the same reason it chose
#: it: a dampener shades the ranking, it does not decide it.
NEGATIVE_MULTIPLIER_FLOOR = 0.5


def negative_multiplier(*log2_penalties: float) -> float:
    """Combine every negative signal into ONE floored multiplier.

    Each argument is a log2-domain adjustment <= 0, where 0 means "no opinion". They are summed in
    log space — the log-domain equivalent of multiplying the raw ratios — and the floor is applied
    ONCE, to the total.

    That ordering is the entire point. Three dampeners each floored at 0.25 and then multiplied give
    a 1.6% floor, not 25%: a limit nobody chose, emerging from how many signals happen to be stacked.
    Combining first means the floor is an explicit, auditable clamp instead.

    RULE for anything added later: a new negative signal is ANOTHER ARGUMENT to this function, never
    its own separately-floored multiplier beside it. Reintroducing the second floor reintroduces the
    bug, silently.
    """
    total = sum(min(0.0, penalty) for penalty in log2_penalties)
    return 2 ** max(total, math.log2(NEGATIVE_MULTIPLIER_FLOOR))


def score(
    candidate: Candidate,
    *,
    recency: float = 0.0,
    year_now: int = 0,
    genre_avoidance: float = 0.0,
    franchise: float = 0.0,
    cast: float = 0.0,
) -> float:
    """How promising a candidate is, before the picker selects from it.

    ``1 + seed_frequency`` (not ``seed_frequency``): "three of your seeds suggested this" is a real
    signal and should win ties, but a title nobody's history pointed at is not worthless — surfacing
    those is exactly what the "widen my taste" sources exist for.

    ``recency`` scales the result by release date (see ``recency_factor``); at its 0.0 default the
    factor is exactly 1.0, so this is the same arithmetic it has always been.

    ``genre_avoidance`` scales the genre penalty the same way, through ``negative_multiplier``. At its
    0.0 default the penalty argument is 0.0 and the multiplier is exactly 1.0, so every existing
    install scores bit-for-bit as before until someone turns the dial.
    """
    seed_weight = max((s.weight for s in candidate.seeds), default=0.0)
    rating = candidate.rating or 5.0  # unrated titles get a neutral prior, not zero
    base = (1 + candidate.seed_frequency) * rating * (1.0 + seed_weight) * candidate.affinity
    base *= negative_multiplier(candidate.genre_penalty * genre_avoidance)
    # Every new term is a BOUNDED multiplier that is exactly 1.0 at its 0.0 default, which is what
    # makes this composition backward-compatible by construction rather than by four separately
    # verified accidents.
    base *= franchise_factor(candidate.in_seed_franchise, franchise)
    base *= cast_factor(candidate.cast_overlap, cast)
    return base * recency_factor(candidate.year, year_now, recency)


#: Neither positive signal may out-rank a well-seeded, high-affinity title on its own. A full extra
#: seed match is already worth +100% through `seed_frequency`; "continues the same story" and "shares
#: a lead" are strong evidence, not that. One ceiling for both, so neither can quietly outgrow the
#: other.
FRANCHISE_BOOST_MAX = 0.5
CAST_BOOST_MAX = 0.5


def franchise_factor(in_seed_franchise: bool, strength: float) -> float:
    """Boost for a title that continues a story one of its seeds began. 1.0 when off or not a member."""
    if not in_seed_franchise:
        return 1.0
    return 1.0 + FRANCHISE_BOOST_MAX * max(0.0, min(1.0, strength))


def cast_factor(overlap: float, strength: float) -> float:
    """Boost proportional to IDF-discounted shared cast. 1.0 when off or nothing is shared."""
    return 1.0 + CAST_BOOST_MAX * max(0.0, min(1.0, strength)) * max(0.0, min(1.0, overlap))


def _sort_key(
    candidate: Candidate,
    *,
    recency: float,
    year_now: int,
    genre_avoidance: float,
    franchise: float,
    cast: float,
) -> tuple:
    return (
        -score(
            candidate,
            recency=recency,
            year_now=year_now,
            genre_avoidance=genre_avoidance,
            franchise=franchise,
            cast=cast,
        ),
        -candidate.rating,
        candidate.title,
    )


def cut_per_media_type(
    in_library: list[Candidate],
    kinds: list[MediaType],
    keep: int,
    *,
    recency: float,
    year_now: int,
    genre_avoidance: float = 0.0,
    franchise: float = 0.0,
    cast: float = 0.0,
    named: frozenset[TitleKey] = frozenset(),
) -> list[Candidate]:
    """The ``pre_rank`` cut taken separately for each media type, by the full ``score`` with every dial applied.

    Per media type because a `both` row whose pool skews one way must not truncate the other type away
    before its library's collection is ever built.

    The candidate GATHER is shared between rows (``RowPolicy.pool_key``) because it is the expensive
    part — TMDB, Trakt, Exa, the LLM. This cut is neither expensive nor shareable: it is a sort over a
    list already in memory, and two rows that disagree about release date need two different cuts. So the
    pool keeps caching the gather and only the cut runs again, which is what lets one person hold a
    "New & Notable" row at full strength beside a "Hidden Gems" row at zero without paying for a second
    gather.

    The dials are keyword-only, here and in ``pre_rank``: they are all plain numbers, so two passed in the
    wrong order would change everyone's ranking without raising anything.

    ``named`` is an AI row's named titles, as (media type, tmdb id): they are cut among themselves and
    lead the result, so the cap can never push a title the AI named out for one a tag merely found.
    """
    return [
        c
        for kind in kinds
        for group in (True, False)
        for c in pre_rank(
            [x for x in in_library if x.media_type is kind and (x.key in named) is group],
            keep,
            recency=recency,
            year_now=year_now,
            genre_avoidance=genre_avoidance,
            franchise=franchise,
            cast=cast,
        )
    ]


def pre_rank(
    candidates: list[Candidate],
    keep: int,
    *,
    recency: float = 0.0,
    year_now: int = 0,
    genre_avoidance: float = 0.0,
    franchise: float = 0.0,
    cast: float = 0.0,
) -> list[Candidate]:
    """Top `keep` candidates, giving every source a turn (best-first within each).

    Round-robin, not a global sort: each source offers its best remaining candidate in turn until
    `keep` is full. A source with few candidates runs out and the others take up the slack, so
    enabling a narrow source never costs you the breadth of a wide one — and a wide one can never
    shut a narrow one out.

    ``recency`` participates in the CUT, not just the order within it. Truncating on the base score
    and weighting afterwards would cap the setting's reach at whatever survived: on a library whose
    pool exceeds `keep` — the common case for a catalog-deep server, which is exactly who needs this
    — a newer title ranking below the cap could never be rescued however high the owner turned it.
    """
    # `genre_avoidance` participates in the CUT for the same reason `recency` does: weighting only
    # after truncation would cap the dial's reach at whatever happened to survive the base sort.
    by_score = partial(
        _sort_key,
        recency=recency,
        year_now=year_now,
        genre_avoidance=genre_avoidance,
        franchise=franchise,
        cast=cast,
    )
    ranked = sorted(candidates, key=by_score)
    if len(ranked) <= keep:
        return ranked

    queues: dict[str, list[Candidate]] = {}
    for candidate in ranked:  # already best-first, so each queue is too
        for source in candidate.sources or {_UNATTRIBUTED}:
            queues.setdefault(source, []).append(candidate)

    picked: list[Candidate] = []
    taken: set[tuple[int, object]] = set()
    while len(picked) < keep:
        progressed = False
        for source in sorted(queues):
            queue = queues[source]
            while queue:
                candidate = queue.pop(0)
                key = candidate.key
                if key in taken:
                    continue  # another source already offered this exact title
                taken.add(key)
                picked.append(candidate)
                progressed = True
                break
            if len(picked) >= keep:
                break
        if not progressed:  # every queue is exhausted
            break
    # Every dial again, as the cut used: `diversify_by_seed` builds the row from this order best-first, so
    # sorting on the base score here undid genre avoidance, franchise and cast for any pool over `keep`.
    return sorted(picked, key=by_score)


def diversify_by_seed(candidates: list[Candidate], keep: int) -> list[Candidate]:
    """Top `keep` candidates spread across the tastes that seeded them (best-first within each seed).

    This is the final row-selection step. `pre_rank` gives each *source* a fair share; this gives each
    *seed* one. Without it a single heavily-watched title
    dominates the row: a person with 30 Breaking Bad look-alikes and a handful of everything else got
    a row of nothing but Breaking Bad, and their other tastes dropped off entirely (measured: 2 of 4
    tastes survived to an 8-slot row; with this step, all 4 do). The single best-scoring title is
    always kept first, so diversifying never displaces the strongest pick.

    Input must already be best-first (``pre_rank`` output). Candidates sharing a ``top_seed`` queue
    together; seeds are visited in the order their best candidate appears, one taken per seed per pass
    until `keep` is full. Seedless candidates (discover / web / library) share one queue keyed ``None``.
    """
    if len(candidates) <= keep:
        return candidates

    queues: dict[int | None, list[Candidate]] = {}
    order: list[int | None] = []  # seeds in order of their strongest candidate's rank
    for candidate in candidates:  # already best-first, so each queue is too
        key = candidate.top_seed.tmdb_id if candidate.top_seed else None
        if key not in queues:
            queues[key] = []
            order.append(key)
        queues[key].append(candidate)

    picked: list[Candidate] = []
    while len(picked) < keep:
        progressed = False
        for key in order:
            queue = queues[key]
            if queue:
                picked.append(queue.pop(0))
                progressed = True
                if len(picked) >= keep:
                    break
        if not progressed:  # every queue is exhausted
            break
    return picked


#: What a title only the AI web search found scores, against one a similarity source measured (#152). Measured on 230
#: held-out discoveries (2026-10-11): full price cost 2-4 hits (Exa without AI: 17 -> 13); 0.7 kept them and still
#: roughly doubled the AI search's share of row titles.
WEB_ONLY_SCALE = 0.7


def discount_web_only(pool: list[Candidate]) -> list[Candidate]:
    """The pool with each credited title only the AI search found scored at `WEB_ONLY_SCALE` of its affinity.

    A title another source already scored keeps that score. The input is never mutated.
    """
    return [
        replace(c, affinity=c.affinity * WEB_ONLY_SCALE) if c.web_seeds and c.pre_web_affinity is None else c
        for c in pool
    ]
