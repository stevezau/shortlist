import json
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import anthropic
import httpx
import pytest

from shortlist.engine.breaker import TRIP_AFTER, Breaker
from shortlist.engine.candidates import (
    _THIN_CACHE_TTL_S,
    _TRACE_SEEDS_SAMPLE,
    _WEB_PICK_CAP,
    LLM_WEB_K,
    WEB_SEARCH_CACHE_TTL_S,
    GatherStats,
    NoWorkingSource,
    WebSearchRequest,
    _web_search_capable,
    filter_candidates,
    gather_candidates,
    genre_coherence,
    web_recommendations,
)
from shortlist.engine.clients.search import SearchAnswerUnreadable, SearchResult, TitleCandidate
from shortlist.engine.curator import NullCurator
from shortlist.engine.curator.anthropic import AnthropicCurator
from shortlist.engine.curator.base import parse_web_titles, try_parse_web_titles
from shortlist.engine.models import MAX_ROW_SIZE, MediaType, Seed
from shortlist.engine.web_guidance import Guidance
from tests.conftest import make_candidate
from tests.log_support import captured_messages
from tests.unit.candidates_support import (
    DictCache,
    FakeCurator,
    FakeExtractingSearch,
    FakeSnippetSearch,
    NativeCurator,
    TextCurator,
    extracted,
    make_result,
    quiet_tmdb,
    search_results,
    seed,
    web_profile,
)


class _FakeTrakt:
    def __init__(self, items):
        self._items = items
        self.calls: list[tuple[int, MediaType]] = []

    def related(self, tmdb_id, media_type):
        self.calls.append((tmdb_id, media_type))
        return self._items


def _anthropic_down() -> anthropic.APIConnectionError:
    return anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.test"))


def _ranked(items: list[dict], affinity: float = 1.0) -> list[tuple[dict, float]]:
    """`TmdbClient.suggestions` returns (item, affinity) pairs — affinity being how near the top of
    TMDB's list the title sat. Tests using this don't exercise affinity, so everything sits at the neutral 1.0.
    """
    return [(item, affinity) for item in items]


class TestGatherCandidates:
    def test_pools_and_tags_with_all_suggesting_seeds(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [
                {
                    "id": 42,
                    "title": "Shared Pick",
                    "genre_ids": [18],
                    "vote_average": 8.0,
                    "release_date": "2020-01-01",
                },
                {"id": 42 + tid, "title": f"Only {tid}", "genre_ids": [], "vote_average": 6.0},
            ]
        )
        pool = gather_candidates(mock_tmdb, [seed(1), seed(2)])
        shared = next(c for c in pool if c.tmdb_id == 42)
        assert shared.seed_frequency == 2
        assert shared.genres == ["Drama"]
        assert shared.year == 2020
        assert len(pool) == 3

    def test_a_title_two_sources_found_counts_under_each(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 42, "title": "Both", "genre_ids": [], "vote_average": 8.0}]
        )
        trakt = _FakeTrakt([{"tmdb_id": 42, "title": "Both", "year": 2020, "genres": []}])
        stats = GatherStats()

        pool = gather_candidates(mock_tmdb, [seed(1)], sources=["tmdb_similar", "trakt"], trakt=trakt, stats=stats)

        assert len(pool) == 1
        assert {s["source"]: s["contributed"] for s in stats.trace["sources"]} == {"tmdb_similar": 1, "trakt": 1}

    def test_a_title_trakt_found_first_picks_up_the_poster_a_later_source_has(self, mock_tmdb):
        """Sources run in a FIXED order — similar, discover, trakt, llm_web — whatever order they
        are listed in. So trakt (which has no artwork to give, and creates the pool entry via
        `merge`) is genuinely followed by llm_web, which resolves through TMDB search and does.

        Without folding the poster on that second sighting the entry keeps trakt's empty path, and
        the request pass later buys it back with a detail call — while a TMDB response carrying it
        was already in hand.
        """
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.side_effect = search_results(
            lambda title, mt, year=None: {
                "id": 42,
                "title": "Both",
                "genre_ids": [],
                "vote_average": 8.0,
                "poster_path": "/art.jpg",
                "overview": "A synopsis.",
                "original_language": "ja",
            }
        )
        trakt = _FakeTrakt([{"tmdb_id": 42, "title": "Both", "year": 2020, "genres": []}])

        class _WebCurator(FakeCurator):
            supports_native_web_search = True

            def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
                return [{"title": "Both", "year": 2020, "media": "movie"}]

        pool = gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["trakt", "llm_web"],
            trakt=trakt,
            curator=_WebCurator(),
            profile=object(),
        )

        both = next(c for c in pool if c.tmdb_id == 42)
        assert both.poster_path == "/art.jpg"
        assert both.overview == "A synopsis."  # the synopsis folds on the same rule, for the same reason
        assert both.language == "ja"  # an unknown "" would be judged preferred by the request gate
        assert both.sources == {"trakt", "llm_web"}  # one candidate, owned by both

    def test_a_title_trakt_found_first_takes_tmdbs_rating_votes_year_and_genres(self, mock_tmdb):
        """`merge()` has no rating to give, so the request gate would refuse the title on 0.0 from 0 votes."""
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {18: "Drama"}
        mock_tmdb.search_all.side_effect = search_results(
            lambda title, mt, year=None: {
                "id": 42,
                "title": "Both",
                "genre_ids": [18],
                "release_date": "2021-03-01",
                "vote_average": 8.0,
                "vote_count": 500,
            }
        )
        trakt = _FakeTrakt([{"tmdb_id": 42, "title": "Both", "year": 2020, "genres": ["drama"]}])
        curator = NativeCurator([{"title": "Both", "year": 2020, "media": "movie"}])

        (both,) = gather_candidates(
            mock_tmdb, [seed(1)], sources=["trakt", "llm_web"], trakt=trakt, curator=curator, profile=web_profile()
        )

        assert (both.rating, both.vote_count, both.year, both.genres) == (8.0, 500, 2021, ["Drama"])

    def test_genre_map_fetched_once_per_media_type(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": tid * 10 + n, "title": f"T{tid}-{n}", "genre_ids": [18]} for n in range(3)]
        )
        show = Seed(tmdb_id=4, title="Show", media_type=MediaType.SHOW, weight=1.0)
        pool = gather_candidates(mock_tmdb, [seed(1), seed(2), seed(3), show])
        assert len(pool) == 12
        assert mock_tmdb.genre_names.call_count == 2  # one for films, one for shows

    def test_discover_source_widens_the_pool_with_taste_genres(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 100, "title": "Similar", "genre_ids": [18], "vote_average": 7.0}]
        )
        mock_tmdb.genre_ids_for.side_effect = lambda tid, mt: [18, 28]
        mock_tmdb.discover.side_effect = lambda mt, gids, **kw: [
            {"id": 200, "title": "Discovered", "genre_ids": [18], "vote_average": 8.5}
        ]
        pool = gather_candidates(mock_tmdb, [seed(1)], sources=["tmdb_similar", "tmdb_discover"])
        assert {c.tmdb_id for c in pool} == {100, 200}  # similar + discovered, unioned
        # discover was asked for the seeds' dominant genres
        assert 18 in mock_tmdb.discover.call_args.args[1]

    def test_sources_gate_which_apis_run(self, mock_tmdb):
        mock_tmdb.genre_ids_for.side_effect = lambda tid, mt: [18]
        mock_tmdb.discover.side_effect = lambda mt, gids, **kw: [
            {"id": 5, "title": "D", "genre_ids": [], "vote_average": 7.0}
        ]
        pool = gather_candidates(mock_tmdb, [seed(1)], sources=["tmdb_discover"])
        assert mock_tmdb.suggestions.called is False  # similar disabled -> TMDB /similar never queried
        assert {c.tmdb_id for c in pool} == {5}

    def test_discover_failure_keeps_the_similar_pool(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 1, "title": "Similar", "genre_ids": [], "vote_average": 7.0}]
        )
        mock_tmdb.genre_ids_for.side_effect = lambda tid, mt: [18]
        mock_tmdb.discover.side_effect = RuntimeError("TMDB 503")
        # Discover blows up, but it's only a "widen" source — the tmdb_similar pool must survive.
        pool = gather_candidates(mock_tmdb, [seed(1)], sources=["tmdb_similar", "tmdb_discover"])
        assert {c.tmdb_id for c in pool} == {1}

    def test_empty_sources_falls_back_to_default(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 1, "title": "Similar", "genre_ids": [], "vote_average": 7.0}]
        )
        # Toggling every source off still yields the baseline, never an empty pool.
        pool = gather_candidates(mock_tmdb, [seed(1)], sources=[])
        assert {c.tmdb_id for c in pool} == {1}
        assert mock_tmdb.discover.called is False

    def test_default_sources_do_not_call_discover(self, mock_tmdb):
        gather_candidates(mock_tmdb, [seed(1)])  # unset -> default (tmdb_similar only)
        assert mock_tmdb.discover.called is False

    def test_trakt_source_adds_related_titles(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        trakt = _FakeTrakt([{"tmdb_id": 700, "title": "Related", "year": 2019, "genres": ["drama"]}])
        s = seed(1)
        pool = gather_candidates(mock_tmdb, [s], sources=["trakt"], trakt=trakt)
        assert trakt.calls == [(1, MediaType.MOVIE)]  # queried with the seed's id + media type
        cand = next(c for c in pool if c.tmdb_id == 700)
        assert cand.media_type is MediaType.MOVIE
        assert s in cand.seeds  # provenance kept — this is a real "because you watched X"

    def test_trakt_failure_keeps_the_other_sources(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 1, "title": "S", "genre_ids": [], "vote_average": 7.0}]
        )

        class _Boom:
            def related(self, *a):
                raise RuntimeError("trakt down")

        pool = gather_candidates(mock_tmdb, [seed(1)], sources=["tmdb_similar", "trakt"], trakt=_Boom())
        assert {c.tmdb_id for c in pool} == {1}

    def test_llm_web_source_resolves_proposed_titles_via_tmdb_search(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        # A movie resolves, a SHOW resolves, and a hallucinated title doesn't (so it's dropped).
        resolved = {
            "Real Film": {"id": 800, "title": "Real Film", "genre_ids": [], "vote_average": 7.5},
            "Real Show": {"id": 900, "name": "Real Show", "genre_ids": [], "vote_average": 8.0},
        }
        mock_tmdb.search_all.side_effect = search_results(lambda title, mt, year=None: resolved.get(title))

        class _WebCurator(FakeCurator):
            supports_native_web_search = True

            def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
                return [
                    {"title": "Real Film", "year": 2022, "media": "movie"},
                    {"title": "Real Show", "year": 2019, "media": "show"},
                    {"title": "Made Up", "year": None, "media": "movie"},
                ]

        pool = gather_candidates(mock_tmdb, [seed(1)], sources=["llm_web"], curator=_WebCurator(), profile=object())
        assert {c.tmdb_id for c in pool} == {800, 900}  # both resolved; the hallucinated one dropped
        # The show's media type is forwarded to search, not defaulted to movie.
        show_call = next(c for c in mock_tmdb.search_all.call_args_list if c.args[0] == "Real Show")
        assert show_call.args[1] is MediaType.SHOW
        assert next(c for c in pool if c.tmdb_id == 900).media_type is MediaType.SHOW

    @pytest.mark.parametrize(
        "hit",
        [
            pytest.param({"id": 7, "title": "Something Else Entirely"}, id="another title"),
            pytest.param({"id": 7, "title": "Invented Film", "release_date": "1971-01-01"}, id="another year"),
        ],
    )
    def test_llm_web_drops_a_proposal_tmdb_only_has_something_else_for(self, mock_tmdb, hit):
        """TMDB answers almost any words with something; taking it would put an unrelated title in a row."""
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.return_value = [{"genre_ids": [], "vote_average": 7.0, **hit}]

        class _WebCurator(FakeCurator):
            supports_native_web_search = True

            def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
                return [{"title": "Invented Film", "year": 2025, "media": "show"}]

        stats = GatherStats()
        pool = gather_candidates(
            mock_tmdb, [seed(1)], sources=["llm_web"], curator=_WebCurator(), profile=object(), stats=stats
        )

        assert pool == []
        assert len(stats.trace["web"]["unresolved"]) == 1 and "Invented Film" in stats.trace["web"]["unresolved"][0]

    def test_llm_web_is_a_noop_without_a_real_curator(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 1, "title": "S", "genre_ids": [], "vote_average": 7.0}]
        )
        # NullCurator has no web search -> the source no-ops (matching the UI gate); search never runs.
        pool = gather_candidates(
            mock_tmdb, [seed(1)], sources=["tmdb_similar", "llm_web"], curator=NullCurator(), profile=object()
        )
        assert {c.tmdb_id for c in pool} == {1}
        assert not mock_tmdb.search_all.called

    def test_llm_web_failure_keeps_the_other_sources(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 1, "title": "S", "genre_ids": [], "vote_average": 7.0}]
        )

        class _Boom:
            supports_native_web_search = True

            def recommend_web(self, *a, **kw):
                raise RuntimeError("web search down")

        pool = gather_candidates(
            mock_tmdb, [seed(1)], sources=["tmdb_similar", "llm_web"], curator=_Boom(), profile=object()
        )
        assert {c.tmdb_id for c in pool} == {1}


