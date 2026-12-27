"""The clip a trailer row plays."""

from __future__ import annotations

import io

import av
import pytest
from PIL import Image, ImageChops

from shortlist.server.services.trailers import card

OWN = card.card_from("We don't have this one yet", "Tap the bookmark and we'll find it")


@pytest.mark.parametrize("wording", [card.Card(), OWN])
def test_a_clip_is_8_seconds_of_the_words_with_silence_in_formats_plex_plays_as_they_are(wording):
    with av.open(io.BytesIO(card.clip(wording))) as clip:
        video, audio = clip.streams.video[0], clip.streams.audio[0]
        frames = [frame.to_image() for frame in clip.decode(video)]
        assert (video.codec_context.name, audio.codec_context.name) == ("h264", "aac")
        assert (video.width, video.height, video.pix_fmt) == (1280, 720, "yuv420p")
        assert len(frames) / video.average_rate == 8

    drawn = Image.open(io.BytesIO(card.picture(wording)))
    for frame in (frames[0], frames[-1]):
        # Off by a little from the encoding, never by a letter.
        assert ImageChops.difference(frame, drawn).convert("L").point(lambda p: 255 * (p > 90)).getbbox() is None


def test_a_blank_line_is_the_standard_one():
    assert card.card_from("  ", "") == card.Card()
    assert card.card_from(" Not \n here ", "") == card.Card("Not here", card.LINE)


def test_emoji_the_font_cannot_draw_are_left_out_of_the_words():
    worded = card.card_from("🍿 Not here ❤️ yet", "👩‍👩‍👧 🇦🇺")

    assert worded == card.Card("Not here yet", card.LINE)


def test_the_longest_words_stay_inside_the_picture():
    longest = card.card_from("W" * card.MAX_HEADING_CHARS, "W" * card.MAX_LINE_CHARS)

    picture = Image.open(io.BytesIO(card.picture(longest)))

    plain = Image.new("RGB", picture.size, picture.getpixel((0, 0)))
    left, top, right, bottom = ImageChops.difference(picture, plain).getbbox()
    assert left >= 40 and top >= 40
    assert right <= picture.width - 40 and bottom <= picture.height - 40


def test_only_an_unchanged_clip_counts_as_signed():
    clip = card.clip(card.Card())

    assert card.is_signed(clip)
    assert not card.is_signed(clip[:-1])
    assert not card.is_signed(clip + b"\x00")
    assert not card.is_signed(clip[:100] + bytes([clip[100] ^ 1]) + clip[101:])
    assert not card.is_signed(b"")
    assert not card.is_signed(card.signed(b""))
