"""The candidate pool a row draws on: its sharing key, ordering against it and its logging (``rows/pools.py``)."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from shortlist.engine.models import Candidate, EngineConfig, MediaType, Pick, RowSpec, Seed, UserProfile, UserType
from shortlist.engine.rows.picking import _rank_against_pool
from shortlist.engine.rows.pools import RowPolicy, rating_key_resolver
from shortlist.engine.rows.trace import log_row_provenance
from shortlist.engine.rows.watched import started_shows, watched_titles
from tests.conftest import make_candidate
from tests.log_support import captured_messages
from tests.unit.engine.rows.rows_support import make_pick


class TestPoolKeyMatchesPoolExclusions:
    """The invariant `pool_key` exists to hold: same key ⇒ same exclusion set.

    Rows sharing a key share ONE candidate gather, so if two rows can share a key while excluding
    different things, one of them is handed candidates it must not use. For an `unstarted_only` row
    that means a series the person has started; for a 0% row, something they have watched. A wrong
    collapse here is a leak, not merely a wasted gather — which is why this is asserted as a property
    over the whole matrix rather than as one example.

    Checked directly rather than through a run, because a run only ever exercises the combinations its
    fixture happens to configure.
    """

    def test_same_key_implies_same_exclusions_across_the_whole_matrix(self):
        # One finished movie, one finished show, one merely STARTED show, and one whose episode total
        # Plex could not report — the four shapes that make the three exclusion sets differ.
        watched_shows = {10: (8, 8), 20: (1, 40), 30: (0, None)}
        cfg = EngineConfig()
        ctx = MagicMock()
        ctx.config = cfg
        policy = RowPolicy(
            ctx=ctx,
            user=UserProfile(username="sarah", plex_account_id=100, user_type=UserType.SHARED),
            cfg=cfg,
            specs=[],
            library_index={},
            report=MagicMock(),
            resolve=rating_key_resolver({}),
        )
        policy.watched_titles = watched_titles({949}, watched_shows)
        policy.watched_shows = watched_shows
        policy.played_earlier = {50}  # a show whose watched episodes were deleted (#173)

        by_key: dict[tuple, frozenset | None] = {}
        for pct in (0.0, 0.2, 1.0):
            for unstarted in (False, True):
                for rewatch in (False, True):
                    for media in ("movie", "show", "both"):
                        if rewatch and unstarted:
                            continue  # refused by the API (422): they ask for opposite things
                        spec = RowSpec(
                            slug="r",
                            name_template="r",
                            size=5,
                            watched_pct=pct,
                            rewatch=rewatch,
                            unstarted_only=unstarted,
                            media=media,
                        )
                        key = policy.pool_key(spec)
                        excluded = policy.pool_exclusions(spec)
                        as_set = None if excluded is None else frozenset(excluded)
                        assert by_key.setdefault(key, as_set) == as_set, (
                            f"two rows share pool key {key} but exclude different sets: {by_key[key]} vs {as_set}"
                        )

    def test_a_zero_pct_rows_exclusions_are_a_superset_of_an_unstarted_rows(self):
        """The reason the collapse in `pool_key` is sound, stated as its own assertion.

        `zero_pct_exclusions` is `watched_titles | started_shows`, so OR-ing the started shows in
        again adds nothing — which is exactly why a 0% row and a 0% + unstarted_only row may share a
        pool. If `zero_pct_exclusions` ever stops including the started shows, this fails and the
        `pool_key` collapse becomes a leak.
        """
        watched_shows = {10: (8, 8), 20: (1, 40), 30: (0, None)}
        stub = object.__new__(RowPolicy)
        stub.watched_titles = watched_titles({949}, watched_shows)
        stub.watched_shows = watched_shows
        stub.played_earlier = {50}  # a show whose watched episodes were deleted (#173)
        stub.cfg = SimpleNamespace(watched_pct=0.0)

        zero_pct = stub.zero_pct_exclusions()

        assert started_shows(watched_shows) <= zero_pct
        assert stub.started() <= zero_pct


class TestRankAgainstPoolOrdersOnly:
    """`_rank_against_pool` orders; it must never decide membership. The refresh branch chooses the
    row's `k` before calling it — see `TestRefreshNightVariety` in test_pipeline_picking.py, which is the
    test that actually catches a regression here."""

    @staticmethod
    def _cand(tmdb_id: int, seed_id: int) -> Candidate:
        return make_candidate(
            tmdb_id,
            f"t{tmdb_id}",
            seeds=[Seed(tmdb_id=seed_id, title=f"s{seed_id}", media_type=MediaType.MOVIE, weight=1.0)],
        )

    def test_it_returns_every_pick_it_was_given(self):
        """The property the refresh branch depends on: ordering cannot drop anyone."""
        sub = [self._cand(100, 1), self._cand(200, 2)]
        picks = [
            make_pick(200, rank=1, seed_id=2),
            make_pick(100, rank=2, seed_id=1),
            make_pick(999, rank=3, seed_id=9),
        ]

        assert len(_rank_against_pool(picks, sub)) == 3

    def test_tonights_ranking_decides_the_order_not_last_runs(self):
        sub = [self._cand(100, 1), self._cand(200, 2)]
        picks = [make_pick(200, rank=1, seed_id=2), make_pick(100, rank=2, seed_id=1)]

        assert [p.tmdb_id for p in _rank_against_pool(picks, sub)] == [100, 200]

    def test_a_pick_the_pool_no_longer_holds_sorts_last(self):
        sub = [self._cand(100, 1), self._cand(200, 2)]
        picks = [
            make_pick(999, rank=1, seed_id=9),
            make_pick(100, rank=2, seed_id=1),
            make_pick(200, rank=3, seed_id=2),
        ]

        assert _rank_against_pool(picks, sub)[-1].tmdb_id == 999


class TestRowProvenanceLogging:
    """The log has to answer "why is this here?" on its own — the reported case was diagnosed by
    querying TMDB by hand because nothing in the log said where a pick came from."""

    @staticmethod
    def _picks() -> list[Pick]:
        return [
            Pick(
                tmdb_id=1,
                rating_key=10,
                title="Chicago Med",
                rank=1,
                reason="Because you watched The Pitt",
                media_type=MediaType.SHOW,
                seed_title="The Pitt",
                sources=["tmdb_similar"],
                affinity=0.92,
            )
        ]

    @staticmethod
    def _captured(fn, level="DEBUG") -> str:
        """loguru does not route through stdlib logging, so `caplog` sees nothing — capture with a
        real sink, exactly as the file sink the Logs view reads would."""
        with captured_messages(level) as lines:
            fn()
        return "".join(lines)

    def test_it_records_the_seed_source_and_strength_of_every_pick(self):
        logged = self._captured(
            lambda: log_row_provenance(
                UserProfile(username="sarah", plex_account_id=1, user_type=UserType.SHARED),
                RowSpec(slug="picked", name_template="", size=1),
                SimpleNamespace(title="TV Shows"),
                self._picks(),
                [],
                [],
                1,
            )
        )
        assert "Chicago Med" in logged
        assert "The Pitt" in logged, "the seed must be in the log, not just the UI"
        assert "tmdb_similar" in logged, "which source suggested it"
        assert "0.92" in logged, "how strong the claim was"

    def test_a_short_row_says_why_it_is_short(self):
        """A deliberately-short row must not read as a failure."""
        too_loose = [
            Candidate(tmdb_id=1, title="Chicago Med", media_type=MediaType.SHOW, affinity=0.3),
            Candidate(tmdb_id=9, title="Torchwood", media_type=MediaType.SHOW, affinity=0.28),
            Candidate(tmdb_id=8, title="The Sandman", media_type=MediaType.SHOW, affinity=0.26),
        ]

        logged = self._captured(
            lambda: log_row_provenance(
                UserProfile(username="sarah", plex_account_id=1, user_type=UserType.SHARED),
                RowSpec(slug="picked", name_template="", size=5),
                SimpleNamespace(title="TV Shows"),
                self._picks(),
                [],
                too_loose,
                5,
            ),
            level="INFO",
        )

        assert "2 candidate(s) were too loosely related" in logged, "a title in the row was not rejected"
        assert "closest rejected: Torchwood" in logged, "naming the closest rejection makes the cut auditable"
