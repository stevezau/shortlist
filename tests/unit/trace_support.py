"""A fake web search and result builder for the trace tests."""

from __future__ import annotations

from shortlist.engine.clients.search import SearchResult


def make_result(title: str, text: str = "") -> SearchResult:
    return SearchResult(title=title, url="https://example.com", text=text)


class _FakeSearch:
    name = "exa"
    cache_identity = "exa"
    results_per_query = 10

    def __init__(self, results):
        self._results = results
        self.queries: list[str] = []

    def search(self, query, *, num_results=8):
        self.queries.append(query)
        return self._results
