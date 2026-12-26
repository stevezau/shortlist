"""A refresh after a watch against the fake servers: what it writes, read from their write log, and what it never
writes."""

from __future__ import annotations

import copy
import re
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from shortlist.engine.clients.plex_guard import ContentsOnlyRefused
from shortlist.engine.models import MediaType, RowSpec, WatchedItem
from shortlist.engine.pipeline import run as engine_run
from shortlist.engine.themes.themes import RowLimits, ThemePick, ThemeSpec
from tests.integration.engine.engine_vs_fake_support import EngineConfig, _watch, clients, engine_ctx, roster
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import fakes as fakes
from tests.log_support import captured_messages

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


def _labels(collection) -> set[str]:
    return {label.lower() for label in collection.labels}


class _Server:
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
        return [c for c in self.state.collections.values() if label in _labels(c)]

    def assert_only_contents_written(self) -> None:
        for server, method, path, query in self.state.writes:
            assert server == "pms", f"a plex.tv write: {method} {path}"
            assert any(method == m and p.search(path) for m, p in _ALLOWED), f"{method} {path} {query}"
            if path.endswith("/all"):
                assert set(query) <= {"type", "id", "title.value", "title.locked", "X-Plex-Token"}, query
            if path.endswith("/prefs"):
                assert set(query) <= {"collectionSort", "X-Plex-Token"}, query


def _just_watched(state, rating_key: int) -> WatchedItem:
    movie = state.movies[rating_key]
    return WatchedItem(
        title=movie.title,
        media_type=MediaType.MOVIE,
        watched_at=datetime.now(UTC),
        tmdb_id=movie.tmdb_id,
        year=movie.year,
        rating_key=rating_key,
    )


def _members(server: _Server, collection) -> list[int]:
    return list(server.state.members(collection))


@pytest.mark.parametrize("kind", ["hand_sorted", "plex_sorted", "hide_watched"])
def test_a_persons_refresh_writes_only_their_rows_contents_and_drops_what_they_just_finished(fakes, kind):
    row = ROWS[kind]
    server = _Server(fakes, [row])
    [before] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    finished = _members(server, before)[0]
    others = copy.deepcopy([c for c in server.state.collections.values() if "shortlist_sarah" not in _labels(c)])
    labels = {c.rating_key: _labels(c) for c in server.state.collections.values()}
    count = len(server.state.collections)

    with captured_messages("INFO") as lines:
        report = server.refresh({("sarah", row.slug)}, {"sarah": [_just_watched(server.state, finished)]})

    assert report.ok, [(u.username, u.error) for u in report.users]
    assert [u.slug for u in report.users] == ["sarah"]
    assert server.state.writes, "the refresh wrote nothing"
    server.assert_only_contents_written()
    assert finished not in _members(server, server.state.collections[before.rating_key])
    assert len(server.state.collections) == count
    assert {c.rating_key: _labels(c) for c in server.state.collections.values()} == labels
    assert [c for c in server.state.collections.values() if "shortlist_sarah" not in _labels(c)] == others
    print("\n".join(line for line in lines if "refresh" in line))


@pytest.mark.parametrize("kind", ["shared", "agent"])
def test_a_shared_rows_refresh_writes_only_its_contents_and_never_says_what_was_watched(fakes, kind):
    row = ROWS[kind]
    server = _Server(fakes, [row])
    [shared] = [c for c in server.rows(f"shortlist__shared_{row.slug}") if c.section_id == 1]
    _watch(server.state, 201, 120)
    _watch(server.state, 202, 120)
    finished = server.state.movies[120]

    report = server.refresh({("", row.slug)}, {"sarah": [_just_watched(server.state, 120)]})

    assert report.ok, [(u.username, u.error) for u in report.users]
    server.assert_only_contents_written()
    [built] = report.users
    assert built.slug == f"shared_{row.slug}"
    assert "sarah" not in server.state.collections[shared.rating_key].title.lower()
    assert finished.title not in server.state.collections[shared.rating_key].title
    assert all("sarah" not in p.reason and finished.title not in p.reason for p in built.picks)


