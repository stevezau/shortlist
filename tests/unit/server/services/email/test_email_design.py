"""How the email looks: the light and dark styles, the button's colour, and its image as a banner or a logo."""

from __future__ import annotations

import io
import re
from dataclasses import replace
from datetime import date
from email import message_from_bytes, policy

import pytest
from PIL import Image

from shortlist.server.db.models import User
from shortlist.server.services.email import image, sender
from shortlist.server.services.email.message import (
    DARK,
    IMAGE_POSITIONS,
    LIGHT,
    STYLES,
    Design,
    MailImage,
    build_message,
    contrast,
    html_for,
    shown_size,
    words_for,
)
from shortlist.server.services.settings.validation import VALIDATORS
from tests.log_support import captured_messages
from tests.unit.server.services.email import design_support
from tests.unit.server.services.email.design_support import picture
from tests.unit.server.services.email.email_support import ALEX, world

PICTURE = MailImage(b"\x89PNG\r\n\x1a\n-an-image", "png", 1120, 300)
RED = "#d92b40"
BLUE = "#4f46e5"


def sent(parts: str, stop: bool, design: Design | None = None):
    words, titles, ready, stop_url = design_support.scenario(parts, stop)
    return build_message(
        words,
        titles,
        ready=ready,
        to="alex@example.com",
        from_name="Den",
        from_address="films@example.org",
        stop_url=stop_url,
        design=design,
    )


def page_of(message) -> str:
    return message.get_body(("html",)).get_content()


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("parts", design_support.PARTS)
def test_an_email_with_no_design_chosen_is_the_one_sent_before(parts, stop):
    message = sent(parts, stop, Design())
    before = design_support.before(parts, stop)

    assert page_of(message) == before["html"]
    assert message.get_body(("plain",)).get_content() == before["text"]
    assert [part.get_content_type() for part in message.iter_parts()] == ["text/plain", "text/html"]


@pytest.mark.parametrize("position", [None, *IMAGE_POSITIONS])
@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("parts", design_support.PARTS)
@pytest.mark.parametrize("style", STYLES)
def test_every_colour_in_an_email_is_from_its_style(style, parts, stop, position):
    """``position`` None is an email with no image."""
    design = Design(style, image=PICTURE if position else None, image_position=position or "full")
    page = page_of(sent(parts, stop, design))

    other = STYLES[DARK if style == LIGHT else LIGHT]
    mine = set(vars(STYLES[style]).values())
    assert set(re.findall(r"#[0-9a-f]{6}", page)) <= mine
    assert not {other.page, other.card, other.panel} & set(re.findall(r"background:(#[0-9a-f]{6})", page))
    assert ('name="color-scheme" content="dark"' in page) == (style == DARK)
    assert ("Stop these emails</a>" in page) == stop
    # A banner is written twice: once for Outlook, inside a comment, and once for every other mail app.
    assert page.count("<img") == page.count("image.tmdb.org") + (2 if position == "full" else bool(position))


@pytest.mark.parametrize("position", [None, *IMAGE_POSITIONS])
def test_the_font_is_on_the_card_for_mail_apps_that_drop_the_styles_of_the_body(position):
    design = Design(DARK, image=PICTURE if position else None, image_position=position or "full")
    page = page_of(sent("both", True, design))

    card = re.search(r"<div [^>]*max-width:560px[^>]*>", page)[0]
    assert "font-family:Arial,Helvetica,sans-serif" in card


@pytest.mark.parametrize("style", STYLES)
def test_text_is_readable_on_everything_it_sits_on(style):
    c = STYLES[style]

    for text in (c.heading, c.text, c.muted):
        assert contrast(text, c.card) >= 4.5
    for text in (c.heading, c.muted):
        assert contrast(text, c.panel) >= 4.5
    assert contrast(c.button_text, c.button) >= 4.5
    assert contrast(c.quiet_text, c.quiet) >= 4.5