class TestLlmWebBackends:
    """The native|exa|searxng backend matrix for the llm_web source (works on every provider)."""

    def _tmdb(self, mock_tmdb, resolved):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.side_effect = search_results(lambda title, mt, year=None: resolved.get(title))
        return mock_tmdb

    def test_exa_path_lets_a_non_native_provider_do_web_search(self, mock_tmdb):
        """Ollama's path: no native tool, but Exa searches and the model picks from the results."""
        self._tmdb(mock_tmdb, {"Exa Pick": {"id": 55, "title": "Exa Pick", "genre_ids": [], "vote_average": 7.0}})
        search = FakeExtractingSearch([make_result("Best of 2021", "Exa Pick is great")], extracted("Exa Pick"))
        curator = TextCurator('[{"title": "Exa Pick", "year": 2021, "media": "movie"}]')

        pool = gather_candidates(
            mock_tmdb,
            [seed(1, "Arrival")],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="exa"),
        )
        assert {c.tmdb_id for c in pool} == {55}
        assert curator.complete_calls == 1 and len(search.queries) == 1  # searched, then the model picked
        assert "Arrival" in search.queries[0]  # the query is built from what they watched, not a constant

    def test_exactly_one_backend_runs_even_when_both_are_available(self, mock_tmdb):
        """The `auto` mode used to union the provider's own search with an external one. It was
        removed in 1.3, so a native-capable curator WITH an external client configured must now run
        the named backend and nothing else — no second search, no second bill."""
        self._tmdb(
            mock_tmdb,
            {
                "Native Pick": {"id": 77, "title": "Native Pick", "genre_ids": [], "vote_average": 8.0},
                "Exa Pick": {"id": 88, "title": "Exa Pick", "genre_ids": [], "vote_average": 7.0},
            },
        )
        search = FakeExtractingSearch([make_result("2021", "Exa Pick")], extracted("Exa Pick"))
        curator = NativeCurator([{"title": "Native Pick", "year": 2020, "media": "movie"}])

        pool = gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="native"),
        )
        assert {c.tmdb_id for c in pool} == {77}  # the native tool only
        assert curator.recommend_calls == 1 and curator.complete_calls == 0
        assert search.queries == []  # the external client is present but deliberately unused

    def test_the_native_tool_runs_when_no_search_is_configured(self, mock_tmdb):
        self._tmdb(mock_tmdb, {"Native Pick": {"id": 77, "title": "Native Pick", "genre_ids": [], "vote_average": 8.0}})
        curator = NativeCurator([{"title": "Native Pick", "year": 2020, "media": "movie"}])

        pool = gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=None,
            web=WebSearchRequest(mode="native"),
        )
        assert {c.tmdb_id for c in pool} == {77}
        assert curator.recommend_calls == 1 and curator.complete_calls == 0

    @pytest.mark.parametrize("mode", ["exa", "searxng"])
    def test_naming_an_external_backend_forces_it_even_for_a_native_provider(self, mock_tmdb, mode: str):
        """Both external providers are the same branch to the engine: picking either one by name means
        "search externally", overriding a curator that could have searched natively."""
        self._tmdb(mock_tmdb, {"Exa Pick": {"id": 88, "title": "Exa Pick", "genre_ids": [], "vote_average": 7.0}})
        fake = FakeExtractingSearch if mode == "exa" else FakeSnippetSearch
        search = fake([make_result("2021", "Exa Pick")])
        curator = NativeCurator()
        curator.reply = '[{"title": "Exa Pick", "year": 2021, "media": "movie"}]'

        pool = gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode=mode),
        )
        assert {c.tmdb_id for c in pool} == {88}
        assert curator.recommend_calls == 0 and curator.complete_calls == 1  # forced onto the external path

    def test_a_rows_guidance_reaches_the_exa_pick_prompt(self, mock_tmdb):
        self._tmdb(mock_tmdb, {"Dune": {"id": 55, "title": "Dune", "genre_ids": [], "vote_average": 8.0}})
        curator = TextCurator(reply='[{"title": "Dune", "year": 2021, "media": "movie"}]')
        gather_candidates(
            mock_tmdb,
            [seed(1, "Arrival")],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=FakeExtractingSearch(
                [make_result("a", "b")], [TitleCandidate(title="Dune", year=2021, media="movie")]
            ),
            web=WebSearchRequest(mode="exa", cache=DictCache(), guidance=Guidance(extra="Nothing aimed at kids.")),
        )
        assert "The server owner adds, for this row: Nothing aimed at kids." in curator.last_system

    def test_a_rows_guidance_reaches_the_searxng_prompt(self, mock_tmdb):
        """SearXNG extracts nothing, so the model reads snippets through the RAG prompt — the third shape."""
        self._tmdb(mock_tmdb, {"Dune": {"id": 55, "title": "Dune", "genre_ids": [], "vote_average": 8.0}})
        curator = TextCurator(reply='[{"title": "Dune", "year": 2021, "media": "movie"}]')
        gather_candidates(
            mock_tmdb,
            [seed(1, "Arrival")],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=FakeSnippetSearch([make_result("Best of 2021", "Dune is great")]),
            web=WebSearchRequest(mode="searxng", cache=DictCache(), guidance=Guidance(extra="Nothing aimed at kids.")),
        )
        assert "excerpts from recent web articles" in curator.last_system  # the RAG prompt, not the pick one
        assert "The server owner adds, for this row: Nothing aimed at kids." in curator.last_system

    def test_native_search_is_handed_the_rows_guidance(self, mock_tmdb):
        self._tmdb(mock_tmdb, {"Native Pick": {"id": 77, "title": "Native Pick", "genre_ids": [], "vote_average": 8.0}})
        curator = NativeCurator([{"title": "Native Pick", "year": 2020, "media": "movie"}])
        g = Guidance(replace="Any decade.")
        gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=None,
            web=WebSearchRequest(mode="native", guidance=g),
        )
        assert curator.kwargs["guidance"] == g

    def test_native_mode_without_a_native_provider_is_a_noop_not_a_failure(self, mock_tmdb):
        """web_search_mode=native + Ollama: the source can't run, so it's skipped — the OTHER source
        still contributes and no phantom 'source failed' is raised (attempted must not include it)."""
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 1, "title": "S", "genre_ids": [], "vote_average": 7.0}]
        )
        search = FakeSnippetSearch([make_result("x", "y")])
        curator = TextCurator("[]")

        pool = gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["tmdb_similar", "llm_web"],
            curator=curator,
            profile=object(),
            search=search,
            web=WebSearchRequest(mode="native"),
        )
        assert {c.tmdb_id for c in pool} == {1}
        assert curator.complete_calls == 0 and search.queries == []  # llm_web never ran under native mode

    @pytest.mark.parametrize("mode", ["exa", "searxng"])
    def test_an_external_mode_without_its_backend_is_a_noop_not_a_failure(self, mock_tmdb, mode: str):
        """web_search_mode names an external backend that isn't configured: llm_web can't run, so it's
        skipped and never registers as attempted — tmdb_similar still carries the pool, no phantom
        failure. Same for an Exa key that was never entered and a SearXNG URL that was never set."""
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 3, "title": "S", "genre_ids": [], "vote_average": 7.0}]
        )
        curator = NativeCurator(
            [{"title": "Native Pick", "year": 2020, "media": "movie"}]
        )  # native-capable, but an external mode forces the (absent) backend
        pool = gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["tmdb_similar", "llm_web"],
            curator=curator,
            profile=web_profile(),
            search=None,
            web=WebSearchRequest(mode=mode),
        )
        assert {c.tmdb_id for c in pool} == {3}
        assert curator.recommend_calls == 0 and curator.complete_calls == 0