def test_a_person_whose_row_does_not_exist_gets_nothing(fakes):
    server = _Server(fakes, [ROWS["hand_sorted"]])
    server.config = replace(server.config, rows=[ROWS["hand_sorted"], ROWS["plex_sorted"]])

    report = server.refresh({("sarah", "ranked")})

    assert server.state.writes == []
    assert "not in Movies yet" in report.users[0].left_alone["ranked"]


@pytest.mark.parametrize("prefix", ["shortlistgroup_", "shortlist_sarah"])
def test_a_row_missing_a_hiding_label_is_not_written(fakes, prefix):
    server = _Server(fakes, [ROWS["hand_sorted"]])
    for collection in server.rows("shortlist_sarah"):
        stripped = next(label for label in collection.labels if label.lower().startswith(prefix))
        collection.labels.remove(stripped)

    report = server.refresh({("sarah", "picked")}, {"sarah": [_just_watched(server.state, 111)]})

    assert server.state.writes == []
    assert report.users[0].left_alone["picked"]


def test_a_dry_run_refresh_writes_nothing(fakes):
    server = _Server(fakes, [ROWS["hand_sorted"]])

    server.refresh({("sarah", "picked")}, dry_run=True)

    assert server.state.writes == []


def test_a_crash_half_way_leaves_a_labelled_row_with_titles_in_it(fakes, monkeypatch):
    server = _Server(fakes, [ROWS["hand_sorted"]])
    [before] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    labels = _labels(before)
    finished = _members(server, before)[0]

    def boom(*args, **kwargs):
        raise RuntimeError("the server went away")

    monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient.order_collection", boom)

    report = server.refresh({("sarah", "picked")}, {"sarah": [_just_watched(server.state, finished)]})

    assert report.users[0].status == "error"
    server.assert_only_contents_written()
    after = server.state.collections[before.rating_key]
    assert _labels(after) == labels
    assert _members(server, after)


def test_the_guard_refuses_every_other_write_before_it_is_sent(fakes):
    server = _Server(fakes, [ROWS["hand_sorted"]])
    plex, plextv = clients(server.state, server.pms_url)
    plex.contents_only()
    plextv.refuse_filter_writes()
    [found] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    collection = plex._server.fetchItem(found.rating_key)
    section = plex.sections()[0]
    item = plex._server.fetchItem(101)
    plex.allow_contents(found.rating_key)

    attempts = [
        collection.delete,
        lambda: collection.addLabel("anyone"),
        lambda: collection.removeLabel("shortlist_sarah"),
        lambda: section.createCollection("Another", items=[item]),
        lambda: collection.editAdvanced(collectionMode=0),
        lambda: collection.editSummary("who watched what"),
        lambda: collection.visibility().updateVisibility(shared=True),
        item.markPlayed,
        lambda: plextv.update_user_filters(202, {"filterMovies": ""}),
    ]
    for attempt in attempts:
        with pytest.raises(ContentsOnlyRefused):
            attempt()

    assert server.state.writes == []


def test_reading_as_another_account_can_write_nothing(fakes):
    server = _Server(fakes, [ROWS["hand_sorted"]])
    plex, _ = clients(server.state, server.pms_url)
    theirs = plex.as_account(plex._token)
    [found] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]

    with pytest.raises(ContentsOnlyRefused):
        theirs._server.fetchItem(found.rating_key).editTitle("Renamed")

    assert server.state.writes == []


def test_the_guard_refuses_a_collection_no_label_check_allowed(fakes):
    server = _Server(fakes, [ROWS["hand_sorted"]])
    plex, _ = clients(server.state, server.pms_url)
    plex.contents_only()
    [found] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    collection = plex._server.fetchItem(found.rating_key)

    with pytest.raises(ContentsOnlyRefused):
        collection.editTitle("Renamed")

    assert server.state.writes == []
