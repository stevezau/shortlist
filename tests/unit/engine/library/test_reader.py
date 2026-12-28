from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from xml.etree import ElementTree as ET

import httpx
import plexapi
import pytest

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.library import reader
from shortlist.engine.library.table import LibraryTable, TitleRow, TitleScores
from shortlist.engine.models import MediaType
from tests.unit.engine.library.reader_support import listing, plex_client, section

FIXTURES = Path(__file__).parents[3] / "fixtures"


class TestTitleRows:
    def test_a_film_listing_gives_every_field(self):
        rows = {r.title: r for r in reader.title_rows(listing("films"), "1", MediaType.MOVIE)}

        film = rows["Aftersun"]
        assert (film.tmdb_id, film.rating_key, film.year, film.slug) == (965150, 2, 2022, "aftersun-2022")
        assert film.genres == "Drama"
        assert film.people.split("\n")[:2] == ["Charlotte Wells", "Paul Mescal"]
        assert film.summary.startswith("Sophie reflects")
        assert (film.rating, film.added_at) == (8.1, 1798281338)

    def test_an_age_rating_with_a_stray_space_is_the_same_rating(self):
        films = listing("films")
        for film in films:
            film._data.set("contentRating", "PG-13 ")

        assert {r.content_rating for r in reader.title_rows(films, "1", MediaType.MOVIE)} == {"PG-13"}

    def test_a_show_listing_gives_the_episode_length(self):
        rows = {r.title: r for r in reader.title_rows(listing("shows"), "2", MediaType.SHOW)}

        assert rows["Pachinko"].minutes == 55
        assert rows["Pachinko"].genres == "Drama\nHistory"

    def test_stand_in_trailers_are_left_out(self):
        rows = reader.title_rows(listing("films"), "1", MediaType.MOVIE, skip=frozenset({2}))

        assert len(rows) == len(listing("films")) - 1
        assert 2 not in {r.rating_key for r in rows}

    def test_items_of_another_type_are_left_out(self):
        assert reader.title_rows(listing("shows"), "1", MediaType.MOVIE) == []


class TestRefresh:
    @pytest.fixture
    def table(self, tmp_path: Path) -> LibraryTable:
        return LibraryTable(tmp_path / "library.db")

    def test_an_unchanged_signature_is_not_listed_again(self, table: LibraryTable):
        films, plex = section(listing("films")), plex_client()

        first = reader.refresh_library(table, plex, [films])
        second = reader.refresh_library(table, plex, [films])

        assert (first.rebuilt, second.rebuilt, second.unchanged) == (1, 0, 1)
        films.all.assert_called_once()

    def test_a_changed_signature_rebuilds(self, table: LibraryTable):
        films = section(listing("films"))
        reader.refresh_library(table, plex_client("4:100"), [films])

        assert reader.refresh_library(table, plex_client("5:200"), [films]).rebuilt == 1

    def test_one_title_swapped_for_another_while_nobody_listened_rebuilds(self, table: LibraryTable):
        """Real answers: the count and the date Shortlist compares stay the same, Plex's change count moves."""
        recorded = ET.fromstring((FIXTURES / "pms_sections_change_count.xml.txt").read_bytes())
        before, after = recorded.find("before/Directory"), recorded.find("after/Directory")
        assert before.get("updatedAt") == after.get("updatedAt")
        films = section(listing("films"))
        plex = plex_client(f"12:{before.get('updatedAt')}")
        films._data = before
        reader.refresh_library(table, plex, [films])
        assert reader.refresh_library(table, plex, [films], by_changes=True).unchanged == 1

        films._data = after

        assert reader.refresh_library(table, plex, [films], by_changes=True).rebuilt == 1

    def test_a_page_does_not_wait_for_a_library_read_because_a_row_was_written(self, table: LibraryTable):
        films = section(listing("films"))
        films._data = {"contentChangedAt": "181"}
        reader.refresh_library(table, plex_client("4:100"), [films])
        films._data = {"contentChangedAt": "187"}

        assert reader.refresh_library(table, plex_client("4:100"), [films]).unchanged == 1

    def test_a_run_does_not_list_a_library_again_because_a_row_was_written_in_it(self, table: LibraryTable):
        films = section(listing("films"))
        films._data = {"contentChangedAt": "181"}
        reader.refresh_library(table, plex_client("4:100"), [films])

        assert not reader.is_stale(table, "1", "4:100")
        assert reader.is_stale(table, "1", "4:100", changes="187")

    def test_a_library_that_will_not_list_keeps_its_rows(self, table: LibraryTable):
        films = section(listing("films"))
        reader.refresh_library(table, plex_client("4:100"), [films])
        films.all.side_effect = RuntimeError("Plex is down")

        result = reader.refresh_library(table, plex_client("5:200"), [films])

        assert (result.failed, table.signature("1")) == (1, "4:100")
        assert table.search("aftersun")