@pytest.mark.parametrize(
    ("colour", "ink"), [(RED, "#ffffff"), ("#0b3d91", "#ffffff"), ("#ffe45c", "#000000"), ("#FFFFFF", "#000000")]
)
def test_a_chosen_button_colour_gets_the_ink_that_reads_best_on_it(colour, ink):
    page = page_of(sent("ask", False, Design(button_color=colour)))

    assert page.count(f"background:{colour.lower()};color:{ink}") == 2
    assert STYLES[LIGHT].button not in page


@pytest.mark.parametrize("style", STYLES)
def test_with_both_parts_only_the_buttons_that_play_take_the_chosen_colour(style):
    page = page_of(sent("both", False, Design(style, RED)))
    c = STYLES[style]

    watch, request = page.split(f"background:{c.panel}")
    assert f"background:{RED};color:#ffffff" in watch and c.quiet not in watch
    assert f"background:{c.quiet};color:{c.quiet_text}" in request and RED not in request


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize(("colour", "ink"), [(BLUE, "#ffffff"), ("#FFE45C", "#000000")])
def test_a_chosen_request_colour_is_on_every_button_that_requests_and_on_none_that_plays(style, colour, ink):
    c = STYLES[style]
    look = f"background:{colour.lower()};color:{ink}"
    design = Design(style, RED, request_button_color=colour)

    alone, both, ready = (page_of(sent(parts, False, design)) for parts in ("ask", "both", "ready"))

    assert alone.count(look) == 2 and RED not in alone
    watch, request = both.split(f"background:{c.panel}")
    assert request.count(look) == 2 and look not in watch and f"background:{RED}" in watch
    assert look not in ready and c.quiet not in both


@pytest.mark.parametrize("parts", design_support.PARTS)
def test_a_request_colour_that_is_not_one_leaves_the_email_as_it_was(parts):
    assert page_of(sent(parts, False, Design(request_button_color="blue"))) == page_of(sent(parts, False))


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("parts", design_support.PARTS)
def test_without_imdb_links_neither_part_of_the_email_names_imdb(parts, stop):
    titles, ready = design_support.PARTS[parts]
    words = words_for("Alex", "Den", "wait", titles, ready=ready, imdb_links=False, stop_link=stop)
    message = build_message(
        words, titles, ready=ready, to="a@example.com", from_name="Den", from_address="f@example.org"
    )
    usual = sent(parts, False)

    for kind in ("html", "plain"):
        assert "imdb" not in message.get_body((kind,)).get_content().lower()
        assert "imdb.com/title/tt" in usual.get_body((kind,)).get_content()
    assert "Open in Plex" in page_of(message) or "Watch on Plex" in page_of(message)


def test_a_colour_that_is_not_one_leaves_the_standard_button():
    assert page_of(sent("ask", False, Design(button_color="red;x"))) == page_of(sent("ask", False))


@pytest.mark.parametrize("value", ["red", "#fff", "#12345g", "#d92b40;", 7, None])
def test_a_button_colour_that_is_not_six_hex_digits_cannot_be_saved(value):
    assert VALIDATORS["email.button_color"](value) is not None
    assert VALIDATORS["email.button_color"]("") is None
    assert VALIDATORS["email.button_color"](RED) is None


def test_the_image_travels_inside_the_message_under_the_senders_name():
    message = sent("both", True, Design(DARK, image=PICTURE))

    plain, related = message.iter_parts()
    page, image = related.iter_parts()
    assert (plain.get_content_type(), related.get_content_type()) == ("text/plain", "multipart/related")
    assert (image.get_content_type(), image.get_content_disposition()) == ("image/png", "inline")
    assert image.get_content() == PICTURE.data
    cid = image["Content-ID"][1:-1]
    assert cid.endswith("@example.org")
    assert f'<img src="cid:{cid}" alt="Den" width="560" height="150"' in page.get_content()
    assert "http" not in re.search(r'<img src="([^"]*)" alt="Den"', page.get_content())[1]


