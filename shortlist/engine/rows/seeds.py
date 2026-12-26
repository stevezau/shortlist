"""Which of a person's watches one row is built from: its seeds, what its AI web search is told of them and how
it splits across libraries. A run (``RowPolicy``) and the owner's history-mix preview share this."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import cached_property
from statistics import median

from shortlist.engine.clients.plex_pms import section_kind
from shortlist.engine.models import EngineConfig, MediaType, RowSpec, UserProfile, WatchedItem
from shortlist.engine.picking.just_finished import newest_finish
from shortlist.engine.picking.taste import HistoryMix, history_mix, recent_taste
from shortlist.engine.rows.settings import (
    effective_favourite_count,
    effective_max_seeds,
    effective_older_count,
    effective_recent_count,
    effective_row_sources,
    effective_seed_window,
    seed_cycle_offset,
    wide_taste_applies,
)
from shortlist.engine.rows.watched import history_in_libraries
from shortlist.engine.watching.history import RatingsPolicy, derive_seeds, ratings_policy


@dataclass(kw_only=True)
class RowSeeds:
    """One person's seeds and history mix per row, memoised. A subclass says what night it is."""

    user: UserProfile
    cfg: EngineConfig
    # A watched item -> its tmdb_id.
    resolve: Callable[[WatchedItem], int | None]

    # (row slug, library key) -> library title, for each library `library_groups` split off its row.
    split_libraries: dict[tuple[str, str], str] = field(default_factory=dict)
    # (row slug, library key) -> that split library's seed budget. Kept out of the spec's `max_seeds`, which
    # `row_recipe` reads: the share moves as the person watches, and must not read as a settings change.
    split_budgets: dict[tuple[str, str], int] = field(default_factory=dict)
    # (row slug, library key) -> the row a split library came from (`row_of`).
    split_parents: dict[tuple[str, str], RowSpec] = field(default_factory=dict)
    # (row slug, library key) for each split library of a type the row has no seed of (`borrows_row_watches`).
    split_borrowed: set[tuple[str, str]] = field(default_factory=set)
    seed_cache: dict[tuple, list] = field(default_factory=dict)
    # (wide, media, libraries, favourites, older) -> the taste text and the titles to search, for `taste_for`.
    taste_cache: dict[tuple, HistoryMix] = field(default_factory=dict)

    @property
    def run_day(self) -> int:
        """The night's day number (`date.toordinal()`), the phase of a cycling row."""
        raise NotImplementedError

    @property
    def now(self) -> datetime:
        """The moment ages and dates are judged against."""
        raise NotImplementedError

    @property
    def sections_by_rating_key(self) -> Mapping[int, str]:
        """ratingKey -> library key, for a watch that does not name its own library."""
        raise NotImplementedError

    @cached_property
    def ratings(self) -> RatingsPolicy:
        """What Plex ratings do to this person's seeds tonight — the verdict AND the reasons behind it.

        Decided ONCE over their whole history. Once, and over everything, is the load-bearing part.
        `seeds_for` hands `derive_seeds` a row's SLICE of history (narrowed by the row's media and
        libraries), and whether a person's ratings can be trusted at all is an account-level judgement
        that abstains on a small sample — so deciding it per row let a movies-only row and a TV-only
        row reach opposite verdicts about the same person, and the run trace (which reads the full
        history) disagree with both.
        """
        # Played-earlier shows (#173) included: a rating is the person's own whatever became of the
        # episodes, and the user page judges trust over every cached rating, so the two must agree.
        return ratings_policy(self.user.rated_history, self.cfg.dislike_threshold)

    @property
    def disliked(self) -> set[tuple[int, MediaType]]:
        """Titles this person rated low in Plex — the seeds `ratings` says to drop."""
        return self.ratings.blocked

    def effective_recent_count(self, spec: RowSpec) -> int:
        # This person's per-row override wins, then the row's own setting, then the global default —
        # the same user -> row -> global direction the row size resolves in. pool_key already folds
        # this value in for web rows, so two of this person's rows that differ in it don't share a pool.
        override = self.user.row_overrides.get(spec.slug)
        if override and override.recent_count is not None:
            return override.recent_count
        return effective_recent_count(spec, self.cfg)

    def effective_favourite_count(self, spec: RowSpec) -> int:
        """Long-time favourites this row searches: this person's override, then the row's, then the run's."""
        override = self.user.row_overrides.get(spec.slug)
        if override and override.favourite_count is not None:
            return override.favourite_count
        return effective_favourite_count(spec, self.cfg)

    def effective_older_count(self, spec: RowSpec) -> int:
        """Older watches this row searches: this person's override, then the row's, then the run's."""
        override = self.user.row_overrides.get(spec.slug)
        if override and override.older_count is not None:
            return override.older_count
        return effective_older_count(spec, self.cfg)

    def effective_sources(self, spec: RowSpec) -> tuple[str, ...]:
        # Sorted so two rows with the same sources in a different order share ONE pool (gather is
        # set-based) — otherwise they'd each rebuild it, re-hitting rate-limited/LLM sources and, for
        # the non-deterministic llm_* sources, possibly diverging despite identical configuration.
        return effective_row_sources(spec, self.cfg.candidate_sources)

    def seeds_for(self, spec: RowSpec) -> list:
        """This row's seeds, from the watches its own libraries hold. Memoised per (media,
        libraries, max_seeds) so rows that target the same thing derive them once.

        max_seeds is part of the key rather than a slice of a shared list because `derive_seeds`
        balances across media types (each present type keeps >= a third of the budget), so a
        5-seed list is not the first 5 of a 30-seed one.

        A CYCLING row keys on its window and its own cycle offset too. The offset folds in the row
        slug, so two cycling rows that match on everything else still derive separately — without it
        they would share one entry and land on the same watch, which is the opposite of what someone
        turning this on asked for. A non-cycling row keys exactly as it always did (window 1, offset
        0), so the common case still shares one derivation across rows."""
        if spec.follows_finish:
            seed = newest_finish(
                self.user.history,
                spec.media,
                self.resolve,
                blocked=self.user.blocked_seeds,
                disliked=self.disliked,
            )
            return [seed] if seed else []
        if self.borrows_row_watches(spec):
            return self.seeds_for(self.row_of(spec))
        window = effective_seed_window(spec)
        offset = seed_cycle_offset(spec.slug, self.user.slug, self.run_day) if window > 1 else 0
        key = (
            spec.media,
            tuple(sorted(str(k) for k in spec.library_keys)),
            self.seed_budget(spec),
            window,
            offset,
        )
        if key not in self.seed_cache:
            relevant = history_in_libraries(self.user.history, spec, self.sections_by_rating_key)
            self.seed_cache[key] = derive_seeds(
                relevant,
                self.resolve,
                max_seeds=self.seed_budget(spec),
                blocked=self.user.blocked_seeds,
                window=window,
                cycle_offset=offset,
                # Per-person rows only: a shared row derives no seeds.
                # Decided once over the whole history, NOT from this row's slice — see `disliked`.
                disliked=self.disliked,
                now=self.now,
            )
        return self.seed_cache[key]

    def uses_wide_taste(self, spec: RowSpec) -> bool:
        """Whether this row's AI web search is told the person's whole viewing profile (#152).

        When it searches favourites or older watches. Not for a row seeded from a single title ("because you
        watched X"): it is about that one title, and a profile would drown it.
        """
        return wide_taste_applies(
            spec,
            favourite_count=self.effective_favourite_count(spec),
            older_count=self.effective_older_count(spec),
            default_sources=self.cfg.candidate_sources,
            default_max_seeds=self.cfg.max_seeds,
        )

    def taste_for(self, spec: RowSpec) -> HistoryMix:
        """What this row's AI web search is told of the person's history, and the titles to look up beyond the recent.

        A wide profile when `uses_wide_taste`; otherwise, for any other row with AI web search, the recent
        titles from this row's libraries minus their "Don't seed" and disliked ones, so the pick prompt
        matches the row's seeds. No prompt and no seeds for a row without AI web search.

        Built from the watches this row's libraries hold (as its seeds are), over the person's whole-history
        ratings verdict. Memoised per (mode, media, libraries, counts), the only things it depends on. The
        older sample rotates by the week, so one run's rows agree and next week's differ.
        """
        if self.borrows_row_watches(spec):
            return self.taste_for(self.row_of(spec))
        wide = self.uses_wide_taste(spec)
        if not wide and "llm_web" not in self.effective_sources(spec):
            return HistoryMix(None, [], [])
        favourites = self.effective_favourite_count(spec) if wide else 0
        older = self.effective_older_count(spec) if wide else 0
        # The recent group is the row's seeds, which a cycling row picks for itself, so they key the memo too.
        searched = (
            frozenset((s.tmdb_id, s.media_type) for s in self.seeds_for(spec)[: self.effective_recent_count(spec)])
            if wide
            else frozenset()
        )
        key = (wide, spec.media, tuple(sorted(str(k) for k in spec.library_keys)), favourites, older, searched)
        if key not in self.taste_cache:
            history = history_in_libraries(self.user.history, spec, self.sections_by_rating_key)
            if wide:
                recent_weights = [s.weight for s in self.seeds_for(spec)[: self.effective_recent_count(spec)]]
                self.taste_cache[key] = history_mix(
                    history,
                    blocked=self.user.blocked_seeds,
                    ratings=self.ratings,
                    resolve=self.resolve,
                    favourites=favourites,
                    older=older,
                    now=self.now,
                    lookback_years=self.cfg.older_lookback_years,
                    searched=searched,
                    seed_weight=median(recent_weights) if recent_weights else 1.0,
                )
            else:
                prompt = recent_taste(history, blocked=self.user.blocked_seeds, ratings=self.ratings)
                self.taste_cache[key] = HistoryMix(prompt, [], [])
        return self.taste_cache[key]

    def library_groups(self, spec: RowSpec, targets: list) -> list[tuple[RowSpec, list]]:
        """How this row is picked: each spec it is picked from, with the libraries that spec fills.

        A Plex collection lives in one library, so each library's copy of a row is its own row and is built from
        that library: its watches and its own pre-rank cut (issue #162). Picked as one, two show libraries
        shared the row's seeds and one cut per MEDIA type, so the library holding the fresher watches took every
        place: TV Shows got no candidates and carried last night's row forward (under an old watch's name, on a
        `{top_seed}` row, while Anime was named after a show in TV Shows). So each library that shares its media
        type with another of the row's libraries is split off. It seeds from its own watches (from all of them
        when it holds none, as `history_in_libraries` does for any row) and gets its own gather and cut.

        Its seed budget (`seed_budget`) is its media type's share of the row's, so a movies-and-TV row set to
        one film and one show still follows one watch in each library. A library alone in its type stays with
        the row: films seed films and shows seed shows, so it is already built from its own watches and its own
        cut, and splitting it would only pay for a second gather (a second AI web search, on a row using one).
        A type the row has no seed of (no watches of it, all of them "Don't seed" or disliked, or the other type
        on a one-watch row) is split too, since its libraries would still share one cut, but each searches with
        the row's own seeds and taste (`borrows_row_watches`): it has none of its own to follow. An AI row is
        left whole: its libraries are what its theme covers, not its seeds.
        """
        if spec.theme is not None or spec.follows_finish:
            return [(spec, targets)]
        libraries_of = Counter(section_kind(section) for section in targets)
        split = [s for s in targets if libraries_of[section_kind(s)] > 1]
        if not split:
            return [(spec, targets)]
        share = Counter(seed.media_type for seed in self.seeds_for(spec))
        rest = [s for s in targets if s not in split]
        groups: list[tuple[RowSpec, list]] = [(spec, rest)] if rest else []
        for s in split:
            key, kind = (spec.slug, str(s.key)), section_kind(s)
            self.split_libraries[key] = getattr(s, "title", "") or str(s.key)
            self.split_parents[key] = spec
            if share[kind]:
                self.split_budgets[key] = share[kind]
                # Its own media type too: a library holds one type, so a library holding none of their watches
                # falls back to their watches of THAT type, not to the shows a movies-and-TV row also covers.
                groups.append((replace(spec, library_keys=[key[1]], media=kind.value), [s]))
            else:
                self.split_borrowed.add(key)
                groups.append((replace(spec, library_keys=[key[1]]), [s]))
        return groups

    def borrows_row_watches(self, spec: RowSpec) -> bool:
        """Whether ``spec`` is a split library of a type its row has no seed of (`library_groups`). It searches
        with the row's seeds and taste, exactly as it did picked with the row; only its cut is its own."""
        return len(spec.library_keys) == 1 and (spec.slug, spec.library_keys[0]) in self.split_borrowed

    def row_of(self, spec: RowSpec) -> RowSpec:
        """The row as the owner configured it: a split library's parent (`library_groups`), else ``spec`` itself."""
        if len(spec.library_keys) == 1:
            return self.split_parents.get((spec.slug, spec.library_keys[0]), spec)
        return spec

    def seed_budget(self, spec: RowSpec) -> int:
        """How many watches seed this spec: a split library's share (`library_groups`), else the row's budget."""
        if len(spec.library_keys) == 1:
            budget = self.split_budgets.get((spec.slug, spec.library_keys[0]))
            if budget is not None:
                return budget
        return effective_max_seeds(spec, self.cfg.max_seeds)


@dataclass(kw_only=True)
class PreviewSeeds(RowSeeds):
    """Seeds and history mix outside a run, at one moment. A watch names its own library; there is no index."""

    moment: datetime

    @property
    def run_day(self) -> int:
        return self.moment.toordinal()

    @property
    def now(self) -> datetime:
        return self.moment

    @property
    def sections_by_rating_key(self) -> Mapping[int, str]:
        return {}
