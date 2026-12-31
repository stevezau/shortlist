"""A refresh after a watch against the fake servers: what it writes, read from their write log, and what it never
writes."""

from __future__ import annotations

import copy
from dataclasses import replace
from datetime import UTC, datetime

import pytest
import requests

from shortlist.engine.clients.plex_guard import ContentsGuard, ContentsOnlyRefused
from shortlist.engine.clients.plex_pms import CollectionRejectedItems, PlexClient
from shortlist.engine.models import MediaType, WatchedItem
from tests.integration.engine.contents_only_support import ROWS, BuiltServer, labels_of
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import _watch, clients
from tests.integration.engine.engine_vs_fake_support import fakes as fakes
from tests.log_support import captured_messages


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


def _members(server: BuiltServer, collection) -> list[int]:
    return list(server.state.members(collection))


@pytest.mark.parametrize("kind", ["hand_sorted", "plex_sorted", "hide_watched"])
def test_a_persons_refresh_writes_only_their_rows_contents_and_drops_what_they_just_finished(fakes, kind):
    row = ROWS[kind]
    server = BuiltServer(fakes, [row])
    [before] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    finished = _members(server, before)[0]
    others = copy.deepcopy([c for c in server.state.collections.values() if "shortlist_sarah" not in labels_of(c)])
    labels = {c.rating_key: labels_of(c) for c in server.state.collections.values()}
    count = len(server.state.collections)

    with captured_messages("INFO") as lines:
        report = server.refresh({("sarah", row.slug)}, {"sarah": [_just_watched(server.state, finished)]})

    assert report.ok, [(u.username, u.error) for u in report.users]
    assert [u.slug for u in report.users] == ["sarah"]
    assert server.state.writes, "the refresh wrote nothing"
    server.assert_only_contents_written()
    assert finished not in _members(server, server.state.collections[before.rating_key])
    assert len(server.state.collections) == count
    assert {c.rating_key: labels_of(c) for c in server.state.collections.values()} == labels
    assert [c for c in server.state.collections.values() if "shortlist_sarah" not in labels_of(c)] == others
    print("\n".join(line for line in lines if "refresh" in line))


@pytest.mark.parametrize("kind", ["shared", "agent"])
def test_a_shared_rows_refresh_writes_only_its_contents_and_never_says_what_was_watched(fakes, kind):
    row = ROWS[kind]
    server = BuiltServer(fakes, [row])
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
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])
    server.config = replace(server.config, rows=[ROWS["hand_sorted"], ROWS["plex_sorted"]])

    report = server.refresh({("sarah", "ranked")})

    assert server.state.writes == []
    assert "not in Movies yet" in report.users[0].left_alone["ranked"]


@pytest.mark.parametrize(("kind", "write"), [("hand_sorted", "set_items"), ("plex_sorted", "set_smart_items")])
def test_a_row_plex_refuses_new_titles_for_is_left_alone_and_the_refresh_carries_on(fakes, monkeypatch, kind, write):
    row = ROWS[kind]
    server = BuiltServer(fakes, [row])
    [before] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    held = _members(server, before)

    def refuse(*_args, **_kwargs):
        raise CollectionRejectedItems("(400) bad_request")

    monkeypatch.setattr(PlexClient, write, refuse)
    report = server.refresh({("sarah", row.slug)}, {"sarah": [_just_watched(server.state, held[0])]})

    assert report.ok, [(u.username, u.error) for u in report.users]
    assert "Plex refused new titles for the row in Movies" in report.users[0].left_alone[row.slug]
    assert _members(server, server.state.collections[before.rating_key]) == held


@pytest.mark.parametrize("prefix", ["shortlistgroup_", "shortlist_sarah"])
def test_a_row_missing_a_hiding_label_is_not_written(fakes, prefix):
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])
    for collection in server.rows("shortlist_sarah"):
        stripped = next(label for label in collection.labels if label.lower().startswith(prefix))
        collection.labels.remove(stripped)

    report = server.refresh({("sarah", "picked")}, {"sarah": [_just_watched(server.state, 111)]})

    assert server.state.writes == []
    assert report.users[0].left_alone["picked"]


def test_a_dry_run_refresh_writes_nothing(fakes):
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])

    server.refresh({("sarah", "picked")}, dry_run=True)

    assert server.state.writes == []


def test_a_crash_half_way_leaves_a_labelled_row_with_titles_in_it(fakes, monkeypatch):
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])
    [before] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    labels = labels_of(before)
    finished = _members(server, before)[0]

    def boom(*args, **kwargs):
        raise RuntimeError("the server went away")

    monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient.order_collection", boom)

    report = server.refresh({("sarah", "picked")}, {"sarah": [_just_watched(server.state, finished)]})

    assert report.users[0].status == "error"
    server.assert_only_contents_written()
    after = server.state.collections[before.rating_key]
    assert labels_of(after) == labels
    assert _members(server, after)