@pytest.mark.parametrize(
    ("pixels", "position", "shown"),
    [
        ((1120, 300), "full", (560, 150)),
        ((200, 100), "full", (560, 280)),
        ((1120, 300), "left", (240, 64)),
        ((480, 480), "center", (80, 80)),
        ((100, 40), "right", (100, 40)),
        ((1, 900), "left", (1, 80)),
    ],
)
def test_a_banner_fills_the_card_and_a_logo_is_never_bigger_than_its_room_or_its_file(pixels, position, shown):
    assert shown_size(MailImage(b"", "png", *pixels), position) == shown


@pytest.mark.parametrize("position", ["left", "center", "right"])
def test_a_logo_sits_inside_the_card_above_the_headline_on_the_side_chosen(position):
    page = page_of(sent("ask", False, Design(image=PICTURE, image_position=position)))

    logo = re.search(
        r'<td align="(\w+)" style="padding:0 0 16px"><img src="cid:[^"]+" alt="Den" width="240" height="64" ', page
    )
    assert logo and logo[1] == position
    assert page.index("padding:28px") < logo.start() < page.index("<h1")
    assert "overflow:hidden" not in page


def test_an_image_with_nowhere_to_be_read_from_is_left_out():
    words, titles, ready, _ = design_support.scenario("ask", False)

    assert html_for(words, titles, ready, design=Design(image=PICTURE)) == html_for(words, titles, ready)


class TestTheOwnersWordsOverTitlesReadyToWatch:
    ASK, READY = design_support.PARTS["both"]

    def message(self, titles, ready, **own):
        words = words_for("Alex", "Den", "wait", titles, ready=ready, **own)
        return build_message(
            words, titles, ready=ready, to="a@example.com", from_name="Den", from_address="f@example.org"
        )

    def test_with_both_parts_they_take_the_place_of_the_standard_words_in_both_parts_of_the_message(self):
        message = self.message(self.ASK, self.READY, ready_text="Enjoy **these**\n- <One>")

        page, text = page_of(message), message.get_body(("plain",)).get_content()
        assert "Press play" not in page + text
        heading = page.index(">Ready to watch</h2>")
        assert heading < page.index("Enjoy <strong>these</strong></p><ul") < page.index("Seven Copper Kettles")
        assert "READY TO WATCH\n\nEnjoy these\n\n- <One>\n\nSeven Copper Kettles" in text

    def test_with_only_titles_ready_to_watch_they_follow_the_opening_line(self):
        message = self.message([], self.READY, ready_text="Enjoy these")

        assert (
            message.get_body(("plain",))
            .get_content()
            .startswith("Alex, want this one?\n\nPicked for you, and ready to play on Den.\n\nEnjoy these\n\nSeven")
        )
        assert "ready to play on Den.</p><p" in page_of(message) and ">Enjoy these</p><table" in page_of(message)

    def test_with_only_titles_to_request_they_are_left_out(self):
        assert page_of(self.message(self.ASK, [], ready_text="Enjoy these")) == page_of(self.message(self.ASK, []))

    @pytest.mark.parametrize("parts", design_support.PARTS)
    def test_without_them_the_email_is_as_it_was(self, parts):
        titles, ready = design_support.PARTS[parts]

        assert page_of(self.message(titles, ready, ready_text=" \n ")) == page_of(self.message(titles, ready))


