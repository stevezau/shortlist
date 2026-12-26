"""Fakes shared by the candidate-gathering test files.

The two search fakes mirror the two shapes a real provider has: SearXNG answers snippets through
``search_status`` and extracts nothing; Exa answers ``search_detailed`` with titles as well. A fake that is
neither would send a test down a path its provider never takes.
"""

from types import SimpleNamespace

from shortlist.engine.clients.search import SearchResult, TitleCandidate
from shortlist.engine.models import MediaType, Seed
from shortlist.engine.picking.candidates import WebSearchRequest, gather_candidates
from shortlist.engine.picking.taste import TastePrompt


def make_result(title: str, text: str = "") -> SearchResult:
    return SearchResult(title=title, url="https://example.com", text=text)


def extracted(*names: str, year: int = 2020, media: str = "movie") -> list[TitleCandidate]:
    return [TitleCandidate(title=name, year=year, media=media) for name in names]


def web_profile() -> SimpleNamespace:
    """A minimal profile for the llm_web path — only `.history` is read (by taste_summary)."""
    return SimpleNamespace(history=[])


def seed(tmdb_id: int, title: str = "Seed", media: MediaType = MediaType.MOVIE, weight: float = 1.0) -> Seed:
    return Seed(tmdb_id=tmdb_id, title=title, media_type=media, weight=weight)


def search_results(find):
    """A ``tmdb.search_all`` answering each title with the one result ``find(title, media)`` names, if any."""
    return lambda title, media: [hit] if (hit := find(title, media)) else []


def quiet_tmdb(mock_tmdb, resolved: dict[str, dict] | None = None):
    """A TMDB with no similar titles and no genres, whose title search finds only what ``resolved`` names."""
    mock_tmdb.suggestions.side_effect = lambda tid, mt: []
    mock_tmdb.genre_names.return_value = {}
    mock_tmdb.search_all.side_effect = search_results(lambda title, mt, year=None: (resolved or {}).get(title))
    return mock_tmdb


class DictCache:
    """An in-memory Cache (get/set) that also records each TTL.

    How long a thin or failed search is kept is a decision with a cost at both extremes, so tests assert the
    TTL rather than only that something was stored.
    """

    def __init__(self):
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int] = {}

    def get(self, key):
        return self.store.get(key)

    def set(self, key, value, ttl_s):
        self.store[key] = value
        self.ttls[key] = ttl_s


def _for_query(answers, query: str) -> list:
    """``answers`` as given when it is a list; when keyed by watched title, the entry ``query`` is about."""
    if isinstance(answers, dict):
        return list(next((found for watched, found in answers.items() if watched in query), []))
    return list(answers)


class FakeSnippetSearch:
    """SearXNG-shaped: snippets only, read through ``search_status``. Records every query and result count."""

    def __init__(self, results=(), *, name: str = "searxng", results_per_query: int = 10):
        self._results = results
        self.name = name
        self.results_per_query = results_per_query
        self.cache_identity = name
        self.queries: list[str] = []
        self.counts: list[int] = []

    def search(self, query, *, num_results=8):
        self.queries.append(query)
        self.counts.append(num_results)
        return _for_query(self._results, query)

    def search_status(self, query, *, num_results=8):
        """No engine reported as failing."""
        return self.search(query, num_results=num_results), []


class FakeExtractingSearch:
    """Exa-shaped: ``search_detailed`` returns the snippets and the titles extracted from them.

    ``titles`` and ``results`` are each one list for every query, or a dict keyed by watched title.
    """

    def __init__(self, results=None, titles=(), *, name: str = "exa", results_per_query: int = 10):
        self._results = [make_result("An article", "body")] if results is None else results
        self._titles = titles
        self.name = name
        self.results_per_query = results_per_query
        self.cache_identity = name
        self.queries: list[str] = []
        self.counts: list[int] = []

    def search(self, query, *, num_results=8):
        self.queries.append(query)
        self.counts.append(num_results)
        return _for_query(self._results, query)

    def search_detailed(self, query, *, num_results=8):
        return self.search(query, num_results=num_results), _for_query(self._titles, query)


class FakeCurator:
    """What the engine reads off any curator before and after a call, as a provider's curator declares it."""

    name = "fake"
    supports_native_web_search = False
    can_complete = True
    last_tokens = 0
    last_output_tokens = 0


class TextCurator(FakeCurator):
    """A curator with no native web search (like Ollama): only ``complete`` powers llm_web."""

    def __init__(self, reply: str = "[]"):
        self.reply = reply
        self.complete_calls = 0
        self.last_system = ""
        self.last_user = ""  # the prompt, so a test can assert what the model was actually shown

    def complete(self, system, user):
        self.complete_calls += 1
        self.last_system, self.last_user = system, user
        return self.reply


class NativeCurator(TextCurator):
    """A curator with a native web-search tool (like Claude). Records what ``recommend_web`` was handed."""

    supports_native_web_search = True

    def __init__(self, recs: list[dict] | None = None):
        super().__init__()
        self.recs = recs or []
        self.recommend_calls = 0
        self.seeds: list[Seed] = []
        self.kwargs: dict = {}  # the last call's
        self.calls: list[dict] = []

    def recommend_web(self, profile, seeds, k, **kwargs):
        self.recommend_calls += 1
        self.seeds = list(seeds)
        self.kwargs = kwargs
        self.calls.append(kwargs)
        return [dict(rec) for rec in self.recs]


TASTE = TastePrompt("What this person has watched. TASTE-MARKER", True)


def _gather(mock_tmdb, search, curator, seeds, stats, *, cache=None, **web):
    return gather_candidates(
        quiet_tmdb(mock_tmdb),
        seeds,
        sources=["llm_web"],
        curator=curator,
        profile=SimpleNamespace(history=[]),
        search=search,
        web=WebSearchRequest(mode="exa", cache=cache or DictCache(), **web),
        stats=stats,
    )


def _by_watch(found: dict[str, list[str]]) -> FakeExtractingSearch:
    """An Exa whose extracted titles depend on which watched title the query is about."""
    return FakeExtractingSearch(titles={watched: extracted(*names) for watched, names in found.items()})