class TestBuiltWithTheRunIndexes:
    """`plex.indexes` builds the table from the listing it reads for the index."""

    def build(self, table: LibraryTable, films: MagicMock, cache: dict) -> MagicMock:
        from shortlist.engine.plex import indexes

        plex = plex_client()

        def build_library_index(section, *, genre_counts: Counter | None = None, listing: list | None = None):
            items = section.all()
            if listing is not None:
                listing.extend(items)
            return {965150: 2}

        plex.build_library_index.side_effect = build_library_index
        ctx = SimpleNamespace(plex=plex, index_cache=MagicMock(), progress=None)
        ctx.index_cache.get.side_effect = cache.get
        ctx.index_cache.set.side_effect = lambda key, value, ttl: cache.__setitem__(key, value)
        indexes._library_index(ctx, films, table=table)
        return plex

    def test_a_library_is_listed_once_for_both(self, tmp_path: Path):
        table, films = LibraryTable(tmp_path / "library.db"), section(listing("films"))

        self.build(table, films, {})

        films.all.assert_called_once()
        assert table.search("aftersun")

    def test_a_live_update_during_the_listing_makes_the_library_due_again(self, tmp_path: Path):
        table, films = LibraryTable(tmp_path / "library.db"), section(listing("films"))
        self.build(table, films, {})
        table.set_signature("1", "3:90")

        def read() -> list:
            table.update_titles("1", [], [2])
            return listing("films")

        films.all.side_effect = read
        self.build(table, films, {})

        assert reader.is_stale(table, "1", "4:100", followed=True)

    def test_a_cached_index_still_fills_a_missing_table(self, tmp_path: Path):
        table, films, cache = LibraryTable(tmp_path / "library.db"), section(listing("films")), {}
        self.build(table, films, cache)
        table.path.unlink()

        plex = self.build(table, films, cache)

        plex.build_library_index.assert_not_called()
        assert table.search("aftersun")

    def test_a_table_that_cannot_be_written_does_not_fail_the_index(self, tmp_path: Path):
        table = LibraryTable(tmp_path / "no-such-folder" / "library.db")

        self.build(table, section(listing("films")), {})

        assert table.search("aftersun") == []


def _answering(monkeypatch, body: dict) -> tuple[PlexClient, list]:
    """A client whose next reads get ``body``, and the ``(url, headers)`` of each."""
    asked: list = []

    def get(url, **kwargs):
        asked.append((url, kwargs["headers"]))
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr("shortlist.engine.clients.http_retry.get", get)
    plex = PlexClient.__new__(PlexClient)
    plex._server = SimpleNamespace(url=lambda path, includeToken: f"http://pms.test{path}")
    plex._token, plex._timeout = "token", 5
    return plex, asked


def test_each_rating_source_fills_its_own_column(monkeypatch):
    plex, asked = _answering(monkeypatch, json.loads((FIXTURES / "pms_metadata_batch_ratings.json").read_text()))

    scores = plex.title_ratings([101, 102])

    assert scores[101] == TitleScores(7.8, 8.7, 9.2, 7.4, genres=(), countries=("United Kingdom",))
    assert scores[102] == TitleScores(rt_critic=3.1, rt_audience=4.0, genres=(), countries=())
    url, headers = asked[0]
    assert url.startswith("http://pms.test/library/metadata/101,102?excludeElements=")
    assert headers["X-Plex-Language"] == plexapi.BASE_HEADERS["X-Plex-Language"], "the listing's own language"


def test_a_real_films_later_genres_are_added_to_its_listing(monkeypatch, tmp_path: Path):
    recorded = json.loads((FIXTURES / "pms_listing_first_tags.json").read_text())
    listed = recorded["listing"]["Metadata"][0]
    names = {kind: "\n".join(tag["tag"] for tag in listed[kind]) for kind in ("Genre", "Country")}
    film = TitleRow("1", 101, 1, MediaType.MOVIE, listed["title"], genres=names["Genre"], countries=names["Country"])
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "sig", [film])
    assert table.search(genres=["Horror"]) == []
    plex, asked = _answering(monkeypatch, {"MediaContainer": {"Metadata": recorded["by_rating_key"]["Metadata"]}})

    reader.read_ratings(table, plex, stop_after_s=60)

    assert [row.genres for row in table.search(genres=["Horror"])] == ["Action\nAdventure\nFantasy\nHorror"]
    assert not {"Genre", "Country"} & set(asked[0][0].partition("excludeElements=")[2].partition("&")[0].split(","))


def _ratings_table(tmp_path: Path, titles: int) -> LibraryTable:
    table = LibraryTable(tmp_path / "library.db")
    rows = [TitleRow("1", key, key, MediaType.MOVIE, f"Film {key}") for key in range(1, titles + 1)]
    table.replace_section("1", "sig", rows)
    return table


def test_reads_50_at_a_time_only_missing_or_30_days_old(tmp_path: Path, monkeypatch):
    table = _ratings_table(tmp_path, 122)
    now = 1_800_000_000.0
    monkeypatch.setattr("time.time", lambda: now - 31 * 86_400)
    table.save_ratings([(1, 1, TitleScores(imdb=5.0))])
    monkeypatch.setattr("time.time", lambda: now)
    table.save_ratings([(2, 2, TitleScores(imdb=5.0))])
    plex = MagicMock()
    plex.title_ratings.return_value = {3: TitleScores(imdb=7.0)}

    result = reader.read_ratings(table, plex, stop_after_s=60)

    batches = [call.args[0] for call in plex.title_ratings.call_args_list]
    assert [len(batch) for batch in batches] == [50, 50, 21]
    assert batches[-1][-1] == 1, "never-read titles come first"
    assert 2 not in {key for batch in batches for key in batch}
    assert (result.read, result.left, result.failed) == (121, 0, False)
    assert table.unrated(now - 1) == []


def test_a_failed_batch_keeps_what_was_read_and_stops(tmp_path: Path):
    table = _ratings_table(tmp_path, 120)
    plex = MagicMock()
    plex.title_ratings.side_effect = [{1: TitleScores(imdb=7.0)}, httpx.ReadTimeout("slow"), {}]

    result = reader.read_ratings(table, plex, stop_after_s=60)

    assert (result.read, result.left, result.failed) == (50, 70, True)
    assert plex.title_ratings.call_count == 2
    assert table.get([1])[0].imdb == 7.0