class TestWithoutTheStandardWords:
    ASK, READY = design_support.PARTS["both"]
    STANDARD = ("Picked for you", "Based on what", "Press play", "Tap Open in Plex", "ready to play", "not on Den")

    def message(self, titles, ready, **own):
        words = words_for("Alex", "Den", "wait", titles, ready=ready, standard_words=False, **own)
        return build_message(
            words, titles, ready=ready, to="a@example.com", from_name="Den", from_address="f@example.org"
        )

    @pytest.mark.parametrize("parts", design_support.PARTS)
    def test_empty_boxes_write_nothing_and_leave_no_gap(self, parts):
        titles, ready = design_support.PARTS[parts]
        message = self.message(titles, ready)

        page, text = page_of(message), message.get_body(("plain",)).get_content()
        assert not any(words in page + text for words in self.STANDARD)
        assert '<p style="font-size:15px' not in page and "\n\n\n" not in text
        assert text.startswith("Alex, want")
        if parts == "both":
            # A heading with no line under it leaves that line's room over the titles.
            assert page.count('<h2 style="font-size:18px;margin:0 0 16px;') == 2
            assert ">Ready to watch</h2><table" in page and ">Request these</h2><table" in page
            assert "READY TO WATCH\n\nSeven Copper Kettles" in text and "REQUEST THESE\n\nThe Paper Lighthouse" in text
        else:
            assert "</h1><table" in page

    @pytest.mark.parametrize("parts", design_support.PARTS)
    def test_the_owners_own_words_still_show(self, parts):
        titles, ready = design_support.PARTS[parts]
        message = self.message(titles, ready, ready_text="Enjoy these", intro="Ask kindly", note="Hello")

        text = message.get_body(("plain",)).get_content()
        assert not any(words in text for words in self.STANDARD) and "Hello" in text
        assert ("Enjoy these" in text) is bool(ready) and ("Ask kindly" in text) is bool(titles)
        if parts == "both":
            assert page_of(message).count('<h2 style="font-size:18px;margin:0 0 6px;') == 2

    def test_the_subject_headline_headings_and_stop_line_stay(self):
        message = self.message(self.ASK, self.READY)

        assert message["Subject"] == "3 films and shows you might like"
        for words in ("Alex, want any of these?", "Ready to watch", "Request these", "To stop these emails, reply"):
            assert words in page_of(message)

    def test_the_saved_switch_is_sent_and_the_preview_takes_it_unsaved(self, sessions, secrets, monkeypatch):
        box = world(sessions, secrets, monkeypatch)

        assert "Based on what you watch" in sender.preview(box.state, 2, {}).html
        assert "Based on what you watch" not in sender.preview(box.state, 2, {"standard_words": False}).html
        box.set("email.standard_words", False)
        sender.run_email(box.state)

        assert len(box.mail.sent) == 2
        for page in map(page_of, box.mail.sent):
            assert "Based on what you watch" not in page and "add it to your Plex Watchlist" not in page