class TestWebSearchWithoutAnLlm:
    """Exa extracts titles itself, so the model is not required to get value from a paid search.

    What actually shipped: `gather_candidates` refused the source entirely without a real curator,
    so the Exa branch of `_web_search_capable` was unreachable and Exa-without-AI produced nothing.
    It did NOT bill — a claim that it cost $7.94 a night was made and retracted;
    that figure is run 18's real, productive spend under Claude. These tests pin the capability now
    that it is reachable, and the front-door test below is the one that would have caught the
    original mistake.
    """

    def _titles(self, *names):
        return [TitleCandidate(title=n, year=2020, media="movie") for n in names]

    def test_exa_titles_are_used_when_no_ai_provider_is_configured(self):
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor", "Shogun"))
        stats = GatherStats()

        out = web_recommendations(
            NullCurator(),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )

        assert [o["title"] for o in out] == ["Andor", "Shogun"]
        assert stats.exa_searches == 1  # the search was paid for — and now it buys something

    def test_a_model_that_answers_with_nothing_usable_falls_back_to_the_extraction(self):
        """Rate-limited, timed out, or replying in prose — the searches are already paid for, so
        Exa's own titles beat losing them."""
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor", "Shogun"))
        curator = TextCurator("I'm sorry, I can't help with that.")
        stats = GatherStats()

        out = web_recommendations(
            curator,
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )

        assert curator.complete_calls == 1  # it DID ask, and only fell back after
        assert [o["title"] for o in out] == ["Andor", "Shogun"]

    def test_a_working_model_still_wins_over_the_raw_extraction(self):
        """The fallback must not become the default path: a usable reply is still preferred, because
        the model is what matches the list to this person's taste."""
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor", "Shogun"))
        reply = '[{"title": "Silo", "year": 2023, "media": "show"}]'
        stats = GatherStats()

        out = web_recommendations(
            TextCurator(reply),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )

        assert [o["title"] for o in out] == ["Silo"]

    def test_the_model_is_never_called_when_there_is_none(self):
        """`NullCurator.complete` is free, but calling it logs a parse warning that reads as a real
        failure. Skipping it keeps a keyless install's log clean."""
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))
        curator = NullCurator()
        calls = []
        curator.complete = lambda system, user: calls.append(1) or ""

        web_recommendations(
            curator,
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            GatherStats(),
        )

        assert calls == []

    def test_a_rows_guidance_does_not_wake_a_missing_model(self, mock_tmdb):
        """Instructions are words for a model. With none configured, Exa's own titles still fill the row and
        nothing is asked — the guidance has nobody to reach."""
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.side_effect = search_results(
            lambda title, mt, year=None: (
                {"id": 9001, "name": "Andor", "first_air_date": "2020-09-21", "genre_ids": []}
                if title == "Andor"
                else None
            )
        )
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))
        curator = NullCurator()
        calls = []
        curator.complete = lambda system, user: calls.append(1) or ""

        pool = gather_candidates(
            mock_tmdb,
            [seed(1, "Dune")],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="exa", cache=DictCache(), guidance=Guidance(extra="Nothing aimed at kids.")),
        )

        assert [c.title for c in pool] == ["Andor"]
        assert len(calls) == 0

    def test_the_fallback_respects_k(self):
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("A", "B", "C", "D", "E"))

        out = web_recommendations(
            NullCurator(),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            2,
            GatherStats(),
        )

        assert len(out) == 2

    def test_searxng_still_needs_a_model_because_it_extracts_nothing(self):
        """The asymmetry that makes this per-backend: SearXNG returns snippets, so something must
        read them. Only Exa hands back titles. A self-hosted SearXNG costs nothing, so producing
        nothing here wastes no money — but it must not silently look like Exa's behaviour."""
        search = FakeSnippetSearch([make_result("Result", "text")])

        out = web_recommendations(
            NullCurator(),
            search,
            WebSearchRequest(mode="searxng", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            GatherStats(),
        )

        assert out == []

    def test_gather_candidates_really_runs_the_source_with_no_ai(self, mock_tmdb):
        """Through the FRONT DOOR, not `web_recommendations` directly.

        This is the test that was missing. `gather_candidates` gated the source on a separate
        `llm_ready` check that outranked `_web_search_capable`, so Exa-with-no-AI was refused before
        the capability function was ever consulted — and every test calling `web_recommendations`
        directly passed against what was, in production, dead code.
        """
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.side_effect = search_results(
            lambda title, mt, year=None: (
                {"id": 9001, "name": "Andor", "first_air_date": "2020-09-21", "genre_ids": []}
                if title == "Andor"
                else None
            )
        )
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))

        pool = gather_candidates(
            mock_tmdb,
            [seed(1, "Dune")],
            sources=["llm_web"],
            curator=NullCurator(),
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="exa", cache=DictCache()),
        )

        assert len(search.queries) == 1, "the source never ran"
        assert [c.title for c in pool] == ["Andor"]

    def test_gather_candidates_still_skips_searxng_with_no_ai(self, mock_tmdb):
        """The other half: lifting the gate must not let through what genuinely cannot work."""
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        search = FakeSnippetSearch([make_result("a", "b")])

        gather_candidates(
            mock_tmdb,
            [seed(1, "Dune")],
            sources=["llm_web"],
            curator=NullCurator(),
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="searxng", cache=DictCache()),
        )

        assert search.queries == [], "SearXNG searched with nothing able to read the results"

    def test_a_lost_search_is_recorded_in_the_trace(self, mock_tmdb):
        """A dropped search must leave evidence somewhere an owner can see.

        The source deliberately survives one dead seed, which is right — but a run that quietly
        loses most of them looked identical in the trace to one where the web had little to say.
        On the first real 46-user run 23 of 36 searches died on timeout and the trace held nothing;
        the only record was a log line, which rotates and never reaches the "How we picked" page.
        """

        class _HalfDead(FakeExtractingSearch):
            def search_detailed(self, query, *, num_results=8):
                if "Dune" in query:
                    raise TimeoutError("Exa took too long")
                return super().search_detailed(query, num_results=num_results)

        search = _HalfDead([make_result("a", "b")], self._titles("Andor"))
        stats = GatherStats()

        web_recommendations(
            NullCurator(),
            search,
            WebSearchRequest(mode="exa", cache=DictCache(), recent_count=2),
            web_profile(),
            [seed(1, "Dune"), seed(2, "Arrival")],
            5,
            stats,
        )

        assert stats.trace["web"]["failed_seeds"] == ["Dune"]

    def test_a_search_that_answers_with_an_unusable_body_is_cached_not_retried(self):
        """A 200 whose body is not JSON says nothing about the title that a retry would change."""

        class _GarbageBody(FakeExtractingSearch):
            def search_detailed(self, query, *, num_results=8):
                self.queries.append(query)
                raise SearchAnswerUnreadable("Exa returned a non-JSON body")

        cache = DictCache()
        stats = GatherStats()
        request = WebSearchRequest(mode="exa", cache=cache, recent_count=2)
        args = (NullCurator(), _GarbageBody([], []), request, web_profile(), [seed(1, "Dune"), seed(2, "Arrival")], 5)

        with pytest.raises(RuntimeError, match="every web search failed"):
            web_recommendations(*args, stats)
        again = GatherStats()
        again_search = _GarbageBody([], [])
        with pytest.raises(RuntimeError, match="every web search failed"):  # a cached failure is still a failure
            web_recommendations(
                NullCurator(),
                again_search,
                WebSearchRequest(mode="exa", cache=cache, recent_count=2),
                web_profile(),
                [seed(1, "Dune")],
                5,
                again,
            )

        assert again_search.queries == [], "the unusable answer was searched for again"
        assert again.exa_cache_hits == 1

    def test_a_transport_failure_is_never_cached(self):
        class _Down(FakeExtractingSearch):
            def search_detailed(self, query, *, num_results=8):
                raise TimeoutError("Exa took too long")

        cache = DictCache()

        with pytest.raises(RuntimeError, match="every web search failed"):
            web_recommendations(
                NullCurator(),
                _Down([], []),
                WebSearchRequest(mode="exa", cache=cache),
                web_profile(),
                [seed(1, "Dune")],
                5,
                GatherStats(),
            )

        assert cache.store == {}
        retry = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))
        web_recommendations(
            NullCurator(),
            retry,
            WebSearchRequest(mode="exa", cache=cache),
            web_profile(),
            [seed(1, "Dune")],
            5,
            GatherStats(),
        )
        assert len(retry.queries) == 1, "an outage poisoned the cache"

    def test_a_backend_that_stops_answering_is_not_asked_again_by_anyone_in_the_run(self):
        class _Down(FakeExtractingSearch):
            def search_detailed(self, query, *, num_results=8):
                self.queries.append(query)
                raise httpx.ReadTimeout("Exa took too long")

        search = _Down([], [])
        breaker = Breaker()
        titles = ["Dune", "Arrival", "Heat", "Alien", "Jaws", "Brazil", "Solaris"]
        seeds = [seed(tmdb_id, title) for tmdb_id, title in enumerate(titles, start=1)]

        for _person in range(2):
            with pytest.raises(RuntimeError, match="every web search failed"):
                web_recommendations(
                    NullCurator(),
                    search,
                    WebSearchRequest(mode="exa"),
                    web_profile(),
                    seeds,
                    5,
                    GatherStats(),
                    breaker=breaker,
                )

        assert len(search.queries) == TRIP_AFTER

    def test_an_answer_that_cannot_be_used_does_not_stop_the_searching(self):
        class _Refused(FakeExtractingSearch):
            def search_detailed(self, query, *, num_results=8):
                self.queries.append(query)
                raise RuntimeError("HTTP 402")

        search = _Refused([], [])
        seeds = [seed(tmdb_id, f"Title {tmdb_id}") for tmdb_id in range(1, TRIP_AFTER + 3)]

        with pytest.raises(RuntimeError, match="every web search failed"):
            web_recommendations(
                NullCurator(), search, WebSearchRequest(mode="exa"), web_profile(), seeds, 5, GatherStats()
            )

        assert len(search.queries) == len(seeds)

    def test_exa_searches_counts_every_request_that_got_an_http_answer(self):
        """Billing semantics. This test used to pin "only the searches that worked", which undercounted:
        an unparseable 200 is billed too. A timeout got no answer, so it is the one that is not counted."""

        class _Mixed(FakeExtractingSearch):
            def search_detailed(self, query, *, num_results=8):
                if "Dune" in query:
                    raise TimeoutError("Exa took too long")
                if "Arrival" in query:
                    raise SearchAnswerUnreadable("Exa returned a non-JSON body")
                return super().search_detailed(query, num_results=num_results)

        stats = GatherStats()

        web_recommendations(
            NullCurator(),
            _Mixed([make_result("a", "b")], self._titles("Andor")),
            WebSearchRequest(mode="exa", cache=DictCache(), recent_count=3),
            web_profile(),
            [seed(1, "Dune"), seed(2, "Arrival"), seed(3, "Heat")],
            5,
            stats,
        )

        assert stats.exa_searches == 2

    def test_searxng_non_json_answer_is_never_cached(self):
        """A wrong address or an expired login page is a config fault; caching it would outlast the fix."""

        class _NotJson(FakeSnippetSearch):
            def search(self, query, *, num_results=8):
                self.queries.append(query)
                try:
                    raise ValueError("Expecting value")
                except ValueError as e:
                    raise RuntimeError("That address answered with something other than SearXNG JSON") from e

        cache = DictCache()

        with pytest.raises(RuntimeError, match="every web search failed"):
            web_recommendations(
                TextCurator("[]"),
                _NotJson(),
                WebSearchRequest(mode="searxng", cache=cache),
                web_profile(),
                [seed(1, "Dune")],
                5,
                GatherStats(),
            )

        assert cache.store == {}

    def test_an_exa_unusable_answer_is_cached_only_briefly_and_still_reported_as_failed(self):
        class _GarbageBody(FakeExtractingSearch):
            def search_detailed(self, query, *, num_results=8):
                raise SearchAnswerUnreadable("Exa returned a non-JSON body")

        cache = DictCache()
        profile = web_profile()
        seeds = [seed(1, "Dune"), seed(2, "Arrival")]
        with pytest.raises(RuntimeError, match="every web search failed"):
            web_recommendations(
                NullCurator(),
                _GarbageBody([], []),
                WebSearchRequest(mode="exa", cache=cache),
                profile,
                seeds,
                5,
                GatherStats(),
            )
        assert sorted(cache.ttls.values()) == [3600, 3600]

        good = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))
        again = GatherStats()
        # Dune is served from the cached failure; Arrival is a miss only because we evict it.
        cache.store.pop(next(k for k in cache.store if k.endswith(":2")))
        web_recommendations(
            NullCurator(),
            good,
            WebSearchRequest(mode="exa", cache=cache, recent_count=2),
            profile,
            seeds,
            5,
            again,
        )

        assert again.trace["web"]["failed_seeds"] == ["Dune"]

    def test_no_failed_seeds_key_when_every_search_worked(self):
        """The key's PRESENCE is the signal, so a clean run must not carry an empty one."""
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))
        stats = GatherStats()

        web_recommendations(
            NullCurator(),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )

        assert "failed_seeds" not in stats.trace["web"]

    def test_searxng_with_no_model_is_not_even_capable(self):
        """`_web_search_capable` gates `attempted`: a source that cannot run must not register as
        having been tried, or "every source failed" misreads an incapable setup as a failure. A
        backend alone used to be enough, so SearXNG + no AI counted as attempted and returned
        nothing."""
        assert _web_search_capable(NullCurator(), FakeSnippetSearch(), "searxng") is False

    def test_exa_with_no_model_IS_capable_because_it_extracts(self):
        search = FakeExtractingSearch([], self._titles("Andor"))
        assert _web_search_capable(NullCurator(), search, "exa") is True

    def test_searxng_with_a_model_is_capable(self):
        assert _web_search_capable(TextCurator("[]"), FakeSnippetSearch(), "searxng") is True

    def test_keenable_needs_a_model_like_searxng_because_it_returns_snippets_only(self):
        keenable = FakeSnippetSearch(name="keenable")
        assert _web_search_capable(NullCurator(), keenable, "keenable") is False
        assert _web_search_capable(TextCurator("[]"), keenable, "keenable") is True
        assert _web_search_capable(NullCurator(), None, "keenable") is False

    def test_the_trace_records_why_the_model_was_skipped(self):
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))
        stats = GatherStats()

        web_recommendations(
            NullCurator(),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )

        assert "no AI provider" in stats.trace["web"]["unpicked"]
        assert "rag_user" not in stats.trace["web"], "no model was asked, so there is no prompt to show"


