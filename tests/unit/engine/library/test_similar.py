from __future__ import annotations

import sys
import threading
from pathlib import Path

import pytest

from shortlist.engine.library import meaning
from shortlist.engine.library.embedder import EmbedderError
from shortlist.engine.library.similar import SimilarTitles
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from tests.unit.engine.library.meaning_support import FakeEmbedder, title, vector


def names(rows: list[TitleRow] | None) -> list[str]:
    assert rows is not None
    return [row.title for row in rows]


def shelve(table: LibraryTable, titles: list[tuple[TitleRow, bytes | None]]) -> None:
    """Hold these titles, a library at a time, each with exactly the vector given."""
    for key in {row.section_key for row, _ in titles}:
        table.replace_section(key, "a", [row for row, _ in titles if row.section_key == key])
    table.save_vectors([(meaning.text_key(meaning.title_text(row)), v) for row, v in titles if v is not None])


@pytest.fixture
def table(tmp_path: Path) -> LibraryTable:
    return LibraryTable(tmp_path / "library.db")


ANCHOR = title(1, "Anchor")
NEAR = title(2, "Near")
MIDDLE = title(3, "Middle")
FAR = title(4, "Far")


@pytest.fixture
def films(table: LibraryTable) -> SimilarTitles:
    shelve(
        table,
        [
            (ANCHOR, vector(1, 0, 0)),
            (NEAR, vector(0.9, 0.1, 0)),
            (MIDDLE, vector(0.5, 0.5, 0)),
            (FAR, vector(0, 0, 1)),
        ],
    )
    return SimilarTitles(table, FakeEmbedder())