class TestTheOwnersHeadlineAndClosingLine:
    TITLE = design_support.PARTS["ask"][0][:1]

    def words(self, **own):
        return words_for("Alex", "Den", "wait", self.TITLE, **own)

    def message(self, stop_url: str = "", **own):
        return build_message(
            self.words(stop_link=bool(stop_url), **own),
            self.TITLE,
            to="a@example.com",
            from_name="Den",
            from_address="f@example.org",
            stop_url=stop_url,
        )

    @pytest.mark.parametrize(
        ("typed", "shown"),
        [
            ("", "Alex, want this one?"),
            ("{user}, it's film night", "Alex, it's film night"),
            ("Film night", "Film night"),
            ("  New\tfor {user} and {user}  ", "New for Alex and Alex"),
            ("{top_seed} for {name}", "{top_seed} for {name}"),
        ],
    )
    def test_the_headline_is_the_owners_with_the_persons_name_in_it(self, typed, shown):
        assert self.words(heading=typed).heading == shown

    @pytest.mark.parametrize(
        ("typed", "shown"),
        [
            ("", "A film you might want"),
            ("{user}, new films", "Alex, new films"),
            ("New for {user} and {user}", "New for Alex and Alex"),
            ("{name} {top_seed}", "{name} {top_seed}"),
        ],
    )
    def test_the_subject_has_the_persons_name_in_it_too(self, typed, shown):
        assert self.words(subject=typed).subject == shown
        assert self.message(subject=typed)["Subject"] == shown

    def test_the_subject_and_the_headline_can_hold_the_day(self):
        words = self.words(subject="{user}, picks for {date}", heading="{month}", today=date(2027, 1, 8))
        assert (words.subject, words.heading) == ("Alex, picks for Jan 8", "January")

    def test_the_inbox_line_names_the_titles_first_and_the_opened_email_hides_it(self):
        many = [replace(self.TITLE[0], title=name) for name in ("{date} <1>", "B", "C", "D")]
        shown = [
            words_for("Al", "Den", "wait", many[:n], inbox_line="{titles}|{title}").inbox_line for n in (1, 2, 3, 4)
        ]
        assert [line.split("|")[0] for line in shown] == [
            "{date} <1>",
            "{date} <1> and B",
            "{date} <1>, B and C",
            "{date} <1>, B and 2 more",
        ]
        words = words_for("Al", "Den", "wait", many, inbox_line="{title}", today=date(2027, 1, 8))
        message = build_message(words, many, to="a@example.com", from_name="Den", from_address="f@example.org")
        assert message.get_body(("plain",)).get_content().startswith("{date} <1>\n")
        assert '<div style="display:none;mso-hide:all;max-height:0;overflow:hidden">{date} &lt;1&gt;' in page_of(
            message
        )

    def test_an_image_that_is_online_is_linked_and_not_carried(self):
        design = Design(image=PICTURE, image_url="https://example.com/b.jpg?a=1&b=2")
        message = build_message(
            self.words(), self.TITLE, to="a@example.com", from_name="Den", from_address="f@example.org", design=design
        )
        assert 'src="https://example.com/b.jpg?a=1&amp;b=2"' in page_of(message)
        assert not [part for part in message.walk() if part.get_content_maintype() == "image"]

    def test_a_long_subject_with_an_emoji_is_encoded_whole(self):
        subject = "Alex, your picks from the Den for the month of December are in \U0001f37f, caf\u00e9"
        raw = self.message(subject=subject).as_bytes()

        lines = re.search(rb"^Subject: (.*(?:\n .*)*)", raw, re.M)[1].split(b"\n ")
        assert len(lines) > 1 and all(re.fullmatch(rb"=\?utf-8\?[bq]\?[^? ]+\?=", line) for line in lines)
        assert message_from_bytes(raw, policy=policy.default)["Subject"] == subject

    def test_a_name_cannot_start_a_header_through_the_subject(self):
        name = "Alex\r\nBcc: other@example.com\r\n\r\nA body"
        words = words_for(name, "Den", "wait", self.TITLE, subject="For {user}\r\nCc: x@example.com")
        message = build_message(words, self.TITLE, to="a@example.com", from_name="Den", from_address="f@example.org")

        head = message.as_bytes().split(b"\n\n", 1)[0].decode()
        assert message["Subject"] == "For Alex Bcc: other@example.com A body Cc: x@example.com"
        assert message["Bcc"] is None and message["Cc"] is None
        assert not any(line.startswith(("Bcc:", "Cc:")) for line in head.splitlines())

    def test_a_headline_is_escaped_and_is_never_a_header(self):
        message = self.message(heading="<b>{user}</b>\r\nBcc: other@example.com")

        assert "&lt;b&gt;Alex&lt;/b&gt; Bcc: other@example.com</h1>" in page_of(message)
        assert message["Bcc"] is None and message["Subject"] == "A film you might want"

    @pytest.mark.parametrize("stop_url", ["", design_support.STOP_URL])
    def test_the_closing_line_sits_under_the_titles_and_above_the_line_that_stops_the_emails(self, stop_url):
        message = self.message(stop_url, closing="See you **soon**\n- <One>")

        page, text = page_of(message), message.get_body(("plain",)).get_content()
        stop = "Stop these emails" if stop_url else "To stop these emails, reply and ask."
        assert page.index("</table>") < page.index("See you <strong>soon</strong></p><ul") < page.index(stop)
        assert "&lt;One&gt;</li>" in page
        assert "\n\nSee you soon\n\n- <One>\n\n" in text
        assert text.rstrip().endswith(f"{stop}: {stop_url}" if stop_url else stop)

    def test_no_closing_line_leaves_the_email_as_it_was(self):
        assert page_of(self.message(closing=" \n ")) == page_of(self.message())