def test_a_retry_after_the_titles_went_in_reports_the_whole_change(fakes, monkeypatch):
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])
    [before] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    finished = _members(server, before)[0]
    order = PlexClient.order_collection
    calls = []

    def times_out_once(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise requests.exceptions.ReadTimeout("slow")
        return order(self, *args, **kwargs)

    monkeypatch.setattr(PlexClient, "order_collection", times_out_once)

    report = server.refresh({("sarah", "picked")}, {"sarah": [_just_watched(server.state, finished)]})

    assert report.ok, [(u.username, u.error) for u in report.users]
    assert len(calls) > 1, "nothing was retried"
    removed = [title for b in report.users[0].breakdown for title in b.get("removed") or []]
    assert server.state.movies[finished].title in removed


@pytest.mark.parametrize(("seconds", "stops"), [(60, False), (0, True)])
def test_a_refresh_only_orders_a_row_for_so_long(fakes, monkeypatch, seconds, stops):
    # The refresh orders inside the write lock, which every other row waits for.
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])
    [row] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    finished = _members(server, row)[0]
    asked = []
    monkeypatch.setattr("shortlist.engine.plex.delivery._REFRESH_ORDER_S", seconds)
    monkeypatch.setattr(PlexClient, "order_collection", lambda self, collection, keys, *, stop: asked.append(stop()))

    report = server.refresh({("sarah", "picked")}, {"sarah": [_just_watched(server.state, finished)]})

    assert report.ok, [(u.username, u.error) for u in report.users]
    assert asked and set(asked) == {stops}


def test_an_agent_row_for_everyone_reads_nobodys_history(fakes, monkeypatch):
    server = BuiltServer(fakes, [ROWS["agent"]])
    read = []
    monkeypatch.setattr("shortlist.engine.refresh._read_history", lambda ctx, user: read.append(user.slug))

    server.refresh({("", ROWS["agent"].slug)})

    assert read == []


@pytest.mark.parametrize(
    ("url", "params"),
    [
        ("/library/sections/1/all?type=18&id=999&id={key}&title.value=x", None),
        ("/library/sections/1/all", [("type", 18), ("id", "{key}"), ("title.value", "x")]),
    ],
)
def test_the_guard_refuses_a_request_it_cannot_read_one_way(url, params):
    guard = ContentsGuard()
    guard.allow(5)
    with pytest.raises(ContentsOnlyRefused):
        guard.check("PUT", "http://pms" + url.format(key=5), params)


def test_the_guard_refuses_every_other_write_before_it_is_sent(fakes):
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])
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
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])
    plex, _ = clients(server.state, server.pms_url)
    theirs = plex.as_account(plex._token)
    [found] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]

    with pytest.raises(ContentsOnlyRefused):
        theirs._server.fetchItem(found.rating_key).editTitle("Renamed")

    assert server.state.writes == []


def test_the_guard_refuses_a_collection_no_label_check_allowed(fakes):
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])
    plex, _ = clients(server.state, server.pms_url)
    plex.contents_only()
    [found] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    collection = plex._server.fetchItem(found.rating_key)

    with pytest.raises(ContentsOnlyRefused):
        collection.editTitle("Renamed")

    assert server.state.writes == []


FILM, SHOW = frozenset({MediaType.MOVIE}), frozenset({MediaType.SHOW})


def _both_kinds(fakes, row) -> BuiltServer:
    """A server whose row has a film and a show collection, with two people who watched a show."""
    state = fakes[0]
    for account in (201, 202):
        for rating_key in list(state.shows)[:2]:
            _watch(state, account, rating_key)
    server = BuiltServer(fakes, [row])
    assert {c.section_id for c in _row_of(server, row)} == {1, 2}
    return server


def _row_of(server: BuiltServer, row) -> list:
    return server.rows(f"shortlist__shared_{row.slug}" if row.shared else "shortlist_sarah")


def _writes_naming(server: BuiltServer, collection) -> list:
    key = str(collection.rating_key)
    return [w for w in server.state.writes if f"/{key}/" in w[2] or w[3].get("id") == key]


@pytest.mark.parametrize("kind", ["hand_sorted", "shared"])
@pytest.mark.parametrize(("finished", "libraries"), [(SHOW, {"2"}), (FILM, {"1"}), (SHOW | FILM, {"1", "2"})])
def test_only_the_libraries_of_what_was_finished_are_rebuilt(fakes, kind, finished, libraries):
    row = ROWS[kind]
    server = _both_kinds(fakes, row)
    target = ("", row.slug) if row.shared else ("sarah", row.slug)

    report = server.refresh({target}, refresh_media={target: finished})

    [built] = report.users
    assert report.ok, built.error
    assert {str(b["library_key"]) for b in built.breakdown} == libraries
    server.assert_only_contents_written()
    for collection in _row_of(server, row):
        if str(collection.section_id) not in libraries:
            assert _writes_naming(server, collection) == []


def test_a_finished_film_rebuilds_every_film_library(fakes):
    state = fakes[0]
    fourk = state.add_section(key=3, kind="movie", title="4K Movies")
    fourk.items.update({key + 5000: replace(movie, rating_key=key + 5000) for key, movie in state.movies.items()})
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])

    report = server.refresh({("sarah", "picked")}, refresh_media={("sarah", "picked"): FILM})

    assert {str(b["library_key"]) for b in report.users[0].breakdown} == {"1", "3"}
