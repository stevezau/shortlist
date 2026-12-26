"""A fake server whose rows an ordinary run already built, for tests of a refresh after a watch."""

from __future__ import annotations

import re
from dataclasses import replace

from shortlist.engine.models import MediaType, RowSpec
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.themes.themes import RowLimits, ThemePick, ThemeSpec
from tests.integration.engine.engine_vs_fake_support import EngineConfig, _watch, clients, engine_ctx, roster

#: Group codes as the server would have issued them, so rows carry their group labels.
CODES = {201: 5, 202: 9, 203: 17, 555000001: 33}

_ALLOWED = (
    ("PUT", re.compile(r"/library/(collections|metadata)/\d+/items(/\d+/move)?$")),
    ("DELETE", re.compile(r"/library/(collections|metadata)/\d+/items/\d+$")),
    ("PUT", re.compile(r"/library/(collections|metadata)/\d+/prefs$")),
    ("PUT", re.compile(r"/library/sections/\d+/all$")),
)

AGENT = ThemeSpec(
    slug="agent",
    name="Right now",
    emoji=None,
    media=(MediaType.MOVIE,),
    tags=(),
    genres=(),
    excluded_genres=(),
    collections=(),
    picks=tuple(ThemePick(9000 + i, MediaType.MOVIE, "ai", "In the news") for i in range(20, 31)),
    rules=RowLimits(),
    min_votes=None,
)

ROWS = {
    "hand_sorted": RowSpec(slug="picked", name_template="", size=6),
    "plex_sorted": RowSpec(slug="ranked", name_template="Ranked", size=6, sorted_by="plex", pick_order="rating"),
    "hide_watched": RowSpec(
        slug="unseen", name_template="Unseen", size=6, sorted_by="plex", pick_order="rating", hide_watched=True
    ),
    "shared": RowSpec(slug="popular", name_template="Popular here", size=6, shared=True),
    "agent": RowSpec(slug="news", name_template="{theme}", size=5, shared=True, agent="everyone", theme=AGENT),
}


def labels_of(collection) -> set[str]:
    return {label.lower() for label in collection.labels}


class BuiltServer:
    """A fake server with `rows` already built by an ordinary run."""

    def __init__(self, fakes, rows: list[RowSpec]) -> None:
        self.state, pms_url, _ = fakes
        self.pms_url = pms_url
        _watch(self.state, 202, 301)
        _watch(self.state, 202, 101)
        self.config = EngineConfig(row_size=6, min_history=5, candidates_pre_rank=40, max_seeds=12, rows=rows)
        report, self.users = self._run(self.config, {})
        assert report.ok, [(u.username, u.error) for u in report.users]
        self.state.writes.clear()

    def _run(self, config, just_watched):
        plex, plextv = clients(self.state, self.pms_url)
        ctx = engine_ctx(self.state, plex, plextv, config)
        ctx.just_watched = just_watched
        ctx.group_codes = dict(CODES)
        users = roster(plextv)
        return engine_run(ctx, users), users

    def refresh(self, targets: set[tuple[str, str]], just_watched=None, **config):
        config = replace(self.config, contents_only=True, refresh_targets=frozenset(targets), **config)
        return self._run(config, just_watched or {})[0]

    def rows(self, label: str) -> list:
        return [c for c in self.state.collections.values() if label in labels_of(c)]

    def assert_only_contents_written(self) -> None:
        for server, method, path, query in self.state.writes:
            assert server == "pms", f"a plex.tv write: {method} {path}"
            assert any(method == m and p.search(path) for m, p in _ALLOWED), f"{method} {path} {query}"
            if path.endswith("/all"):
                assert set(query) <= {"type", "id", "title.value", "title.locked", "X-Plex-Token"}, query
            if path.endswith("/prefs"):
                assert set(query) <= {"collectionSort", "X-Plex-Token"}, query
