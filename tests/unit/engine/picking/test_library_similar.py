"""The "From your library" source, and the matches by meaning in the other places that search the library."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType, Seed
from shortlist.engine.picking import just_finished
from shortlist.engine.picking.ai_similar import SimilarBudget, SimilarLists
from shortlist.engine.picking.candidates import GatherStats, LibrarySimilar, gather_candidates
from tests.unit.engine.picking.candidates_support import seed

SOURCE = "library_similar"


def title(tmdb_id: int, genres: str = "Drama", media: MediaType = MediaType.MOVIE) -> TitleRow:
    return TitleRow("1", 100 + tmdb_id, tmdb_id, media, f"T{tmdb_id}", year=2000, genres=genres)


class FakeSimilar:
    """``SimilarTitles`` that answers ``near`` (None: it cannot answer) and records what it was asked."""

    def __init__(self, near: list[TitleRow] | None) -> None:
        self.near = near
        self.table = None
        self.asked: list[dict] = []
        self.prepared: list[list[TitleRow]] = []

    def prepare(self, rows) -> None:
        self.prepared.append(list(rows))

    def nearest(self, to, **kwargs):
        self.asked.append(kwargs)
        return self.near


@pytest.fixture
def tmdb(mock_tmdb):
    mock_tmdb.details.return_value = {}
    mock_tmdb.genre_ids_for.return_value = [18]
    mock_tmdb.genre_names.return_value = {18: "Drama", 35: "Comedy"}
    mock_tmdb.list_item.side_effect = lambda tmdb_id, media: {
        "id": tmdb_id,
        "title": f"T{tmdb_id}",
        "genre_ids": [35] if tmdb_id == 3 else [18],
        "vote_average": 7.0,
    }
    return mock_tmdb


def gather(tmdb, similar, *, sources=(SOURCE,), seeds=None):
    stats = GatherStats()
    library = None if similar is None else LibrarySimilar(similar, {"1"})
    pool = gather_candidates(tmdb, seeds or [seed(1)], sources=list(sources), stats=stats, library=library)
    return {c.tmdb_id: c for c in pool}, stats


def test_strength_falls_with_position_and_with_foreign_genres(tmdb):
    similar = FakeSimilar([title(2), title(4), title(3)])

    pool, stats = gather(tmdb, similar)

    assert {i: c.affinity for i, c in pool.items()} == {2: 1.0, 4: 0.75, 3: 0.25}
    assert pool[2].seeds == [seed(1)] and pool[2].rating == 7.0
    assert similar.asked == [{"media": MediaType.MOVIE, "section_keys": {"1"}, "limit": 20}]
    assert [[r.tmdb_id for r in rows] for rows in similar.prepared] == [[1]]
    assert stats.trace["sources"][0]["queries"][0]["returned"][0] == {"tmdb_id": 2, "title": "T2"}


def test_a_title_several_watches_match_is_credited_to_the_closest(tmdb):
    """The most recent watch weighs most, but a title at the bottom of its list is not there because of it."""
    recent, older = Seed(1, "Recent", MediaType.MOVIE, weight=1.0), Seed(5, "Older", MediaType.MOVIE, weight=0.8)
    near = {1: [title(2), title(4), title(9)], 5: [title(9), title(2)]}

    class PerTitle(FakeSimilar):
        def nearest(self, to, **kwargs):
            return near[to.tmdb_id]

    pool, _stats = gather(tmdb, PerTitle([]), seeds=[recent, older])

    # 9 is last for Recent (1.0 x 0.5) and first for Older (0.8 x 1.0).
    assert {i: c.top_seed.title for i, c in pool.items()} == {2: "Recent", 4: "Recent", 9: "Older"}
    assert pool[9].naming_seed.title == "Older"


def test_vectors_are_prepared_once_for_every_seed(tmdb):
    similar = FakeSimilar([title(2)])

    pool, _ = gather(tmdb, similar, seeds=[seed(1), seed(5)])

    assert len(similar.prepared) == 1 and len(similar.prepared[0]) == 2
    assert pool[2].affinity == 1.0
    assert tmdb.list_item.call_count == 1


@pytest.mark.parametrize("failing", [{2}, {2, 3}], ids=["one", "all"])
def test_a_title_tmdb_cannot_describe_goes_in_with_plexs_facts(tmdb, failing):
    described = tmdb.list_item.side_effect

    def lookup(tmdb_id, media):
        if tmdb_id in failing:
            raise RuntimeError("down")
        return described(tmdb_id, media)

    tmdb.list_item.side_effect = lookup

    pool, stats = gather(tmdb, FakeSimilar([title(2, "Western"), title(3)]))

    assert (pool[2].genres, pool[2].year, pool[2].described, pool[2].affinity) == (["Western"], 2000, False, 1.0)
    assert sorted(pool) == [2, 3]
    assert stats.trace["sources"][0]["status"] == "ok"
    assert "failed" in stats.trace["sources"][0]["detail"]


@pytest.mark.parametrize(
    ("similar", "why"), [(FakeSimilar(None), "isn't ready"), (None, "switched off")], ids=["unready", "off"]
)
def test_a_source_that_cannot_answer_is_unavailable_not_failed(tmdb, similar, why):
    pool, stats = gather(tmdb, similar)

    assert pool == {}
    assert stats.trace["sources"][0]["status"] == "unavailable"
    assert why in stats.nothing_to_ask


def test_an_unready_library_holds_nothing_back_when_another_source_works(tmdb):
    _, stats = gather(tmdb, FakeSimilar(None), sources=("tmdb_similar", SOURCE))

    assert stats.nothing_to_ask == ""
    assert {s["source"]: s["status"] for s in stats.trace["sources"]} == {"tmdb_similar": "ok", SOURCE: "unavailable"}


def test_an_empty_answer_is_an_answer(tmdb):
    _, stats = gather(tmdb, FakeSimilar([]))

    assert stats.trace["sources"][0]["status"] == "ok"
    assert stats.nothing_to_ask == ""


def table_of(path: Path, *rows: TitleRow) -> LibraryTable:
    table = LibraryTable(path / "library.db")
    table.replace_section("1", "sig", rows)
    return table


FINISHED = TitleRow("1", 101, 1, MediaType.MOVIE, "Finished", summary="A lighthouse keeper.", genres="Drama")
WORDS = TitleRow("1", 102, 2, MediaType.MOVIE, "Words", summary="Another lighthouse keeper.")


def finished_titles(tmp_path, tmdb, similar) -> list[tuple[int, str]]:
    got = just_finished.gather(
        Seed(1, "Finished", MediaType.MOVIE),
        media="movie",
        tmdb=tmdb,
        table=table_of(tmp_path, FINISHED, WORDS),
        section_keys={"1"},
        similar=None,
        popular=None,
        today=date(2026, 1, 1),
        similar_titles=similar,
    )
    return [(e["tmdb_id"], e["reason"]) for e in got]


def test_just_finished_takes_the_matches_by_meaning_same_genre_first(tmp_path, tmdb):
    similar = FakeSimilar([title(9, genres="Western"), title(8)])

    got = finished_titles(tmp_path, tmdb, similar)

    assert [[r.tmdb_id for r in rows] for rows in similar.prepared] == [[1]]
    assert got == [
        (8, "Shares drama with Finished"),
        (9, "Picked after Finished"),
    ]
    assert similar.asked == [{"media": MediaType.MOVIE, "section_keys": {"1"}, "limit": 40}]


def test_just_finished_falls_back_to_words(tmp_path, tmdb):
    similar = FakeSimilar(None)

    assert [i for i, _ in finished_titles(tmp_path, tmdb, similar)] == [2]
    assert similar.asked


class Curator:
    last_tokens = 0
    last_output_tokens = 0

    def __init__(self) -> None:
        self.listed = ""

    def complete(self, system, user, *, max_tokens=None):
        if user.startswith("Name "):
            return "[]"
        self.listed = user
        return "[]"


class Store:
    def get(self, tmdb_id, media):
        return None

    def save(self, *args):
        pass


@pytest.mark.parametrize(("near", "offered"), [([title(8)], "8 |"), (None, "2 |")], ids=["meaning", "words"])
def test_the_ai_chooses_from_the_matches_by_meaning(tmp_path, tmdb, near, offered):
    tmdb.suggestions.return_value = []
    similar = FakeSimilar(near)
    curator = Curator()

    SimilarLists(
        store=Store(),
        curator=curator,
        tmdb=tmdb,
        table=table_of(tmp_path, FINISHED, WORDS),
        section_keys={"1"},
        budget=SimilarBudget(),
        similar_titles=similar,
    ).for_title(Seed(1, "Finished", MediaType.MOVIE))

    assert offered in curator.listed


def test_a_watched_title_no_library_holds_is_described_from_tmdb(tmdb):
    tmdb.details.return_value = {
        "title": "Elsewhere",
        "tagline": "Far off.",
        "credits": {"cast": [{"name": "An Actor"}], "crew": [{"name": "A Director", "job": "Director"}]},
    }
    similar = FakeSimilar([])

    gather(tmdb, similar)

    facts = similar.prepared[0][0]
    assert (facts.directors, facts.cast, facts.tagline) == ("A Director", "An Actor", "Far off.")