class TestPerTitleWebSearchCache:
    """One cached web search PER recent title (not one blended query), keyed by (media, tmdb_id) so a
    title many users watched is searched once server-wide."""

    def _tmdb(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.side_effect = search_results(
            lambda title, mt, year=None: None
        )  # resolution isn't what we're testing
        return mock_tmdb

    def test_searches_once_per_title_and_caches_by_id(self, mock_tmdb):
        self._tmdb(mock_tmdb)
        search = FakeExtractingSearch([make_result("Result", "text")], extracted("Silo", "Devs", "From"))
        curator = TextCurator("[]")
        cache = DictCache()
        gather_candidates(
            mock_tmdb,
            [seed(1, "Dune"), seed(2, "Arrival")],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="exa", cache=cache),
        )
        assert len(search.queries) == 2  # one search per title, not one blended query
        assert any("Dune" in q for q in search.queries) and any("Arrival" in q for q in search.queries)
        # Cached by (provider, media, tmdb_id) — see test_switching_backends_does_not_reuse... below.
        assert set(cache.store) == {"websearch2:exa:movie:1", "websearch2:exa:movie:2"}

    def test_switching_backends_does_not_reuse_the_other_backends_cached_results(self, mock_tmdb):
        """The cache key must carry the PROVIDER, or a switch is invisible until the entries expire.

        Exa returns page text and SearXNG returns engine snippets; serving one from the other's cache
        would silently keep the old backend's results after the owner changed the setting.
        """
        self._tmdb(mock_tmdb)
        exa_cached = DictCache()
        exa_cached.set(
            "websearch2:exa:movie:1", '{"results": [], "titles": []}', 1
        )  # Dune already searched via Exa this window
        searxng = FakeSnippetSearch([make_result("Result", "text")])
        gather_candidates(
            mock_tmdb,
            [seed(1, "Dune")],
            sources=["llm_web"],
            curator=TextCurator("[]"),
            profile=web_profile(),
            search=searxng,
            web=WebSearchRequest(cache=exa_cached, mode="searxng"),
        )
        assert searxng.queries, "SearXNG must run its own search, not inherit Exa's cached page"
        assert "websearch2:searxng:movie:1" in exa_cached.store

    def test_a_changed_search_depth_does_not_reuse_what_the_old_depth_found(self, mock_tmdb):
        mock_tmdb.genre_names.return_value = {}
        cache = DictCache()
        instant = FakeExtractingSearch(titles=extracted("Old"), name="exa")
        instant.cache_identity = "exa-instant"
        deep = FakeExtractingSearch(titles=extracted("New"), name="exa")

        for search in (instant, deep):
            gather_candidates(
                mock_tmdb,
                [seed(1)],
                sources=["llm_web"],
                curator=NullCurator(),
                profile=web_profile(),
                search=search,
                web=WebSearchRequest(mode="exa", cache=cache),
            )

        assert len(instant.queries) == len(deep.queries) == 1

    def test_each_backend_is_asked_for_its_own_result_depth(self, mock_tmdb):
        """SearXNG is free and returns thin snippets, so it pulls a wider page than Exa — the engine
        must ask each provider for ITS number rather than one shared constant."""
        self._tmdb(mock_tmdb)
        search = FakeSnippetSearch([make_result("Result", "text")])
        gather_candidates(
            mock_tmdb,
            [seed(1, "Dune")],
            sources=["llm_web"],
            curator=TextCurator("[]"),
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(cache=DictCache(), mode="searxng"),
        )
        assert search.counts == [10]

    def _prompt_for_ten_seeds(self, mock_tmdb, search, seeds) -> str:
        self._tmdb(mock_tmdb)
        curator = TextCurator("[]")
        gather_candidates(
            mock_tmdb,
            seeds,
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(cache=DictCache(), mode=search.name, recent_count=len(seeds)),
        )
        assert len(search.queries) == len(seeds), "every recent title is still searched"
        return curator.last_user

    def test_every_searched_seed_reaches_the_curator_as_snippets(self, mock_tmdb):
        """The RAG prompt is capped at 40 results. Appending seed-by-seed and then slicing means the
        FIRST few seeds eat the whole cap, so the rest are searched, cached, counted — and dropped:
        at SearXNG's 10 results a search, 6 of 10 seeds. Results are interleaved across seeds instead.
        """
        seeds = [seed(i, f"Seed{i:02d}") for i in range(1, 11)]
        # Distinct URLs per result: the union dedupes by url, so a shared one would collapse every result
        # to a single entry and the test would measure the dedupe, not the cap.
        search = FakeSnippetSearch(
            {
                s.title: [
                    SearchResult(title=f"{s.title} hit {i}", url=f"https://ex.com/{s.title}/{i}", text="t")
                    for i in range(10)
                ]
                for s in seeds
            }
        )

        prompt = self._prompt_for_ten_seeds(mock_tmdb, search, seeds)

        assert [s.title for s in seeds if f"{s.title} hit" in prompt] == [s.title for s in seeds]

    def test_every_searched_seed_reaches_the_curator_as_extracted_titles(self, mock_tmdb):
        seeds = [seed(i, f"Seed{i:02d}") for i in range(1, 11)]
        per_seed = _WEB_PICK_CAP // len(seeds) + 10  # more than the list holds in total
        search = FakeExtractingSearch(
            titles={s.title: extracted(*(f"From {s.title} no {i}" for i in range(per_seed))) for s in seeds}
        )

        prompt = self._prompt_for_ten_seeds(mock_tmdb, search, seeds)

        assert prompt.count("From Seed") == _WEB_PICK_CAP
        assert [s.title for s in seeds if f"From {s.title} " in prompt] == [s.title for s in seeds]

    def test_a_cached_title_is_not_researched(self, mock_tmdb):
        self._tmdb(mock_tmdb)
        search = FakeExtractingSearch([make_result("Result", "text")], extracted("Silo", "Devs", "From"))
        cache = DictCache()
        cache.set(
            "websearch2:exa:movie:1", '{"results": [], "titles": []}', 1
        )  # Dune already searched by a prior user this window
        stats = GatherStats()
        gather_candidates(
            mock_tmdb,
            [seed(1, "Dune")],
            sources=["llm_web"],
            curator=TextCurator("[]"),
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="exa", cache=cache),
            stats=stats,
        )
        assert search.queries == []  # served from cache — no billable Exa search
        # A cache hit is not a billed search, but it IS counted — else a fully-cached run reads
        # exa_searches:0 and looks like the source did nothing (it was the cache doing the work).
        assert stats.exa_searches == 0
        assert stats.exa_cache_hits == 1

    def test_recent_count_caps_how_many_titles_are_searched(self, mock_tmdb):
        self._tmdb(mock_tmdb)
        search = FakeExtractingSearch([make_result("Result", "text")], extracted("Silo", "Devs", "From"))
        gather_candidates(
            mock_tmdb,
            [seed(1, "A"), seed(2, "B"), seed(3, "C")],
            sources=["llm_web"],
            curator=TextCurator("[]"),
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="exa", cache=DictCache(), recent_count=2),
        )
        assert len(search.queries) == 2  # only the two most-recent titles searched


