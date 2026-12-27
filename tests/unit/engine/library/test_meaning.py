from __future__ import annotations

import sqlite3
import time
from dataclasses import replace
from pathlib import Path

import pytest

from shortlist.engine.library import meaning
from shortlist.engine.library.table import LibraryTable, TableCounts
from shortlist.engine.models import MediaType
from tests.unit.engine.library.meaning_support import FakeEmbedder, title

DAY = 86_400


@pytest.fixture
def table(tmp_path: Path) -> LibraryTable:
    return LibraryTable(tmp_path / "library.db")


def read(table: LibraryTable, embedder: FakeEmbedder | None = None) -> meaning.ReadResult:
    return meaning.read_missing(table, embedder or FakeEmbedder(), stop_after_s=60)


class TestTitleText:
    def test_every_part_in_the_measured_shape(self):
        row = title(
            1,
            "Quiet Harbour",
            year=1999,
            genres="Drama\nCrime\nComedy",
            directors="Ana Example\nBo Example",
            cast="One\nTwo\nThree\nFour",
            tagline="Stay quiet.",
            summary="A heist goes wrong.",
        )

        assert meaning.title_text(row) == (
            "Quiet Harbour (1999). Drama, Crime film. Directed by Ana Example. Starring One, Two, Three. "
            "Stay quiet. A heist goes wrong."
        )

    def test_a_bare_show_has_no_gaps(self):
        assert meaning.title_text(title(1, "Untimed", media=MediaType.SHOW)) == "Untimed. TV series."


class TestKeptVectors:
    def test_unchanged_text_keeps_its_vector_through_a_rebuild_and_a_new_rating_key(self, table: LibraryTable):
        table.replace_section("1", "a", [title(1, "Quiet Harbour", summary="A heist.")])
        read(table)

        table.replace_section("1", "b", [title(99, "Quiet Harbour", tmdb_id=1001, summary="A heist.")])
        again = FakeEmbedder()

        assert read(table, again) == meaning.ReadResult(done=0, left=0)
        assert again.calls == []
        assert table.counts() == TableCounts(titles=1, ready=1)

    def test_an_edited_summary_gets_a_new_one(self, table: LibraryTable):
        row = title(1, "Quiet Harbour", summary="A heist.")
        table.replace_section("1", "a", [row])
        read(table)

        table.update_titles("1", [replace(row, summary="A wedding.")], [])

        assert table.counts() == TableCounts(titles=1, ready=0)
        assert read(table).done == 1

    def test_two_libraries_share_one(self, table: LibraryTable):
        table.replace_section("1", "a", [title(1, "Same", tmdb_id=5)])
        table.replace_section("2", "a", [title(2, "Same", tmdb_id=5, section_key="2")])

        assert read(table).done == 1
        assert table.counts() == TableCounts(titles=2, ready=2)

    def test_a_title_put_back_within_30_days_costs_nothing_and_later_is_forgotten(self, table: LibraryTable):
        row = title(1, "Quiet Harbour")
        table.replace_section("1", "a", [row])
        read(table)
        key = meaning.text_key(meaning.title_text(row))
        table.update_titles("1", [], [1])

        table.tidy_vectors(time.time() + 29 * DAY)
        assert table.vectors_for([key])
        table.tidy_vectors(time.time() + 31 * DAY)
        assert table.vectors_for([key]) == {}

    def test_a_pass_out_of_time_reads_nothing_and_says_what_is_left(self, table: LibraryTable):
        table.replace_section("1", "a", [title(1, "One"), title(2, "Two")])

        assert meaning.read_missing(table, FakeEmbedder(), stop_after_s=0) == meaning.ReadResult(done=0, left=2)

    def test_a_crash_keeps_the_batches_already_saved(self, table: LibraryTable):
        table.replace_section("1", "a", [title(i, f"Title {i}") for i in range(20)])

        class Dies(FakeEmbedder):
            def embed(self, texts, *, query=False, on_batch=None, stop_after_s=None):
                on_batch(super().embed(texts[:16]))
                raise RuntimeError("died")

        with pytest.raises(RuntimeError):
            read(table, Dies())

        assert table.counts().ready == 16
        assert read(table).done == 4


class TestTableWrites:
    def test_update_titles_replaces_and_removes(self, table: LibraryTable):
        table.replace_section("1", "a", [title(1, "One"), title(2, "Two")])
        before = table.revision()

        changed = table.update_titles("1", [title(1, "One again"), title(3, "Three")], [2, 77])

        assert changed == 3
        assert sorted(r.title for r in table.search()) == ["One again", "Three"]
        assert table.search("two") == []
        assert table.revision() > before

    def test_a_title_that_reads_as_before_is_not_a_change(self, table: LibraryTable):
        table.replace_section("1", "a", [title(1, "One")])
        before = table.revision()

        assert table.update_titles("1", [title(1, "One")], []) == 0
        assert table.revision() == before

    def test_an_unknown_library_is_left_alone(self, table: LibraryTable):
        assert table.update_titles("7", [title(1, "One")], []) == 0
        assert not table.path.exists()

    def test_listed_at_is_the_last_full_listing(self, table: LibraryTable):
        assert table.listed_at("1") is None
        started = int(time.time())
        table.replace_section("1", "a", [title(1, "One")])
        listed = table.listed_at("1")
        table.update_titles("1", [title(2, "Two")], [])

        assert listed >= started
        assert table.listed_at("1") == listed

    def test_every_write_a_search_would_notice_raises_the_revision(self, table: LibraryTable):
        seen = [table.revision()]
        table.replace_section("1", "a", [title(1, "One")])
        seen.append(table.revision())
        table.save_vectors([(meaning.text_key(meaning.title_text(title(1, "One"))), b"v"), ("unused", b"v")])
        seen.append(table.revision())
        table.tidy_vectors(time.time() + 31 * DAY)
        seen.append(table.revision())
        table.drop_sections([])
        seen.append(table.revision())

        assert seen == sorted(set(seen))

    def test_a_schema_1_file_is_replaced(self, table: LibraryTable):
        with sqlite3.connect(table.path) as conn:
            conn.execute("CREATE TABLE sections (section_key TEXT PRIMARY KEY, signature TEXT NOT NULL)")
            conn.execute("INSERT INTO sections VALUES ('1', 'a')")
            conn.execute("PRAGMA user_version = 1")
        conn.close()
        assert table.signature("1") is None

        table.replace_section("1", "b", [title(1, "One", cast="Ana")])

        assert table.signature("1") == "b"
        assert table.get([1])[0].cast == "Ana"