def test_no_mail_app_is_told_to_draw_the_banner_wider_than_its_screen_or_to_resize_the_text():
    page = page_of(sent("both", False, Design(image=PICTURE)))

    outlook, others = re.search(
        r"<!--\[if mso\]>(<img [^>]*>)<!\[endif\]--><!--\[if !mso\]><!-->(<img [^>]*>)", page
    ).groups()
    assert 'width="560" height="150"' in outlook
    assert 'width="100%" style="display:block;width:100%;height:auto;' in others and "height=" not in others
    assert outlook.replace('width="560" height="150"', 'width="100%"') == others
    resize = "-webkit-text-size-adjust:100%;text-size-adjust:100%"
    assert re.search(rf'<body style="[^"]*;{resize}">', page) and re.search(
        rf'<div style="max-width:560px;[^"]*;{resize}', page
    )
    assert 'content="width=device-width,initial-scale=1"' in page


def test_a_button_the_owner_typed_is_the_size_of_a_titles_button():
    page = page_of(sent("ask", False, Design()))
    title = re.search(r"font-size:15px;text-decoration:none;padding:10px 16px;border-radius:8px", page)
    words = words_for("Alex", "Den", "wait", design_support.PARTS["ask"][0], note="[Go](https://example.com)")
    typed = html_for(words, design_support.PARTS["ask"][0])

    # 10 and 16 pixels of padding on one, 9 and 15 and a border of 1 on the other.
    assert (
        title
        and "border:1px solid #f5b722;font-weight:600;font-size:15px;text-decoration:none;padding:9px 15px;" in typed
    )


def test_a_page_reads_the_image_and_library_posters_from_where_it_is_told():
    words, titles, ready, _ = design_support.scenario("both", False)

    page = html_for(
        words,
        titles,
        ready,
        design=Design(image=PICTURE),
        image_src="/base/api/email/image?v=1&x",
        image_alt='Den "films"',
        poster_src=lambda title: f"/base/api/picks/{title.rating_key}/poster" if title.rating_key else title.poster_url,
    )

    assert '<img src="/base/api/email/image?v=1&amp;x" alt="Den &quot;films&quot;"' in page
    assert '<img src="/base/api/picks/7/poster"' in page
    assert '<img src="https://image.tmdb.org/t/p/w154/paper.jpg"' in page


class TestTheSavedImage:
    def test_a_wide_picture_is_scaled_down_and_kept_as_a_jpeg(self, tmp_path):
        image.save(tmp_path, image.normalize(picture((2240, 800))))

        saved = image.load(tmp_path)
        assert (saved.subtype, saved.width, saved.height) == ("jpeg", 1120, 400)
        assert Image.open(io.BytesIO(saved.data)).size == (1120, 400)
        assert [path.name for path in (tmp_path / "email").iterdir()] == ["image"]

    def test_a_see_through_picture_stays_a_png_at_its_own_size(self, tmp_path):
        image.save(tmp_path, image.normalize(picture((600, 200), "RGBA", (200, 30, 30, 0))))

        saved = image.load(tmp_path)
        kept = Image.open(io.BytesIO(saved.data))
        assert (saved.subtype, kept.size, kept.getpixel((0, 0))[3]) == ("png", (600, 200), 0)

    def test_a_picture_that_only_could_be_see_through_is_a_jpeg(self):
        assert image.normalize(picture((10, 10), "RGBA", (200, 30, 30, 255))).startswith(b"\xff\xd8\xff")

    def test_a_new_picture_replaces_the_old_one_and_has_a_new_version(self, tmp_path):
        image.save(tmp_path, image.normalize(picture((10, 10))))
        first = image.load(tmp_path)
        image.save(tmp_path, image.normalize(picture((20, 10), colour=(0, 0, 200))))

        second = image.load(tmp_path)
        assert second.data != first.data
        assert [path.name for path in (tmp_path / "email").iterdir()] == ["image"]

    def test_removing_it_says_whether_there_was_one(self, tmp_path):
        image.save(tmp_path, image.normalize(picture((10, 10))))

        assert image.remove(tmp_path) is True
        assert image.remove(tmp_path) is False
        assert image.load(tmp_path) is None

    @pytest.mark.parametrize("raw", [b"not a picture", b"", picture((10, 10))[:40]])
    def test_bytes_that_are_not_a_picture_are_refused(self, raw):
        with pytest.raises(ValueError, match="isn't an image we can read"):
            image.normalize(raw)

    def test_a_picture_with_too_many_pixels_is_refused_before_it_is_decoded(self):
        with pytest.raises(ValueError, match="too large"):
            image.normalize(picture((9000, 9000), "L", 0))

    @pytest.mark.parametrize("content", [b"<html>not a picture</html>", b""])
    def test_a_file_that_is_not_a_picture_is_logged_and_left_out(self, tmp_path, content):
        (tmp_path / "email").mkdir()
        (tmp_path / "email" / "image").write_bytes(content)

        with captured_messages("WARNING") as messages:
            assert image.load(tmp_path) is None
        assert any("left out" in message for message in messages)

    def test_an_image_that_cannot_be_read_is_logged_and_left_out(self, tmp_path):
        # A folder where the file should be: it is there and cannot be read.
        (tmp_path / "email" / "image").mkdir(parents=True)

        assert image.load(tmp_path) is None


