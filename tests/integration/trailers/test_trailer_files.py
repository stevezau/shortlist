"""What may be written and deleted in a trailer folder."""

from __future__ import annotations

import errno
import hashlib
from pathlib import Path

import pytest

from shortlist.engine.models import MediaType
from shortlist.server.services.trailers import files

MOVIE = MediaType.MOVIE


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "trailers"
    folder.mkdir()
    assert files.set_up(str(folder)) == ""
    return folder


@pytest.mark.parametrize(
    ("media", "file"),
    [
        (MOVIE, "Up (2009) {tmdb-1} {edition-Trailer}/Up (2009) {tmdb-1} {edition-Trailer}.mp4"),
        (MediaType.SHOW, "Up (2009) {tmdb-1}/Season 00/Up (2009) - S00E00.Trailer.mp4"),
    ],
)
def test_a_clip_is_written_where_plex_reads_it_and_deleted_with_its_empty_folders(root, media, file):
    folder = files.folder_name(media, "Up", 2009, 1)

    files.write(str(root), media, folder)

    assert (root / file).read_bytes() == files.CLIP.read_bytes()
    assert files.is_ours(media, f"/plex/{file}")
    files.delete(str(root), media, folder)
    assert [p.name for p in root.iterdir()] == [files.MARKER]


def test_a_name_loses_path_characters_and_leading_dots_and_is_cut():
    assert files.clean_title("../..\\A: B?") == "A B"
    assert files.clean_title("...") == "Untitled"
    assert len(files.clean_title("é" * 500).encode()) <= 120


def test_an_unmounted_folder_is_refused_and_never_set_up_by_a_write(tmp_path):
    empty = tmp_path / "not-mounted"
    empty.mkdir()
    folder = files.folder_name(MOVIE, "Up", 2009, 1)

    for act in (files.write, files.delete):
        with pytest.raises(files.TrailerFileError, match="may not be mounted"):
            act(str(empty), MOVIE, folder)

    assert list(empty.iterdir()) == []


def test_a_folder_with_other_files_is_not_taken_over(tmp_path):
    (tmp_path / "film.mkv").write_bytes(b"x")

    assert "other files" in files.set_up(str(tmp_path))
    assert not (tmp_path / files.MARKER).exists()


def test_a_link_out_of_the_folder_is_neither_written_through_nor_deleted_through(root, tmp_path):
    folder = files.folder_name(MOVIE, "Up", 2009, 1)
    outside = tmp_path / "films"
    outside.mkdir()
    keep = outside / f"{folder}.mp4"
    keep.write_bytes(files.CLIP.read_bytes())
    (root / folder).symlink_to(outside)

    for act in (files.write, files.delete):
        with pytest.raises(files.TrailerFileError, match="link"):
            act(str(root), MOVIE, folder)

    assert keep.exists()


def test_a_real_file_of_the_title_is_never_written_over_or_deleted(root):
    folder = files.folder_name(MOVIE, "Up", 2009, 1)
    (root / folder).mkdir()
    real = root / folder / f"{folder}.mp4"
    real.write_bytes(b"f" * (6 * 1024 * 1024))

    with pytest.raises(files.TrailerFileError):
        files.write(str(root), MOVIE, folder)
    with pytest.raises(files.TrailerFileError, match="not a Shortlist clip"):
        files.delete(str(root), MOVIE, folder)

    assert real.stat().st_size == 6 * 1024 * 1024


def test_a_small_file_someone_put_in_a_clips_place_is_never_deleted(root):
    folder = files.folder_name(MOVIE, "Up", 2009, 1)
    files.write(str(root), MOVIE, folder)
    theirs = root / folder / f"{folder}.mp4"
    theirs.write_bytes(b"a real trailer")

    assert not files.holds_clip(str(root), MOVIE, folder)
    with pytest.raises(files.TrailerFileError, match="not a Shortlist clip"):
        files.delete(str(root), MOVIE, folder)

    assert theirs.read_bytes() == b"a real trailer"


def test_the_clip_in_this_version_is_one_shortlist_may_delete():
    """A new clip adds its hash to `OUR_CLIPS`; the old ones stay, for the clips already on disk."""
    assert hashlib.sha256(files.CLIP.read_bytes()).hexdigest() in files.OUR_CLIPS


@pytest.mark.parametrize("media", list(MediaType))
def test_a_full_disk_leaves_no_folder_and_no_half_clip(root, monkeypatch, media):
    def full(self, data):
        self.touch()
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(Path, "write_bytes", full)

    with pytest.raises(OSError, match="No space left"):
        files.write(str(root), media, files.folder_name(media, "Up", 2009, 1))

    assert [p.name for p in root.iterdir()] == [files.MARKER]


def test_a_delete_leaves_a_folder_that_holds_anything_else(root):
    folder = files.folder_name(MOVIE, "Up", 2009, 1)
    files.write(str(root), MOVIE, folder)
    (root / folder / "notes.txt").write_text("mine")

    files.delete(str(root), MOVIE, folder)

    assert (root / folder / "notes.txt").exists()