class TestParseWebTitles:
    def test_parses_a_plain_json_array(self):
        text = '[{"title": "Dune", "year": 2021, "media": "movie"}, {"title": "Severance", "media": "show"}]'
        out = parse_web_titles(text, 10)
        assert out == [
            {"title": "Dune", "year": 2021, "media": "movie"},
            {"title": "Severance", "year": None, "media": "show"},
        ]

    def test_extracts_the_array_from_surrounding_prose(self):
        text = 'Here are picks:\n[{"title": "Sicario", "year": 2015, "media": "movie"}]\nHope that helps!'
        assert parse_web_titles(text, 10) == [{"title": "Sicario", "year": 2015, "media": "movie"}]

    def test_normalizes_media_aliases_and_drops_titleless_items(self):
        text = '[{"title": "X", "media": "tv"}, {"media": "movie"}, {"title": "Y", "media": "series"}]'
        out = parse_web_titles(text, 10)
        assert out == [{"title": "X", "year": None, "media": "show"}, {"title": "Y", "year": None, "media": "show"}]

    @pytest.mark.parametrize(
        ("text", "expected"),
        [
            ("[]", []),
            ("", []),
            ("I cannot help with that.", []),
            ('[{"title": "A"}, {"title": "B"}]', ["A", "B"]),
            ('```json\n[{"title": "A"}]\n```', ["A"]),
            ('```json\n[{"title": "A"}]\n```\nNotes [1] and [see above].', ["A"]),
            ('As in [the list below]:\n```json\n[{"title": "A"}]\n```', ["A"]),
            ('As in [1]:\n```json\n[{"title": "A"}]\n```', ["A"]),
            ('[{"title": "A"}] and also [{"title": "B"}]', ["A"]),
            ('[{"title": "Se7en [Director\'s Cut]"}] done [x]', ["Se7en [Director's Cut]"]),
            ('[{"title": "A"}, {"title": "B', ["A"]),
            ('[{"title": "Se7en [Director\'s Cut]"}, {"ti', ["Se7en [Director's Cut]"]),
        ],
        ids=[
            "empty-array",
            "empty-reply",
            "non-json",
            "plain",
            "fenced",
            "fenced-trailing-bracket-prose",
            "bracket-prose-before-fence",
            "valid-json-prose-before-fence",
            "two-arrays-first-wins",
            "nested-brackets-in-title",
            "truncated-keeps-complete-entries",
            "truncated-with-nested-brackets-keeps-complete-entries",
        ],
    )
    def test_title_array_extraction_matrix(self, text, expected):
        assert [it["title"] for it in parse_web_titles(text, 10)] == expected

    def test_unparseable_reply_is_none_but_empty_array_is_not(self):
        assert try_parse_web_titles("nothing usable [oops", 10) is None
        assert try_parse_web_titles("```json\n[]\n```\nnothing fits [sorry]", 10) == []

    def test_skips_non_dict_items_and_caps_at_limit(self):
        text = '[1, "junk", {"title": "A"}, {"title": "B"}, {"title": "C"}]'
        out = parse_web_titles(text, 2)
        assert [it["title"] for it in out] == ["A", "B"]  # non-dicts skipped, then capped at 2

    def test_a_year_written_as_four_digits_is_read(self):
        out = parse_web_titles('[{"title": "A", "year": "2021", "media": "movie"}]', 5)
        assert out == [{"title": "A", "year": 2021, "media": "movie"}]

    @pytest.mark.parametrize("year", ['"circa 2021"', '"21"', '""', "true", "2021.5", "[2021]"])
    def test_a_value_that_is_not_a_year_coerces_to_none(self, year):
        # A chatty model must not leak a bad type downstream.
        out = parse_web_titles(f'[{{"title": "A", "year": {year}, "media": "movie"}}]', 5)
        assert out == [{"title": "A", "year": None, "media": "movie"}]


def _warnings(fn) -> str:
    """What ``fn`` logged at WARNING or above, as one string."""
    with captured_messages() as lines:
        fn()
    return "".join(lines)


class TestMalformedEntriesAreSalvaged:
    """Runs 76 and 103 on the owner's server: the model wrote a bare `null` where a key belongs, and
    the one bad entry threw away the other ~40."""

    def test_a_bare_null_costs_only_the_year_of_its_own_entry(self):
        reply = (
            "```json\n[\n"
            '  {"title": "Dune", "year": 2021, "media": "movie"},\n'
            '  {"title": "You", null, "media": "show"},\n'
            '  {"title": "Andor", "year": 2022, "media": "show"},\n'
            '  {"title": "John Wick", null, "media": "movie"},\n'
            '  {"title": "Sicario", "year": 2015, "media": "movie"}\n'
            "]\n```"
        )
        out: list[dict] = []
        text = _warnings(lambda: out.extend(parse_web_titles(reply, 10)))
        assert out == [
            {"title": "Dune", "year": 2021, "media": "movie"},
            {"title": "You", "year": None, "media": "show"},
            {"title": "Andor", "year": 2022, "media": "show"},
            {"title": "John Wick", "year": None, "media": "movie"},
            {"title": "Sicario", "year": 2015, "media": "movie"},
        ]
        assert "salvaged 5 of 5 entries" in text and "decode error" in text

    def test_a_reply_cut_off_mid_entry_keeps_every_complete_entry(self):
        reply = (
            '[{"title": "Dune", "year": 2021, "media": "movie"}, {"title": "Andor", "media": "show"}, {"title": "Sic'
        )
        out: list[dict] = []
        text = _warnings(lambda: out.extend(parse_web_titles(reply, 10)))
        assert [it["title"] for it in out] == ["Dune", "Andor"]
        assert "salvaged 2 of 2 entries" in text

    _MALFORMED_FENCE = (
        '```json\n[{"title": "Dune", "year": 2021, "media": "movie"}, '
        '{"title": "You", null, "media": "show"}, {"title": "Andor", "year": 2022, "media": "show"}]\n```'
    )

    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param("Sources [1]\n" + _MALFORMED_FENCE, id="citation-before-fence"),
            pytest.param(_MALFORMED_FENCE + "\nSources [1]", id="citation-after-fence"),
        ],
    )
    def test_a_citation_does_not_mask_a_malformed_title_array(self, reply):
        """A non-object array like `[1]` wins only when no `[{` array failed to decode."""
        out: list[dict] = []
        text = _warnings(lambda: out.extend(parse_web_titles(reply, 10)))
        assert [it["title"] for it in out] == ["Dune", "You", "Andor"]
        assert "salvaged 3 of 3 entries" in text and "decode error" in text

    def test_a_citation_beside_an_unsalvageable_title_array_logs_the_failure(self):
        reply = 'Sources [1]\n[{"title": "Dune", "year": 20'
        text = _warnings(lambda: parse_web_titles(reply, 10))
        assert try_parse_web_titles(reply, 10) is None
        assert "could not parse" in text and "decode error" in text

    def test_a_citation_alone_still_yields_nothing_without_a_failure(self):
        assert parse_web_titles("See [1] and [2].", 10) == []

    def test_a_refusal_is_still_unparseable(self):
        reply = "I can't help with that"
        assert try_parse_web_titles(reply, 10) is None
        text = _warnings(lambda: try_parse_web_titles(reply, 10))
        assert "could not parse" in text and "salvaged" not in text

    def test_a_valid_array_logs_nothing(self):
        reply = '[{"title": "Dune", "year": 2021, "media": "movie"}]'
        out: list[dict] = []
        text = _warnings(lambda: out.extend(parse_web_titles(reply, 10)))
        assert out == [{"title": "Dune", "year": 2021, "media": "movie"}]
        assert text == ""

    def test_the_schemad_titles_wrapper_is_unchanged(self):
        reply = '{"titles": [{"title": "Dune", "year": 2021, "media": "movie"}]}'
        out: list[dict] = []
        text = _warnings(lambda: out.extend(parse_web_titles(reply, 10)))
        assert out == [{"title": "Dune", "year": 2021, "media": "movie"}]
        assert text == ""


class TestBuildWebQueryForTitle:
    """The per-title external-search query must center on the one title (so it's precise AND cacheable
    across users) with a sane fallback for an empty title."""

    def test_centers_on_the_single_title(self):
        from shortlist.engine.curator.base import build_web_query_for_title

        query = build_web_query_for_title("Arrival")
        assert "Arrival" in query and "watch" in query.lower()

    def test_empty_title_is_a_generic_query(self):
        from shortlist.engine.curator.base import build_web_query_for_title

        for title in ("", "  "):
            query = build_web_query_for_title(title)
            assert "watch" in query.lower()
            assert "if you liked" not in query  # which would end on nothing


class TestFilterCandidates:
    def _index(self):
        return {MediaType.MOVIE: {10: 1010, 20: 1020, 30: 1030}, MediaType.SHOW: {}}

    def test_keeps_only_library_matches_and_sets_rating_key(self):
        cands = [make_candidate(10, "In"), make_candidate(99, "Out")]
        kept = filter_candidates(cands, self._index(), watched_tmdb_ids=set(), excluded_genres=set())
        assert [c.tmdb_id for c in kept] == [10]
        assert kept[0].rating_key == 1010

    def test_drops_watched_and_excluded_genre(self):
        cands = [
            make_candidate(10, "Watched"),
            make_candidate(20, "Horror pick", genres=["Horror"]),
        ]
        kept = filter_candidates(
            cands,
            self._index(),
            watched_tmdb_ids={(10, MediaType.MOVIE)},
            excluded_genres={"horror"},
        )
        assert kept == []

    def test_a_watched_movie_does_not_suppress_the_show_that_shares_its_id(self):
        """TMDB ids are unique only within a namespace: movie 550 and TV 550 are different
        titles. Keying the guards on the bare id silently drops valid recommendations."""
        show = make_candidate(550, "Some Show", media_type=MediaType.SHOW)
        index = {MediaType.MOVIE: {550: 1550}, MediaType.SHOW: {550: 2550}}

        kept = filter_candidates(
            [show],
            index,
            watched_tmdb_ids={(550, MediaType.MOVIE)},  # they watched the FILM
            excluded_genres=set(),
        )

        assert [c.title for c in kept] == ["Some Show"]

    def test_a_show_is_not_matched_to_the_library_movie_that_shares_its_id(self):
        show = make_candidate(10, "Not On The Server", media_type=MediaType.SHOW)
        dropped: list = []

        kept = filter_candidates([show], self._index(), watched_tmdb_ids=set(), excluded_genres=set(), dropped=dropped)

        assert kept == []
        assert [reason for _, reason in dropped] == ["not_in_your_libraries"]

    def test_records_drop_reasons_without_changing_the_kept_list(self):
        """The optional `dropped` out-list is pure observation: the kept list is identical whether or
        not a caller passes it, and each drop is labelled with the reason it fell out — the data the
        trace needs to show every title in and out."""
        cands = [
            make_candidate(10, "Kept"),
            make_candidate(99, "Off-server"),
            make_candidate(20, "Watched"),
            make_candidate(30, "Horror", genres=["Horror"]),
        ]
        kwargs = dict(
            watched_tmdb_ids={(20, MediaType.MOVIE)},
            excluded_genres={"horror"},
        )
        without = filter_candidates([replace(c) for c in cands], self._index(), **kwargs)
        dropped: list[tuple] = []
        with_obs = filter_candidates([replace(c) for c in cands], self._index(), dropped=dropped, **kwargs)

        assert [c.tmdb_id for c in without] == [c.tmdb_id for c in with_obs] == [10]  # kept list unchanged
        assert {c.tmdb_id: reason for c, reason in dropped} == {
            99: "not_in_your_libraries",
            20: "already_watched",
            30: "excluded_genre",
        }