class TestNearest:
    def test_most_alike_first_and_never_itself(self, films: SimilarTitles):
        assert names(films.nearest(ANCHOR)) == ["Near", "Middle", "Far"]

    def test_limit_and_keep(self, films: SimilarTitles):
        assert names(films.nearest(ANCHOR, limit=1, keep=lambda row: row.title != "Near")) == ["Middle"]

    def test_a_title_held_twice_is_given_once_and_the_other_copy_of_the_anchor_never(self, table: LibraryTable):
        twins = [title(5, "Near", tmdb_id=1002, section_key="2"), title(6, "Anchor", tmdb_id=1001, section_key="2")]
        shelve(table, [(ANCHOR, vector(1)), (NEAR, vector(1, 1)), *((t, vector(1, 1)) for t in twins)])

        assert names(SimilarTitles(table, None).nearest(ANCHOR)) == ["Near"]

    def test_only_the_asked_libraries(self, table: LibraryTable):
        other = title(5, "Elsewhere", section_key="2")
        shelve(table, [(ANCHOR, vector(1)), (NEAR, vector(1, 1)), (other, vector(1))])

        assert names(SimilarTitles(table, None).nearest(ANCHOR, section_keys=["2"])) == ["Elsewhere"]

    def test_films_and_shows_are_centred_apart(self, table: LibraryTable):
        # Every show sits far along one axis. Taking the shows' own mean off leaves what tells them apart.
        shows = [
            (title(10, "Show like", media=MediaType.SHOW), vector(5, 1, 0)),
            (title(11, "Show unlike", media=MediaType.SHOW), vector(5, -1, 0)),
        ]
        shelve(table, [(ANCHOR, vector(0, 1, 0)), (NEAR, vector(0, -1, 0)), *shows])
        similar = SimilarTitles(table, None)

        assert names(similar.nearest(ANCHOR, media=MediaType.SHOW)) == ["Show like", "Show unlike"]

    def test_a_removed_title_is_never_offered(self, films: SimilarTitles):
        films.nearest(ANCHOR)

        films.table.update_titles("1", [], [NEAR.rating_key])

        assert names(films.nearest(ANCHOR)) == ["Middle", "Far"]

    def test_an_anchor_with_no_vector_is_none_until_prepared(self, films: SimilarTitles):
        gone = title(50, "Taken out", summary="A heist.")
        assert films.nearest(gone) is None
        before = films.table.revision()

        films.prepare([gone, gone, ANCHOR])

        assert films.embedder.calls == [[meaning.title_text(gone)]]
        assert films.table.revision() == before
        assert len(names(films.nearest(gone))) == 4

    def test_with_several_each_title_is_judged_by_the_one_it_is_most_like_but_itself(self, films: SimilarTitles):
        # Anchor is judged by Far, the only other one, and Far by Anchor.
        assert names(films.nearest([ANCHOR, FAR]))[:2] == ["Near", "Middle"]
        # Each is the other's closest, so both lead.
        assert set(names(films.nearest([ANCHOR, NEAR]))[:2]) == {"Anchor", "Near"}
        assert names(films.nearest([ANCHOR])) == names(films.nearest(ANCHOR))

    def test_only_the_asked_titles(self, films: SimilarTitles):
        assert names(films.nearest(ANCHOR, among={MIDDLE.rating_key, FAR.rating_key})) == ["Middle", "Far"]
        assert films.nearest(ANCHOR, among=set()) == []

    def test_with_several_one_with_no_vector_is_passed_over(self, films: SimilarTitles):
        unread = title(90, "Unread")

        assert names(films.nearest([unread, ANCHOR])) == names(films.nearest(ANCHOR))
        assert films.nearest([unread]) is None
        assert films.nearest([]) is None

    def test_a_half_read_library_is_none(self, table: LibraryTable):
        shelve(table, [(ANCHOR, vector(1)), (NEAR, None)])

        assert SimilarTitles(table, None).nearest(ANCHOR) is None

    def test_the_share_is_judged_on_the_asked_media_type(self, table: LibraryTable):
        films = [(title(i, f"Film {i}"), vector(1, i)) for i in range(1, 9)]
        shows = [(title(20 + i, f"Show {i}", media=MediaType.SHOW), vector(1, i) if i == 0 else None) for i in range(2)]
        shelve(table, films + shows)
        similar = SimilarTitles(table, None)
        anchor = films[0][0]

        assert similar.nearest(anchor, media=MediaType.MOVIE)
        assert similar.nearest(anchor, media=MediaType.SHOW) is None
        # 9 of 10 over everything.
        assert similar.nearest(anchor)

    def test_an_empty_table_is_none(self, table: LibraryTable):
        similar = SimilarTitles(table, FakeEmbedder())

        assert similar.nearest(ANCHOR) is None
        assert similar.matching("anything") is None

    def test_numpy_that_will_not_import_is_none(self, films: SimilarTitles, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setitem(sys.modules, "numpy", None)

        assert films.nearest(ANCHOR) is None
        assert films.matching("heist") is None
        films.prepare([title(50, "Taken out")])
        assert films.embedder.calls == []

    def test_threads_search_while_the_library_is_rebuilt(self, films: SimilarTitles):
        rows = [ANCHOR, NEAR, MIDDLE, FAR]
        answers: list = []
        stop = threading.Event()

        def search() -> None:
            while not stop.is_set():
                answers.append(films.nearest(ANCHOR))

        threads = [threading.Thread(target=search) for _ in range(2)]
        for thread in threads:
            thread.start()
        try:
            for i in range(20):
                films.table.replace_section("1", str(i), rows)
        finally:
            stop.set()
            for thread in threads:
                thread.join()

        assert answers
        assert all(a is not None and [r.title for r in a] == ["Near", "Middle", "Far"] for a in answers)


class TestMatching:
    def test_the_story_that_fits_comes_first_and_a_query_is_remembered(self, table: LibraryTable):
        table.replace_section("1", "a", [title(1, "One", summary="dragons castle"), title(2, "Two", summary="taxes")])
        embedder = FakeEmbedder()
        meaning.read_missing(table, embedder, stop_after_s=60)
        similar = SimilarTitles(table, embedder)

        assert names(similar.matching("dragons  castle"))[0] == "One"
        similar.matching("dragons castle")

        assert embedder.queries == ["dragons castle"]

    def test_no_words_is_an_empty_answer(self, films: SimilarTitles):
        assert films.matching("  ") == []

    def test_a_model_that_fails_is_none(self, films: SimilarTitles):
        def broken(*args, **kwargs):
            raise RuntimeError("died")

        films.embedder.embed = broken

        assert films.matching("heist") is None
        films.prepare([title(50, "Taken out")])

    def test_a_model_that_hung_is_left_alone_for_ten_minutes(self, films: SimilarTitles, monkeypatch):
        now, tried = [1000.0], []

        def hung(texts, **kwargs):
            tried.append(texts)
            raise EmbedderError("no answer for 120 seconds")

        monkeypatch.setattr("shortlist.engine.library.similar.time.monotonic", lambda: now[0])
        films.embedder.embed = hung

        films.prepare([title(50, "Taken out")])
        films.prepare([title(51, "Also taken out")])
        assert films.matching("heist") is None
        assert len(tried) == 1

        now[0] += 601
        assert films.matching("heist") is None
        assert len(tried) == 2
