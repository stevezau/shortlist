"""What may be written and deleted in a clips folder."""

from __future__ import annotations

import errno
import hashlib
from pathlib import Path

import pytest

from shortlist.engine.models import MediaType
from shortlist.server.services.trailers import card, files
from tests.integration.trailers.trailer_support import plays

MOVIE = MediaType.MOVIE


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "trailers"
    folder.mkdir()
    files.set_up(str(folder))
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

    assert plays(root / file, files.CLIP.read_bytes())
    assert files.file_in(media, folder) == file
    files.delete(str(root), media, folder)
    assert [p.name for p in root.iterdir()] == [files.MARKER]


def test_no_two_titles_have_the_same_file_and_only_new_wording_renews_one(root):
    names = ["Heat (1995) {tmdb-949} {edition-Trailer}", "Jaws (1975) {tmdb-578} {edition-Trailer}"]
    for name in names:
        files.write(root, MOVIE, name)

    first, second = (Path(root, files.file_in(MOVIE, name)).read_bytes() for name in names)

    assert first != second and len(first) == len(second)
    assert all(files.holds_clip(root, MOVIE, name) for name in names)
    assert not files.renew(root, MOVIE, names[0], files.CLIP.read_bytes())


def test_a_name_loses_path_characters_and_leading_dots_and_is_cut():
    assert files.clean_title("../..\\A: B?") == "A B"
    assert files.clean_title("...") == "Untitled"
    assert len(files.clean_title("é" * 500).encode()) <= 120


def test_an_unmounted_folder_is_refused_and_never_set_up_by_a_write(tmp_path):
    empty = tmp_path / "not-mounted"
    empty.mkdir()
    folder = files.folder_name(MOVIE, "Up", 2009, 1)

    for act in (files.write, files.delete):
        with pytest.raises(files.TrailerFileError, match="may not be connected"):
            act(str(empty), MOVIE, folder)

    assert list(empty.iterdir()) == []


def test_only_the_title_folders_holding_a_clip_of_ours_count_as_left_behind(root):
    ours = files.folder_name(MOVIE, "Up", 2009, 1)
    files.write(str(root), MOVIE, ours)
    theirs = root / "Mine" / "Mine.mp4"
    theirs.parent.mkdir()
    theirs.write_bytes(b"mine")

    assert files.leftover_clips(str(root), MOVIE) == [ours]


def test_a_clips_folder_is_taken_down_only_when_nothing_but_the_marker_is_in_it(root):
    (root / "notes.txt").write_text("mine")
    assert not files.take_down(str(root))
    assert (root / files.MARKER).is_file()

    (root / "notes.txt").unlink()
    assert files.take_down(str(root))
    assert not root.exists()
    assert files.take_down(str(root))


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


def test_the_clip_in_this_version_and_one_in_the_owners_words_are_ones_shortlist_may_delete(root):
    folder = files.folder_name(MOVIE, "Up", 2009, 1)

    for video in (files.CLIP.read_bytes(), card.clip(card.card_from("Not here", ""))):
        files.write(str(root), MOVIE, folder, video)
        assert files.holds_clip(str(root), MOVIE, folder)
        files.delete(str(root), MOVIE, folder)
        assert not (root / folder).exists()


def test_a_clip_from_an_earlier_version_is_still_one_shortlist_may_delete(root, monkeypatch):
    """Clips written before each one carried its own mark are known by their hash alone."""
    old = b"an earlier clip"
    assert "e414e177ce218f926aaafff28666a3c2ef3e2844cbc8aadcffe0617a23e90aef" in files.OUR_CLIPS
    monkeypatch.setattr(files, "OUR_CLIPS", frozenset({hashlib.sha256(old).hexdigest()}))
    folder = files.folder_name(MOVIE, "Up", 2009, 1)

    files.write(str(root), MOVIE, folder, old)

    assert files.holds_clip(str(root), MOVIE, folder)


def test_only_a_clip_of_ours_is_given_new_words(root):
    folder = files.folder_name(MOVIE, "Up", 2009, 1)
    place = root / folder / f"{folder}.mp4"
    video = card.clip(card.card_from("Not here", ""))
    files.write(str(root), MOVIE, folder)

    assert files.renew(str(root), MOVIE, folder, video)
    assert plays(place, video)
    assert not files.renew(str(root), MOVIE, folder, video)

    # One changed byte, or a clip with something after it, is somebody's own file.
    for theirs in (b"\x01" + video[1:], video + b"\x00", b"a real trailer"):
        place.write_bytes(theirs)
        assert not files.renew(str(root), MOVIE, folder, files.CLIP.read_bytes())
        assert place.read_bytes() == theirs
        assert not files.holds_clip(str(root), MOVIE, folder)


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


@pytest.mark.parametrize("act", ["write", "renew"])
def test_a_file_put_in_a_clips_place_while_ours_is_being_written_is_kept(root, monkeypatch, act):
    folder = files.folder_name(MOVIE, "Up", 2009, 1)
    place = root / folder / f"{folder}.mp4"
    video = card.clip(card.card_from("Not here", ""))
    if act == "renew":
        files.write(str(root), MOVIE, folder)
    real = Path.write_bytes

    def slow(self, data):
        real(self, data)
        real(place, b"a real trailer")

    monkeypatch.setattr(Path, "write_bytes", slow)

    with pytest.raises(files.TrailerFileError, match="already in the folder"):
        getattr(files, act)(str(root), MOVIE, folder, video)

    assert [path.name for path in (root / folder).iterdir()] == [place.name]
    assert place.read_bytes() == b"a real trailer"


@pytest.mark.parametrize("media", list(MediaType))
def test_a_half_written_clip_left_by_a_stop_does_not_hold_the_title_up(root, media):
    folder = files.folder_name(media, "Up", 2009, 1)
    place = root / files.file_in(media, folder)
    place.parent.mkdir(parents=True)
    left = place.parent / f".{'a1' * 16}.part"
    left.write_bytes(b"half")

    files.write(str(root), media, folder)
    assert files.holds_clip(str(root), media, folder)
    assert not left.exists()

    left.write_bytes(b"half")
    files.delete(str(root), media, folder)
    assert not (root / folder).exists()


def test_a_broken_link_put_in_a_clips_place_while_ours_is_being_written_is_kept(root, tmp_path, monkeypatch):
    folder = files.folder_name(MOVIE, "Up", 2009, 1)
    place = root / folder / f"{folder}.mp4"
    real = Path.write_bytes

    def slow(self, data):
        real(self, data)
        place.symlink_to(tmp_path / "not mounted yet.mp4")

    monkeypatch.setattr(Path, "write_bytes", slow)

    with pytest.raises(files.TrailerFileError, match="already in the folder"):
        files.write(str(root), MOVIE, folder)

    assert place.is_symlink()
    assert [path.name for path in (root / folder).iterdir()] == [place.name]