class TestAnAiThatDoesNotAnswer:
    """A dead provider must not read as a source that found nothing."""

    def _curator(self):
        curator = AnthropicCurator("key")
        curator._client = MagicMock()
        curator._client.messages.create.side_effect = _anthropic_down()
        return curator

    def test_the_searchs_own_titles_go_out_and_the_trace_says_the_ai_did_not_answer(self, mock_tmdb):
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.return_value = [{"id": 5, "title": "Exa Pick", "genre_ids": [], "vote_average": 7.0}]
        stats = GatherStats()

        pool = gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["llm_web"],
            curator=self._curator(),
            profile=web_profile(),
            search=FakeExtractingSearch(titles=extracted("Exa Pick")),
            web=WebSearchRequest(mode="exa"),
            stats=stats,
        )

        assert [c.title for c in pool] == ["Exa Pick"]
        assert stats.trace["web"]["ai_error"] == "APIConnectionError"
        (source,) = stats.trace["sources"]
        assert source["status"] == "ok" and "APIConnectionError" in source["detail"]

    @pytest.mark.parametrize("mode", ["native", "searxng"])
    def test_with_no_titles_to_fall_back_on_the_source_has_failed(self, mock_tmdb, mode):
        mock_tmdb.genre_names.return_value = {}

        with pytest.raises(NoWorkingSource) as failed:
            gather_candidates(
                mock_tmdb,
                [seed(1)],
                sources=["llm_web"],
                curator=self._curator(),
                profile=web_profile(),
                search=FakeSnippetSearch([make_result("Best of 2021", "text")]),
                web=WebSearchRequest(mode=mode),
            )

        assert failed.value.sources == {"llm_web"}


class TestGatherStats:
    """gather_candidates folds the AI candidate sources' token/Exa spend into a passed-in GatherStats.

    Regression cover for a real gap: llm_web set the curator's `last_tokens` but nothing
    read it, so every AI-source run undercounted its cost. These lock the accounting down per source.
    """

    def test_native_web_tokens_are_recorded(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.side_effect = search_results(
            lambda title, mt, year=None: {
                "id": 77,
                "title": title,
                "genre_ids": [],
                "vote_average": 8.0,
            }
        )

        class _C(FakeCurator):
            supports_native_web_search = True
            last_tokens = 0

            def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
                self.last_tokens = 321
                self.last_output_tokens = 21
                return [{"title": "Native Pick", "year": 2020, "media": "movie"}]

        stats = GatherStats()
        gather_candidates(mock_tmdb, [seed(1)], sources=["llm_web"], curator=_C(), profile=web_profile(), stats=stats)
        assert stats.tokens_by_source == {"llm_web": 321}
        # Output is the part of that total billed at the higher rate, so it is kept apart.
        assert stats.output_tokens == 21
        assert stats.exa_searches == 0  # the native tool doesn't use Exa

    def test_exa_path_counts_a_search_and_its_completion_tokens(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.side_effect = search_results(
            lambda title, mt, year=None: {
                "id": 55,
                "title": title,
                "genre_ids": [],
                "vote_average": 7.0,
            }
        )
        search = FakeExtractingSearch([make_result("Best of 2021", "Exa Pick")], extracted("Exa Pick"))

        class _C(FakeCurator):
            supports_native_web_search = False
            last_tokens = 0

            def complete(self, system, user):
                self.last_tokens = 99
                self.last_output_tokens = 9
                return '[{"title": "Exa Pick", "year": 2021, "media": "movie"}]'

        stats = GatherStats()
        gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["llm_web"],
            curator=_C(),
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="exa"),
            stats=stats,
        )
        assert stats.tokens_by_source == {"llm_web": 99}
        assert stats.output_tokens == 9
        assert stats.exa_searches == 1  # the search request itself, billed per search

    def test_native_web_records_no_tokens_when_the_call_fails_after_an_earlier_one(self, mock_tmdb):
        mock_tmdb.genre_names.return_value = {}
        curator = AnthropicCurator("key")
        # This thread's previous call, another person's: the counts are one value per thread, not per curator.
        curator.last_tokens = 7800
        curator.last_output_tokens = 600
        curator._client = MagicMock()
        curator._client.messages.create.side_effect = _anthropic_down()

        stats = GatherStats()
        with pytest.raises(NoWorkingSource):
            gather_candidates(
                mock_tmdb, [seed(1)], sources=["llm_web"], curator=curator, profile=web_profile(), stats=stats
            )
        assert stats.tokens_by_source == {}
        assert stats.output_tokens == 0

    def test_exa_path_records_no_tokens_when_the_completion_fails_after_an_earlier_one(self, mock_tmdb):
        mock_tmdb.genre_names.return_value = {}
        search = FakeExtractingSearch([make_result("Best of 2021", "Exa Pick")], extracted("Exa Pick"))
        curator = AnthropicCurator("key")
        curator.last_tokens = 7800  # stale, as above
        curator._client = MagicMock()
        curator._client.messages.create.side_effect = _anthropic_down()

        stats = GatherStats()
        gather_candidates(
            mock_tmdb,
            [seed(1)],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="exa"),
            stats=stats,
        )
        assert stats.tokens_by_source == {}

    def test_tmdb_only_sources_record_no_ai_cost(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 1, "title": "S", "genre_ids": [], "vote_average": 7.0}]
        )
        stats = GatherStats()
        gather_candidates(mock_tmdb, [seed(1)], sources=["tmdb_similar"], stats=stats)
        assert stats.tokens_by_source == {} and stats.exa_searches == 0

    def test_add_tokens_ignores_zero_and_sums(self):
        stats = GatherStats()
        stats.add_tokens("curate", 0)  # a NullCurator / skipped call adds nothing
        assert stats.tokens_by_source == {}
        stats.add_tokens("curate", 5)
        stats.add_tokens("curate", 3)
        assert stats.tokens_by_source == {"curate": 8}


class TestTmdbAffinity:
    """TMDB's ordering is the similarity signal — pooling it away is what produced the bug where a
    medical drama's row filled with fantasy (beta.2 feedback)."""

    @staticmethod
    def _client(monkeypatch, recommendations: list[str], similar: list[str]):
        from shortlist.engine.clients.tmdb import TmdbClient

        client = TmdbClient.__new__(TmdbClient)
        pages = {
            "recommendations": [{"id": 100 + i, "name": t} for i, t in enumerate(recommendations)],
            "similar": [{"id": 200 + i, "name": t} for i, t in enumerate(similar)],
        }
        monkeypatch.setattr(type(client), "_get", lambda self, path, **kw: {"results": pages[path.rsplit("/", 1)[-1]]})
        return client

    def test_recommendations_outrank_similar_and_the_top_outranks_the_tail(self, monkeypatch):
        """Real shape of the reported case: /recommendations leads with medical dramas, /similar
        trails off into Torchwood."""
        client = self._client(
            monkeypatch,
            recommendations=["ER", "Chicago Med", "Grey's Anatomy", "Servant"],
            similar=["Presidio Med", "St. Elsewhere", "MDs", "Torchwood"],
        )

        ranked = client.suggestions(250307, MediaType.SHOW)

        by_title = {item.get("name"): affinity for item, affinity in ranked}
        assert by_title["ER"] > by_title["Servant"], "position within an endpoint must count"
        assert by_title["Presidio Med"] < by_title["ER"], "/similar is noisier than /recommendations"
        assert by_title["Torchwood"] == min(by_title.values())
        assert ranked[0][0].get("name") == "ER", "returned best-first"

    def test_a_title_in_both_lists_keeps_its_strongest_claim(self, monkeypatch):
        client = self._client(monkeypatch, recommendations=["Shared"], similar=["Shared"])
        monkeypatch.setattr(type(client), "_get", lambda self, path, **kw: {"results": [{"id": 7, "name": "Shared"}]})

        ranked = client.suggestions(1, MediaType.SHOW)

        assert len(ranked) == 1
        assert ranked[0][1] == 1.0, "the /recommendations claim beats the /similar one"

    def test_every_affinity_stays_in_range(self, monkeypatch):
        client = self._client(monkeypatch, recommendations=[f"R{i}" for i in range(20)], similar=[])

        assert all(0 < affinity <= 1.0 for _item, affinity in client.suggestions(1, MediaType.SHOW))


class TestGenreCoherence:
    """Position alone doesn't separate a medical drama from a fantasy series.

    TMDB tags The Pitt simply "Drama", and so is nearly everything it suggests — so genre OVERLAP
    discriminates nothing. What separates them is the genres a candidate has that the seed does not:
    Torchwood and The Sandman are also "Sci-Fi & Fantasy", and that is the entire difference.
    """

    DRAMA, SCIFI, MYSTERY, ACTION, REALITY = 18, 10765, 9648, 10759, 10764

    def test_a_candidate_inside_the_seeds_genres_is_untouched(self):
        # ER, Chicago Med, Grey's Anatomy — all plain "Drama", exactly like The Pitt.
        assert genre_coherence({self.DRAMA}, [self.DRAMA]) == 1.0

    def test_a_foreign_genre_costs_more_the_more_of_the_title_it_is(self):
        servant = genre_coherence({self.DRAMA}, [self.DRAMA, self.MYSTERY])
        torchwood = genre_coherence({self.DRAMA}, [self.SCIFI, self.ACTION, self.DRAMA])

        assert servant == 0.75  # one foreign genre in two
        assert torchwood == pytest.approx(2 / 3)  # two in three

    def test_it_never_drops_below_half(self):
        """It shades the ranking; it must not be able to veto a title on its own."""
        assert genre_coherence({self.DRAMA}, [self.SCIFI, self.REALITY]) == 0.5

    def test_no_genres_on_either_side_means_no_opinion(self):
        assert genre_coherence(set(), [self.DRAMA]) == 1.0
        assert genre_coherence({self.DRAMA}, []) == 1.0