class TestTheDesignOfWhatIsSent:
    @pytest.fixture
    def mailing(self, sessions, secrets, monkeypatch, tmp_path):
        return world(sessions, secrets, monkeypatch, config_dir=tmp_path)

    def test_every_email_of_a_pass_carries_the_saved_design(self, mailing, tmp_path):
        image.save(tmp_path, image.normalize(picture((40, 10))))
        mailing.set("email.style", DARK)
        mailing.set("email.button_color", RED)
        mailing.set("email.image_position", "right")
        mailing.set("email.heading", "{user}'s films")
        mailing.set("email.closing", "Enjoy.")

        sender.run_email(mailing.state)

        assert len(mailing.mail.sent) == 2
        for message in mailing.mail.sent:
            page = page_of(message)
            carried = message.get_payload()[1].get_payload()[1]
            assert f"background:{STYLES[DARK].card}" in page and f"background:{RED};color:#ffffff" in page
            assert f'src="cid:{carried["Content-ID"][1:-1]}" alt="Movies at our place" width="40"' in page
            assert '<td align="right"' in page
            assert "alex&#x27;s films</h1>" in page or "sam&#x27;s films</h1>" in page
            assert "Enjoy.</p>" in page
            assert carried.get_content() == image.load(tmp_path).data

    def test_the_saved_request_colour_subject_and_closing_button_are_sent_and_previewed(self, mailing):
        mailing.set("email.overseerr_url", "https://requests.example.com")
        mailing.set("email.request_in", "overseerr")
        mailing.set("email.request_button_color", BLUE)
        mailing.set("email.imdb_links", False)
        mailing.set("email.subject", "{user}, look")
        mailing.set("email.closing", "[Request more](https://requests.example.com/discover)")

        sender.run_email(mailing.state)
        preview = sender.preview(mailing.state, 2, {})

        # A button the owner typed is an outline even when it goes where people request.
        typed = '<a href="https://requests.example.com/discover" style="display:inline-block;background:transparent;'
        for page in (*map(page_of, mailing.mail.sent), preview.html):
            assert typed in page and f"background:{BLUE};color:#ffffff" in page
            assert "imdb" not in page.lower()
        assert sorted(message["Subject"] for message in mailing.mail.sent) == ["alex, look", "sam, look"]

    @pytest.mark.parametrize("pool", [3, 0])
    def test_the_preview_draws_the_link_to_imdb_without_looking_anything_up(self, sessions, secrets, monkeypatch, pool):
        """``pool`` 0 is somebody with nothing to offer, who is shown sample titles."""
        box = world(sessions, secrets, monkeypatch, pool=pool)
        link = '<a href="#" style="color:#1a1a1e;font-weight:600;text-decoration:none"><span'

        on = sender.preview(box.state, 2, {})
        off = sender.preview(box.state, 2, {"imdb_links": False})
        box.set("email.imdb_links", False)
        saved_off = sender.preview(box.state, 2, {})

        assert ("sample" in on.html) is (pool == 0)
        assert on.html.count(link) == on.html.count("Open in Plex</a>") >= 2
        assert "IMDb" not in off.html and "IMDb" not in saved_off.html
        assert sender.preview(box.state, 2, {"imdb_links": True}).html == on.html
        assert box.imdb_asked == []

    def test_a_sent_email_never_has_a_link_to_imdb_that_goes_nowhere(self, mailing):
        mailing.imdb[ALEX * 100 + 1] = "tt0113277"

        sender.run_email(mailing.state)

        alex = next(page_of(m) for m in mailing.mail.sent if "alex film 1" in page_of(m))
        assert alex.count(">IMDb</span>") == 1 and 'href="https://www.imdb.com/title/tt0113277/"' in alex
        assert all('href="#"' not in page_of(message) for message in mailing.mail.sent)

    def test_the_owners_words_over_the_titles_ready_to_watch_are_previewed_saved_or_typed(
        self, sessions, secrets, monkeypatch
    ):
        box = world(sessions, secrets, monkeypatch, pool=0)
        box.set("email.ready_text", "Saved **words**")

        both = sender.preview(box.state, 2, {"ready_count": 2})
        typed = sender.preview(box.state, 2, {"ready_count": 2, "ready_text": "Typed"})

        assert both.words.ready_text == "Saved **words**" and "Saved <strong>words</strong></p>" in both.html
        assert typed.words.ready_text == "Typed"
        assert (
            sender.preview(box.state, 2, {"ready_count": 2, "ready_text": ""}).words.ready_text
            == "Press play any time."
        )

    def test_an_image_that_cannot_be_used_never_stops_the_email(self, mailing, tmp_path):
        (tmp_path / "email").mkdir()
        (tmp_path / "email" / "image").write_bytes(b"not a picture")

        result = sender.run_email(mailing.state)

        assert result["detail"].startswith("Sent 2 emails")
        assert all('<img src="cid:' not in page_of(message) for message in mailing.mail.sent)

    def test_the_test_email_has_the_design_too(self, mailing, tmp_path):
        image.save(tmp_path, image.normalize(picture((40, 10))))
        mailing.set("email.style", DARK)
        with mailing.sessions() as session:
            session.query(User).filter_by(user_type="owner").update({"email_address": "owner@example.com"})
            session.commit()

        ok, _ = sender.send_test(mailing.state)

        assert ok
        assert 'content="dark"' in page_of(mailing.mail.sent[0]) and '<img src="cid:' in page_of(mailing.mail.sent[0])

    def test_the_preview_is_the_email_with_its_pictures_read_from_this_server(self, mailing, tmp_path):
        image.save(tmp_path, image.normalize(picture((40, 10))))
        mailing.state.base_path = "/shortlist"
        with mailing.sessions() as session:
            alex = session.query(User.id).filter_by(username="alex").scalar()

        saved = sender.preview(mailing.state, alex, {})
        chosen = sender.preview(
            mailing.state,
            alex,
            {"style": DARK, "button_color": RED, "image_position": "center", "heading": "For {user}", "closing": "Bye"},
        )

        version = image.load(tmp_path).version
        assert f'<img src="/shortlist/api/email/image?v={version}" alt="Movies at our place" width="560"' in saved.html
        assert "alex film 1 (2022)" in saved.html and "https://image.tmdb.org/t/p/w154/poster.jpg" in saved.html
        assert f"background:{STYLES[LIGHT].card}" in saved.html
        assert f"background:{STYLES[DARK].card}" in chosen.html and f"background:{RED}" in chosen.html
        assert '<td align="center"' in chosen.html and ">For alex</h1>" in chosen.html and ">Bye</p>" in chosen.html
        assert chosen.words.closing == "Bye"
        assert "cid:" not in saved.html
