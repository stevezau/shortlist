"""The "Because you just finished" source: which finish it follows and what it offers, in order."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType, Seed, WatchedItem
from shortlist.engine.picking import just_finished
from shortlist.engine.picking.just_finished import Popular


def watched(tmdb_id: int, day: int, media=MediaType.MOVIE, **kwargs) -> WatchedItem:
    return WatchedItem(f"Title {tmdb_id}", media, datetime(2026, 1, day, tzinfo=UTC), tmdb_id=tmdb_id, **kwargs)


def newest(history, media="both", **kwargs):
    return just_finished.newest_finish(history, media, lambda item: None, **kwargs)


def test_it_follows_the_latest_film_or_whole_show():
    history = [
        watched(1, 1),
        watched(2, 3, MediaType.SHOW, viewed_leaf_count=2, leaf_count=10),
        watched(3, 2, MediaType.SHOW, viewed_leaf_count=10, leaf_count=10),
    ]

    assert newest(history).tmdb_id == 3
    assert newest(history, "movie").tmdb_id == 1


def test_a_blocked_title_is_passed_over():
    assert newest([watched(1, 1), watched(2, 2)], blocked={(2, MediaType.MOVIE)}).tmdb_id == 1


def test_someone_who_has_finished_nothing_has_no_title_to_follow():
    assert newest([watched(1, 1, MediaType.SHOW, viewed_leaf_count=1, leaf_count=9)]) is None


class Tmdb:
    def details(self, tmdb_id, media_type):
        return {"belongs_to_collection": {"id": 5, "name": "Dune Collection"}}

    def collection_parts(self, collection_id):
        return [
            {"id": 3, "title": "Dune Three", "release_date": "2030-01-01"},
            {"id": 2, "title": "Dune Two", "release_date": "2024-02-01"},
            {"id": 1, "title": "Dune", "release_date": "2021-09-01"},
        ]


class Similar:
    def for_title(self, seed):
        return [{"tmdb_id": 9, "media": "movie", "title": "Blade", "year": 1998, "reason": ""}]


def test_series_words_and_ai_take_turns_and_popular_only_fills(tmp_path: Path):
    table = LibraryTable(tmp_path / "library.db")
    rows = [
        (1, "Dune", "Science Fiction", "Ana Silva", "A desert planet and its spice."),
        (4, "Arrival", "Science Fiction", "Ana Silva", "Linguist meets visitors."),
        (5, "Sunshine", "Science Fiction", "Someone Else", "A crew crosses space."),
    ]
    table.replace_section(
        "1",
        "sig",
        [TitleRow("1", 100 + i, i, MediaType.MOVIE, t, genres=g, people=p, summary=s) for i, t, g, p, s in rows],
    )

    got = just_finished.gather(
        Seed(1, "Dune", MediaType.MOVIE),
        media="both",
        tmdb=Tmdb(),
        table=table,
        section_keys={"1"},
        similar=Similar(),
        popular=lambda: [Popular(8, MediaType.MOVIE, "Hit"), Popular(4, MediaType.MOVIE, "Arrival")],
        today=date(2026, 1, 1),
    )

    assert [e["tmdb_id"] for e in got] == [2, 4, 9, 5, 8]
    assert got[0]["reason"] == "Next in the Dune series"
    assert got[2]["reason"] == "Similar to Dune"
    assert got[-1]["reason"] == "Popular here this month"


def test_a_finished_show_offers_shows_too_on_a_server_with_far_more_films(tmp_path: Path):
    table = LibraryTable(tmp_path / "library.db")
    story = {"summary": "A reactor fails and a city pays."}
    films = [TitleRow("1", 1000 + n, 1000 + n, MediaType.MOVIE, f"Reactor Film {n}", **story) for n in range(60)]
    shows = [TitleRow("2", 1 + n, 1 + n, MediaType.SHOW, f"Reactor Show {n}", **story) for n in range(3)]
    table.replace_section("1", "sig", films)
    table.replace_section("2", "sig", shows)

    class Alike:
        def prepare(self, _titles):
            pass

        def nearest(self, _to, *, media, section_keys, limit):
            rows = [*films, *shows]
            return [r for r in rows if media in (None, r.media) and r.rating_key != 1][:limit]

    class FilmsRead(Alike):
        """The reading reached every film and no show yet."""

        def nearest(self, _to, *, media, section_keys, limit):
            return None if media is MediaType.SHOW else super().nearest(_to, media=media, section_keys=[], limit=limit)

    compared, by_words = "Picked after Reactor Show 0", "Shares story ideas with Reactor Show 0"
    for similar_titles, film_reason, show_reason in (
        (Alike(), compared, compared),
        (FilmsRead(), compared, by_words),
        (None, by_words, by_words),
    ):
        got = just_finished.gather(
            Seed(1, "Reactor Show 0", MediaType.SHOW),
            media="both",
            tmdb=Tmdb(),
            table=table,
            section_keys={"1", "2"},
            similar=None,
            popular=None,
            today=date(2026, 1, 1),
            similar_titles=similar_titles,
        )

        assert {e["tmdb_id"] for e in got if e["media"] == "show"} == {2, 3}
        assert sum(e["media"] == "movie" for e in got) == 40
        assert {(e["media"], e["reason"]) for e in got} == {("movie", film_reason), ("show", show_reason)}


class Five:
    def details(self, tmdb_id, media_type):
        return {"belongs_to_collection": {"id": 5, "name": "Saga Collection"}}

    def collection_parts(self, collection_id):
        return [{"id": i, "title": f"Saga {i}", "release_date": f"200{i}-01-01"} for i in (4, 1, 5, 3, 2)]


def test_later_films_in_the_series_come_before_earlier_ones():
    got = just_finished.gather(
        Seed(3, "Saga 3", MediaType.MOVIE),
        media="movie",
        tmdb=Five(),
        table=None,
        section_keys=set(),
        similar=None,
        popular=list,
        today=date(2026, 1, 1),
    )

    assert [(e["tmdb_id"], e["reason"]) for e in got] == [
        (4, "Next in the Saga series"),
        (5, "Next in the Saga series"),
        (1, "Also in the Saga series"),
        (2, "Also in the Saga series"),
    ]