class TestAffinityAcrossSources:
    """The cell that was wrong: a title found by BOTH a ranked and an unranked source.

    `Candidate.affinity` defaults to 1.0 meaning "no ranking information" — which is
    indistinguishable from a source claiming a perfect match. So a tail suggestion that
    `tmdb_discover` (sorted by popularity, i.e. exactly the well-known-but-unrelated titles) also
    returned had its measured position overwritten and sailed back to the top of the row, undoing
    the fix entirely for anyone who turned that source on.
    """

    TAIL_ID = 900

    def _gather(self, mock_tmdb, sources: list[str]):
        # One TMDB suggestion, deliberately at the bottom of /similar; discover returns the same id.
        mock_tmdb.suggestions.side_effect = lambda tid, mt: [
            ({"id": self.TAIL_ID, "title": "The Sandman", "genre_ids": [], "vote_average": 7.9}, 0.22)
        ]
        mock_tmdb.discover.side_effect = lambda mt, gids, **kw: [
            {"id": self.TAIL_ID, "title": "The Sandman", "genre_ids": [], "vote_average": 7.9}
        ]
        mock_tmdb.genre_ids_for.return_value = [18]
        pool = gather_candidates(mock_tmdb, [seed(1)], sources=sources)
        return next(c for c in pool if c.tmdb_id == self.TAIL_ID)

    def test_a_measured_position_survives_an_unranked_source_finding_it_too(self, mock_tmdb):
        ranked_only = self._gather(mock_tmdb, ["tmdb_similar"])
        both = self._gather(mock_tmdb, ["tmdb_similar", "tmdb_discover"])

        assert ranked_only.affinity == pytest.approx(0.22)
        assert both.affinity == pytest.approx(0.22), "an unranked source must not restore the neutral 1.0"
        assert both.sources == {"tmdb_similar", "tmdb_discover"}, "it still competes in both shares"

    def test_an_unranked_source_alone_stays_neutral(self, mock_tmdb):
        """discover has no list position to offer, so it must not be penalised for lacking one."""
        discover_only = self._gather(mock_tmdb, ["tmdb_discover"])

        assert discover_only.affinity == 1.0

    def test_two_seeds_keep_the_strongest_claim(self, mock_tmdb):
        mock_tmdb.genre_ids_for.return_value = [18]
        mock_tmdb.suggestions.side_effect = lambda tid, mt: [
            ({"id": self.TAIL_ID, "title": "T", "genre_ids": [], "vote_average": 7.0}, 0.3 if tid == 1 else 0.9)
        ]

        pool = gather_candidates(mock_tmdb, [seed(1), seed(2)], sources=["tmdb_similar"])

        assert next(c for c in pool if c.tmdb_id == self.TAIL_ID).affinity == pytest.approx(0.9)


class TestTheTraceReportsRealSearchCounts:
    """`queries` in the trace is a capped display sample (`_TRACE_SEEDS_SAMPLE`). The UI was counting
    it and presenting that as the number of searches, so a run that queried 30 seeds could report
    "searched 12" — the trace misstating the engine, which is the one thing it must never do."""

    def test_the_count_survives_the_sample_cap(self, mock_tmdb):
        seeds = [
            Seed(tmdb_id=i, title=f"Seed {i}", media_type=MediaType.MOVIE, weight=1.0)
            for i in range(_TRACE_SEEDS_SAMPLE + 8)
        ]
        mock_tmdb.suggestions.return_value = [({"id": 900, "title": "Out", "genre_ids": [], "vote_average": 7.0}, 1.0)]
        mock_tmdb.genre_names.return_value = {}
        stats = GatherStats()

        gather_candidates(mock_tmdb, seeds, sources=["tmdb_similar"], stats=stats)

        entry = next(s for s in stats.trace["sources"] if s["source"] == "tmdb_similar")
        assert len(entry["queries"]) == _TRACE_SEEDS_SAMPLE, "the sample cap should still apply"
        assert entry["searched"]["movie"] == len(seeds), (
            f"the trace under-reported searches: said {entry['searched']} for {len(seeds)} seeds"
        )


class TestTheWebSourceCanFillTheLargestRow:
    """`LLM_WEB_K` was a flat 20 while a row may be 40 (`MAX_ROW_SIZE`).

    It only bit in a non-default setup — `llm_web` enabled ALONE, on a row above 20 — but there it was
    the same shape as every other finding in this sweep: an invisible number quietly capping a visible
    one, with the row simply coming up short and nothing saying why.
    """

    def test_a_gather_asks_the_provider_for_enough_to_fill_the_largest_legal_row(self, mock_tmdb):
        """`k` must arrive at the completion. It is asked for in ONE call, so this is output tokens for extra
        titles — never extra requests."""
        quiet_tmdb(mock_tmdb)
        seen: dict[str, int] = {}

        class Curator(FakeCurator):
            supports_native_web_search = True
            last_tokens = 0

            def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
                seen["k"] = k
                return []

        gather_candidates(mock_tmdb, [seed(1)], sources=["llm_web"], curator=Curator(), profile=web_profile())

        assert seen["k"] == LLM_WEB_K >= MAX_ROW_SIZE


class TestOriginalLanguageIsCarried:
    """The request gate can only pick a bar if the candidate actually knows its language.

    It is free in every TMDB list response, so this costs nothing — but a title that arrives without
    one is judged as PREFERRED, so a source that quietly drops the field would raise nobody's bar and
    the whole feature would look like it simply does not work.
    """

    def test_a_tmdb_suggestion_carries_its_original_language(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 42, "title": "Kaiju", "genre_ids": [], "vote_average": 8.7, "original_language": "ja"}]
        )
        pool = gather_candidates(mock_tmdb, [seed(1)])
        assert next(c for c in pool if c.tmdb_id == 42).language == "ja"

    def test_a_discover_result_carries_it_too(self, mock_tmdb):
        """discover is the source that most needs it: it sorts by GLOBAL popularity with no language
        constraint, which is where most of the non-English pool comes from in the first place."""
        mock_tmdb.suggestions.side_effect = lambda tid, mt: []
        mock_tmdb.discover.side_effect = lambda mt, gids, **kw: [
            {"id": 77, "title": "Popular Elsewhere", "genre_ids": [], "vote_average": 8.4, "original_language": "ko"}
        ]
        pool = gather_candidates(mock_tmdb, [seed(1)], sources=["tmdb_discover"])
        assert next(c for c in pool if c.tmdb_id == 77).language == "ko"

    def test_a_missing_original_language_is_empty_not_none(self, mock_tmdb):
        """ "" is the unknown sentinel the gate tests against; None would raise on `.lower()` upstream
        and compare wrong downstream."""
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 42, "title": "No Language", "genre_ids": [], "vote_average": 8.0}]
        )
        pool = gather_candidates(mock_tmdb, [seed(1)])
        assert next(c for c in pool if c.tmdb_id == 42).language == ""

    def test_it_is_lowercased_at_the_boundary(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked(
            [{"id": 42, "title": "Shouty", "genre_ids": [], "vote_average": 8.0, "original_language": "JA"}]
        )
        pool = gather_candidates(mock_tmdb, [seed(1)])
        assert next(c for c in pool if c.tmdb_id == 42).language == "ja"


class TestStructuredExtractionPath:
    """Exa extracts the recommended titles server-side, so the curator picks from a title list
    rather than reading article prose. SearXNG can't, and keeps the prose path unchanged."""

    def _tmdb(self, mock_tmdb):
        mock_tmdb.suggestions.side_effect = lambda tid, mt: _ranked([])
        mock_tmdb.genre_names.return_value = {}
        mock_tmdb.search_all.side_effect = search_results(lambda title, mt, year=None: None)
        return mock_tmdb

    def _titles(self, *names):
        return [TitleCandidate(title=n, year=2023, media="movie") for n in names]

    def _gather(self, mock_tmdb, search, curator, cache=None, seeds=None):
        return gather_candidates(
            mock_tmdb,
            seeds or [seed(1, "Dune")],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="exa", cache=cache or DictCache()),
        )

    def test_the_curator_is_given_the_extracted_titles_not_the_article_prose(self, mock_tmdb):
        """The whole point of the structured path: ~20 tokens a candidate instead of an 800-character
        block, so the cap stops rationing which seeds the curator ever sees."""
        self._tmdb(mock_tmdb)
        search = FakeExtractingSearch(
            [make_result("An article", "a very long article body about many films")],
            self._titles("Silo", "Counterpart"),
        )
        curator = TextCurator("[]")
        self._gather(mock_tmdb, search, curator)

        prompt = curator.last_user
        assert "Silo" in prompt and "Counterpart" in prompt
        assert "a very long article body" not in prompt

    def test_it_falls_back_to_prose_when_extraction_comes_back_empty(self, mock_tmdb):
        """A mode that declines to synthesise, or a shape change at the provider, must degrade to the
        path that shipped before this — never to an empty source."""
        self._tmdb(mock_tmdb)
        search = FakeExtractingSearch([make_result("An article", "article body text")], [])
        curator = TextCurator("[]")
        self._gather(mock_tmdb, search, curator)

        assert "article body text" in curator.last_user

    def test_a_title_found_by_several_seeds_is_listed_once(self, mock_tmdb):
        """Ten seeds asking "what to watch after X" name a lot of the same titles, and a prompt that
        lists Silo nine times spends its budget saying one thing."""
        self._tmdb(mock_tmdb)
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Silo"))
        curator = TextCurator("[]")
        self._gather(mock_tmdb, search, curator, seeds=[seed(1, "Dune"), seed(2, "Arrival")])

        assert curator.last_user.count("Silo") == 1

    def test_a_thin_result_is_cached_briefly_and_a_rich_one_for_the_full_ttl(self, mock_tmdb):
        """Both extremes cost something, so the TTL is the dial rather than a yes/no.

        Caching a thin draw for the full term serves a dud to every user who watched that title, and
        the provider is measurably variable — three identical calls returned 36, 45 and 38 usable
        titles. But NOT caching it bills a fresh search for every user, every night, forever, for any
        seed that genuinely has little written about it. A day covers one nightly run across the
        roster.

        Asserted against the constants, not against literals: the full TTL is a freshness/cost dial
        that gets retuned (14 days -> 7 on 2026-09-05), and this test is about the RELATIONSHIP
        between the two TTLs, which must hold at every setting. The value itself is pinned where it
        makes a promise to the owner — `test_cache_prune.py::TestCacheTtlIsVisibleToTheOwner`.
        """
        self._tmdb(mock_tmdb)
        cache = DictCache()
        thin = FakeExtractingSearch([make_result("a", "b")], self._titles("Silo"))  # 1 < the floor
        self._gather(mock_tmdb, thin, TextCurator("[]"), cache=cache)
        assert cache.ttls["websearch2:exa:movie:1"] == _THIN_CACHE_TTL_S

        cache = DictCache()
        rich = FakeExtractingSearch([make_result("a", "b")], self._titles("Silo", "Devs", "Counterpart"))
        self._gather(mock_tmdb, rich, TextCurator("[]"), cache=cache)
        assert cache.ttls["websearch2:exa:movie:1"] == WEB_SEARCH_CACHE_TTL_S
        assert _THIN_CACHE_TTL_S < WEB_SEARCH_CACHE_TTL_S, "a thin draw must never outlive a rich one"

    def test_the_seed_is_never_offered_back_as_a_recommendation(self, mock_tmdb):
        """An article headed "shows like Severance" names Severance, and the extraction lists it.

        Caught by running the real thing against live Exa: the curator proposed Severance to someone
        whose seed it was. The row never shows it — already-watched titles are dropped further down —
        but it burns one of the k proposal slots and reads as a bogus suggestion in the run trace.
        """
        self._tmdb(mock_tmdb)
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Dune", "Silo", "Devs", "From"))
        curator = TextCurator("[]")
        self._gather(mock_tmdb, search, curator, seeds=[seed(1, "Dune")])

        prompt = curator.last_user
        assert "Silo" in prompt  # the others survive
        assert "\n- Dune" not in prompt  # the seed does not

    def test_a_cached_entry_carries_both_shapes(self, mock_tmdb):
        """One request returns snippets AND titles, so the cache stores both — a reader must not have
        to know which backend wrote the entry."""
        self._tmdb(mock_tmdb)
        cache = DictCache()
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Silo", "Devs", "From"))
        self._gather(mock_tmdb, search, TextCurator("[]"), cache=cache)

        stored = json.loads(cache.store["websearch2:exa:movie:1"])
        assert [t["title"] for t in stored["titles"]] == ["Silo", "Devs", "From"]
        assert stored["results"][0]["title"] == "a"

    def test_searxng_still_takes_the_prose_path(self, mock_tmdb):
        """It is a metasearch proxy with no synthesis of its own; the source branches on the provider,
        not on a setting."""
        self._tmdb(mock_tmdb)
        search = FakeSnippetSearch([make_result("An article", "article body text")])
        curator = TextCurator("[]")
        gather_candidates(
            mock_tmdb,
            [seed(1, "Dune")],
            sources=["llm_web"],
            curator=curator,
            profile=web_profile(),
            search=search,
            web=WebSearchRequest(mode="searxng", cache=DictCache()),
        )
        assert "article body text" in curator.last_user

    def test_one_failing_seed_does_not_lose_the_other_seeds(self, mock_tmdb):
        """Exa's deeper modes run ~10s against a 100s ceiling at its CDN, and a request that exceeds
        it returns an HTML 524 — seen repeatedly while measuring. Left to raise, that single response
        disables `llm_web` for the whole user and discards every seed that already searched fine."""
        self._tmdb(mock_tmdb)

        class _FlakySearch(FakeExtractingSearch):
            def search_detailed(self, query, *, num_results=8):
                if "Dune" in query:
                    raise RuntimeError("524 Origin Time-out")
                return super().search_detailed(query, num_results=num_results)

        search = _FlakySearch([make_result("a", "b")], self._titles("Silo", "Devs", "From"))
        curator = TextCurator("[]")
        self._gather(mock_tmdb, search, curator, seeds=[seed(1, "Dune"), seed(2, "Arrival")])

        assert "Silo" in curator.last_user  # Arrival's results still reached the curator

    def test_every_seed_failing_is_reported_as_a_failed_source(self, mock_tmdb):
        """Tolerating one dead seed must not quietly tolerate a dead backend — an empty return would
        read as "the web had nothing to suggest", and the caller's every-source-failed check exists
        precisely to make that loud."""
        self._tmdb(mock_tmdb)

        class _DeadSearch(FakeExtractingSearch):
            def search_detailed(self, query, *, num_results=8):
                raise RuntimeError("524 Origin Time-out")

        with pytest.raises(RuntimeError, match="every candidate source failed"):
            gather_candidates(
                mock_tmdb,
                [seed(1, "Dune")],
                sources=["llm_web"],
                curator=TextCurator("[]"),
                profile=web_profile(),
                search=_DeadSearch([make_result("a", "b")], self._titles("Silo")),
                web=WebSearchRequest(mode="exa", cache=DictCache()),
            )

    def test_a_proposal_naming_a_seed_is_dropped(self, mock_tmdb):
        """The model proposes already-watched titles even when told not to, and even when they were
        stripped from the list it was shown — it fills them in from its own knowledge.

        Caught on a live 30-seed run: 6 of 40 proposals were seeds (Ted Lasso, Reacher, Slow Horses,
        Mr. Robot, The Capture, Star Trek: Strange New Worlds). Nothing broken reached a row, because
        watched titles are dropped downstream, but a seventh of the k the model was asked for was
        spent on titles that could never be used.
        """
        self._tmdb(mock_tmdb)
        reply = '[{"title": "Dune", "year": 2021, "media": "movie"}, {"title": "Silo", "year": 2023, "media": "show"}]'
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Silo", "Devs", "From"))
        stats = GatherStats()
        out = web_recommendations(
            TextCurator(reply),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )
        assert [t["title"] for t in out] == ["Silo"]  # the seed is gone, the real suggestion stays
        assert stats.trace["web"]["already_watched"] == 1
        assert stats.trace["web"]["proposed"] == ["Silo (2023) [show]"]  # the trace shows what was used

    def test_a_native_curator_gets_the_same_filter(self, mock_tmdb):
        """Native providers never see a candidate list at all, so this is their only guard."""
        self._tmdb(mock_tmdb)

        class _Native(FakeCurator):
            supports_native_web_search = True
            last_tokens = 0

            def recommend_web(self, profile, seeds, k, *, guidance=None, taste=None):
                return [
                    {"title": "Dune", "year": 2021, "media": "movie"},
                    {"title": "Mr. Robot", "year": 2015, "media": "show"},
                    {"title": "Silo", "media": "show"},
                ]

        stats = GatherStats()
        # Watched but NOT a seed of this pool. Pools carry their own seed subset, so filtering on
        # seeds alone left exactly this case leaking on the live re-run.
        profile = SimpleNamespace(history=[SimpleNamespace(title="Mr. Robot")])
        out = web_recommendations(
            _Native(), None, WebSearchRequest(mode="native"), profile, [seed(1, "Dune")], 5, stats
        )
        assert [t["title"] for t in out] == ["Silo"]


class TestAnUnparseableReplyIsDiagnosable:
    """Two replies on a large production server 2026-09-06 could not be parsed, and the log recorded only that fact.

    The seed's candidates are gone either way; what matters is being able to tell WHICH failure it
    was, because they have different fixes: a refusal ("I can't help with that"), a truncated
    response, or a provider wrapping the array in a key we do not unwrap.

    Uses a loguru sink, not `caplog`: this codebase logs through loguru, which does not propagate to
    the stdlib handlers pytest captures — `caplog.text` is empty here however loud the line is.
    """

    def test_the_reply_is_logged_when_it_cannot_be_parsed(self):
        text = _warnings(lambda: parse_web_titles("I'm sorry, I can't help with that request.", 10))
        assert "could not parse" in text
        assert "can't help with that" in text, "the reply itself is the diagnosis"

    def test_an_empty_reply_is_visibly_empty_rather_than_looking_like_a_missing_log(self):
        """`repr` on purpose. The parser strips before it gets here, so a whitespace-only reply
        arrives as the empty string — printed bare that is nothing at all, and the log line reads as
        truncated rather than as "the model said nothing", which is the actual diagnosis."""
        text = _warnings(lambda: parse_web_titles("   ", 10))
        assert "''" in text
        assert "0 chars" in text

    def test_a_very_long_reply_is_truncated(self):
        """A reply can be thousands of tokens; the log must stay readable."""
        text = _warnings(lambda: parse_web_titles("z" * 5000, 10))
        assert "\u2026" in text
        assert len(text) < 2000

    @staticmethod
    def _fenced_array_then_bracketed_prose() -> str:
        items = ",\n".join(f'  {{"title": "Synthetic Title {n}", "year": 2020, "media": "movie"}}' for n in range(40))
        return f"```json\n[\n{items}\n]\n```\nNote: Example Title (2020) [movie] was left out."

    @staticmethod
    def _unescaped_quote() -> str:
        # Bare strings, not objects: nothing in it is a flat `{...}` entry, so salvage recovers nothing.
        items = ",\n".join(f'  "Synthetic Title {n} (2020)"' for n in range(40))
        return f'[\n{items},\n  "The "Quoted" One (2020)"\n]'

    def test_a_fenced_array_followed_by_bracketed_prose_parses(self):
        """The hypothesised production defect: the old first-`[` to last-`]` slice swallowed the prose."""
        out = parse_web_titles(self._fenced_array_then_bracketed_prose(), 100)
        assert [it["title"] for it in out] == [f"Synthetic Title {n}" for n in range(40)]

    def test_the_log_shows_the_tail_and_the_decode_error_position_when_parsing_fails(self):
        reply = self._unescaped_quote()
        with pytest.raises(json.JSONDecodeError) as expected:
            json.loads(reply)
        text = _warnings(lambda: parse_web_titles(reply, 100))

        assert "could not parse" in text and repr(reply[:50])[1:-1] in text, "the existing preview stays"
        assert f"{len(reply)} chars" in text
        assert f"char {expected.value.pos}" in text
        assert expected.value.msg in text
        assert reply[-200:] in text or repr(reply[-200:])[1:-1] in text, "the tail is where the defect hides"
        assert "Quoted" in text, "the context around the error position is shown"

    def test_a_broken_array_followed_by_bracketed_prose_reports_the_arrays_error(self):
        broken = self._unescaped_quote()
        reply = f"```json\n{broken}\n```\nNote: Example Title (2020) [movie] was left out."
        with pytest.raises(json.JSONDecodeError) as expected:
            json.loads(broken)
        text = _warnings(lambda: parse_web_titles(reply, 100))

        assert "could not parse" in text
        assert f"char {expected.value.pos + len('```json' + chr(10))} of" in text
        assert "was left out." in text

    def test_the_unparsed_reply_is_kept_in_the_trace_when_parsing_fails(self):
        reply = self._unescaped_quote()
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor", "Shogun"))
        stats = GatherStats()

        out = web_recommendations(
            TextCurator(reply),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )

        assert stats.trace["web"]["unparsed_reply"] == reply
        assert stats.trace["web"]["unpicked"] == "the model returned no usable titles"
        assert "Andor" in stats.trace["web"]["rag_user"], "the prompt behind a bad reply must be readable"
        assert stats.trace["web"]["rag_system"]
        assert out == [
            {"title": "Andor", "year": 2020, "media": "movie"},
            {"title": "Shogun", "year": 2020, "media": "movie"},
        ]

    def test_a_huge_unparsed_reply_is_kept_capped_with_its_original_length(self):
        reply = "z" * 50_000
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))
        stats = GatherStats()

        web_recommendations(
            TextCurator(reply),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )

        kept = stats.trace["web"]["unparsed_reply"]
        assert kept.startswith("z" * 20_000)
        assert kept[20_000:] == "\n… [truncated; reply was 50000 characters]"

    def test_a_parsed_reply_leaves_no_unparsed_reply_in_the_trace(self):
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))
        stats = GatherStats()

        web_recommendations(
            TextCurator('[{"title": "Shogun", "year": 2024, "media": "show"}]'),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )

        assert "unparsed_reply" not in stats.trace["web"]

    def test_a_legitimately_empty_list_is_not_recorded_as_unparsed(self):
        search = FakeExtractingSearch([make_result("a", "b")], self._titles("Andor"))
        stats = GatherStats()

        web_recommendations(
            TextCurator("[]"),
            search,
            WebSearchRequest(mode="exa", cache=DictCache()),
            web_profile(),
            [seed(1, "Dune")],
            5,
            stats,
        )

        assert "unparsed_reply" not in stats.trace["web"]

    def _titles(self, *names):
        return [TitleCandidate(title=n, year=2020, media="movie") for n in names]
