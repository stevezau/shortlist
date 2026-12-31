"""The formatting of the owner's own words, and that nothing typed becomes markup of its own."""

from __future__ import annotations

import html
import re
import time
from datetime import date
from html.parser import HTMLParser

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from shortlist.server.services.email import formatting
from shortlist.server.services.email.formatting import Block, blocks, inline_html, inline_text
from shortlist.server.services.email.message import (
    STYLES,
    Design,
    MailTitle,
    build_message,
    contrast,
    readable,
    words_for,
)

STYLE = "color:#111111"
#: The only tags the inside of a line writes. An address inside one holds no quote or angle bracket.
_WRITTEN = re.compile(rf'</?(?:strong|em)>|<a href="(?P<to>[^"<>]*)" style="{STYLE}">|</a>')
#: The pieces a hostile or clumsy owner might type, so that examples often hit the formatting.
_PIECES = st.sampled_from(
    [
        *("*", "**", "[", "]", "(", ")", "!", "|", "- ", "## ", "> ", "---", "<br>", " ", "\n", "<", ">", '"', "'"),
        *("&", "x", "https://", "http://", "mailto:", "javascript:", "data:", "![a](https://e.com/a.png)"),
        *("-> ", " <-", "->", "<-", "| :-: |", "| --: |", "# ", "{user}", "{title}"),
        *("[b](https://e.com)", "</td></tr></table>", "</div>", "<!--", "-->", "<![endif]-->", '" onload="x'),
    ]
)
_TYPED = st.one_of(st.text(max_size=120), st.lists(_PIECES, max_size=80).map("".join))
TITLE = MailTitle("Heat", 1995, "movie", "Why.", url="https://watch.plex.tv/movie/heat")
RED = "#d92b40"
BLUE = "#4f46e5"


def as_html(line: str) -> str:
    return inline_html(line, STYLE)


def sent(parts: str = "ask", design: Design | None = None, **own):
    ready = [TITLE] if parts != "ask" else []
    titles = [TITLE] if parts != "ready" else []
    words = words_for("Alex", "Den", "wait", titles, ready=ready, **own)
    return build_message(
        words,
        titles,
        ready=ready,
        to="a@example.com",
        from_name="Den",
        from_address="f@example.org",
        design=design,
    )


def page_of(message) -> str:
    return message.get_body(("html",)).get_content()


def text_of(message) -> str:
    return message.get_body(("plain",)).get_content()


@pytest.mark.parametrize(
    ("typed", "written", "plain"),
    [
        ("**New** this week", "<strong>New</strong> this week", "New this week"),
        ("A *quiet* one", "A <em>quiet</em> one", "A quiet one"),
        ("**All *of* it**", "<strong>All <em>of</em> it</strong>", "All of it"),
        ("*All **of** it*", "<em>All <strong>of</strong> it</em>", "All of it"),
        ("***New*** films", "<strong><em>New</em></strong> films", "New films"),
        (
            "[Dune](https://en.wikipedia.org/wiki/Dune_(film)) it's",
            f'<a href="https://en.wikipedia.org/wiki/Dune_(film)" style="{STYLE}">Dune</a> it&#x27;s',
            "Dune (https://en.wikipedia.org/wiki/Dune_(film)) it's",
        ),
        (
            "([Den](https://example.com/den's))",
            f'(<a href="https://example.com/den&#x27;s" style="{STYLE}">Den</a>)',
            "(Den (https://example.com/den's))",
        ),
        (
            "See [our *page*](https://example.com/a?b=1&c=2).",
            f'See <a href="https://example.com/a?b=1&amp;c=2" style="{STYLE}">our <em>page</em></a>.',
            "See our page (https://example.com/a?b=1&c=2).",
        ),
        (
            "[Write to me](mailto:films@example.com)",
            f'<a href="mailto:films@example.com" style="{STYLE}">Write to me</a>',
            "Write to me (films@example.com)",
        ),
    ],
)
def test_bold_italic_and_links_are_written_and_read_well_as_plain_text(typed, written, plain):
    assert as_html(typed) == written
    assert inline_text(typed) == plain


@pytest.mark.parametrize(
    "typed",
    [
        "5 * 3 * 2",
        "2*3*4",
        "a ** b ** c",
        "****",
        "******",
        "***a** b",
        "*",
        "[words](javascript:alert(1))",
        "[words](ftp://example.com)",
        "[words](//example.com)",
        "[words](example.com)",
        "<b>bold</b> & <script>alert(1)</script>",
        "Ask at https://example.com/ask, please.",
        "![a](data:image/png;base64,AAAA)",
        "a <br> b",
    ],
)
def test_anything_else_stays_as_typed(typed):
    assert as_html(typed) == html.escape(typed)
    assert inline_text(typed) == typed


def test_an_address_cannot_carry_an_attribute_out_of_its_link():
    written = as_html('[x](https://example.com/"onmouseover="alert(1)) https://example.com/"><img>')

    assert not [match["to"] for match in _WRITTEN.finditer(written) if match["to"]]
    assert "<img" not in written and '"onmouseover' not in written


def test_each_line_is_read_for_what_it_starts_with_or_holds():
    typed = (
        "Hello\n\n- One\n\n- Two\nBye\n-not one\n## Films\n# Shows\n#not one\n"
        "[Go](https://example.com) [Write](mailto:a@example.com)\n[Go](https://example.com) now"
    )

    assert blocks(typed) == [
        Block(lines=("Hello",)),
        Block(formatting.LIST, ("One", "Two")),
        Block(lines=("Bye",)),
        Block(lines=("-not one",)),
        Block(formatting.HEADING, ("Films",)),
        Block(formatting.HEADING, ("Shows",)),
        Block(lines=("#not one",)),
        Block(formatting.BUTTONS, links=(("Go", "https://example.com"), ("Write", "mailto:a@example.com"))),
        Block(lines=("[Go](https://example.com) now",)),
    ]


def test_numbers_that_follow_on_make_one_numbered_list():
    typed = "1. One\n\n2. **Two**\n1. Again\n2. And on\n4. Four\nBye\n3. Three"

    assert blocks(typed) == [
        Block(formatting.STEPS, ("One", "**Two**")),
        Block(formatting.STEPS, ("Again", "And on")),
        Block(lines=("4. Four",)),
        Block(lines=("Bye",)),
        Block(lines=("3. Three",)),
    ]


@pytest.mark.parametrize(
    "typed",
    [
        "24. December",
        "2. Second",
        "1.5 hours",
        "1.",
        "> Look here",
        "---",
        "| a | b |",
        "-> middle <-",
        "![a](x)",
        "a <br> b",
    ],
)
def test_a_line_with_no_mark_of_ours_is_a_plain_paragraph(typed):
    assert blocks(typed) == [Block(lines=(typed,))]
    assert f">{html.escape(typed)}</p>" in page_of(sent(note=typed))
    assert f"\n{typed}\n" in text_of(sent(note=typed))


class TestAnEmailWithFormattedWords:
    def test_a_message_with_none_of_the_marks_is_a_paragraph_per_line_as_before(self):
        look = (
            "font-size:15px;line-height:1.5;margin:0 0 16px;color:#1a1a1e;overflow-wrap:anywhere;word-break:break-word"
        )

        page = page_of(sent(note="Hello & welcome.\n5 * 3 * 2 <films>"))

        assert f'<p style="{look}">Hello &amp; welcome.</p><p style="{look}">5 * 3 * 2 &lt;films&gt;</p>' in page

    def test_bold_italic_lists_and_links_show_in_both_parts(self):
        message = sent(note="**New** films\n- *One*\n- Two", intro="Ask [here](https://example.com).")

        page = page_of(message)
        assert "<strong>New</strong> films</p><ul" in page
        assert re.search(r"<li[^>]*><em>One</em></li><li[^>]*>Two</li></ul>", page)
        assert re.search(
            r'<a href="https://example.com" style="color:#[0-9a-f]{6};font-weight:600;[^"]*">here</a>\.', page
        )
        assert "\nNew films\n\n- One\n- Two\n\nAsk here (https://example.com).\n" in text_of(message)

    def test_a_numbered_list_shows_in_both_parts_close_under_the_line_before_it(self):
        message = sent(note="**Do this:**\n1. Tap *here*\n2. Then <there>\nBye")

        page = page_of(message)
        assert re.search(r"<ol[^>]*><li[^>]*>Tap <em>here</em></li><li[^>]*>Then &lt;there&gt;</li></ol>", page)
        assert re.search(r'margin:0 0 6px;[^"]*"><strong>Do this:</strong></p><ol', page)
        assert "\nDo this:\n\n1. Tap here\n2. Then <there>\n\nBye\n" in text_of(message)

    def test_a_heading_is_the_size_and_colour_of_the_emails_own_and_only_a_later_one_has_room_above(self):
        page = page_of(sent("both", note="## First\nWords\n## Second **part**"))

        own = re.search(r'<h2 style="([^"]*)">Ready to watch</h2>', page)[1]
        first = re.search(r'<h2 style="([^"]*)">First</h2>', page)[1]
        second = re.search(r'<h2 style="([^"]*)">Second <strong>part</strong></h2>', page)[1]
        assert first.startswith(own) and "margin:0 0 6px" in first
        assert second == first.replace("margin:0 0 6px", "margin:8px 0 6px")

    def test_empty_lines_are_left_out_of_both_parts(self):
        spaced, tight = sent(note="\nOne\n\n   \nTwo\n"), sent(note="One\nTwo")

        assert page_of(spaced) == page_of(tight)
        assert text_of(spaced) == text_of(tight)

    @pytest.mark.parametrize("typed", ["   ", "\n\n"])
    def test_a_box_holding_only_spaces_is_an_empty_one(self, typed):
        assert page_of(sent(note=typed, intro=typed, closing=typed)) == page_of(sent())

    ROW = "[Watch *now*](https://example.com/a?b=1&c=2) [What's new](https://example.com/new) [Write](mailto:a@b.co)"
    BUTTON = re.compile(
        r'<a href="([^"]*)" style="display:inline-block;background:([#\w]+);color:(#\w+);border:1px solid (#\w+);'
        r'font-weight:600;font-size:15px;text-decoration:none;padding:9px 15px;[^"]*">'
    )

    @pytest.mark.parametrize("style", STYLES)
    def test_a_line_of_links_in_the_message_is_one_main_button_and_outlines(self, style):
        c = STYLES[style]
        page = page_of(sent(design=Design(style, RED), note=self.ROW))

        assert self.BUTTON.findall(page) == [
            ("https://example.com/a?b=1&amp;c=2", RED, "#ffffff", RED),
            ("https://example.com/new", "transparent", c.heading, c.muted),
            ("mailto:a@b.co", "transparent", c.heading, c.muted),
        ]
        assert ">Watch <em>now</em></a>" in page and ">What&#x27;s new</a>" in page
        # An outline is a border every mail app draws, and it is told from the card it sits on.
        assert "box-shadow" not in page
        assert contrast(c.muted, c.card) >= 3 and contrast(c.heading, c.card) >= 4.5

    @pytest.mark.parametrize("style", STYLES)
    def test_under_the_titles_every_button_is_an_outline(self, style):
        c = STYLES[style]
        page = page_of(sent(design=Design(style, RED), closing=self.ROW))

        assert [found[1:] for found in self.BUTTON.findall(page)] == [("transparent", c.heading, c.muted)] * 3

    def test_a_link_in_a_sentence_stays_a_link(self):
        page = page_of(sent(note="Go [there](https://example.com) now"))

        assert "display:inline-block" not in page.split("<table", 1)[0]
        assert ">there</a> now</p>" in page


HOSTILE = '[x](https://evil.example)**b**<i>"'


class TestWhatIsNamedInBraces:
    @pytest.mark.parametrize(
        ("box", "parts"),
        [
            ("note", "ask"),
            ("intro", "ask"),
            ("intro", "both"),
            ("ready_text", "ready"),
            ("ready_text", "both"),
            ("closing", "ask"),
        ],
    )
    def test_every_message_box_takes_the_name_the_titles_and_the_day(self, box, parts):
        message = sent(parts, today=date(2026, 12, 4), **{box: "{user}: {title}, {titles}, {date}, {month}"})

        titles = "Heat and Heat" if parts == "both" else "Heat"
        assert f">Alex: Heat, {titles}, Dec 4, December</p>" in page_of(message)
        assert f"\nAlex: Heat, {titles}, Dec 4, December\n" in text_of(message)

    @pytest.mark.parametrize("parts", ["ask", "both", "ready"])
    def test_a_name_full_of_markup_is_written_as_it_is_and_makes_none(self, parts):
        boxes = dict.fromkeys(("note", "intro", "ready_text", "closing"), "Hi {user} **{title}**")
        title = MailTitle(HOSTILE, 1995, "movie", "Why.", url="https://watch.plex.tv/movie/heat")
        ready = [title] if parts != "ask" else []
        titles = [title] if parts != "ready" else []
        words = words_for(HOSTILE, "Den", "wait", titles, ready=ready, **boxes)

        message = build_message(
            words, titles, ready=ready, to="a@example.com", from_name="Den", from_address="f@example.org"
        )

        page = page_of(message)
        assert f"Hi {html.escape(HOSTILE)} <strong>{html.escape(HOSTILE)}</strong>" in page
        assert 'href="https://evil.example"' not in page and "<i>" not in page and "<strong>b</strong>" not in page
        assert f"Hi {HOSTILE} {HOSTILE}" in text_of(message)

    def test_a_name_in_braces_in_a_persons_name_is_not_filled_in_again(self):
        words = words_for("{title}", "Den", "wait", [TITLE], note="{user}")
        message = build_message(words, [TITLE], to="a@example.com", from_name="Den", from_address="f@example.org")

        assert ">{title}</p>" in page_of(message)

    def test_the_standard_words_are_left_as_they_are(self):
        assert "It's not on {user} yet." in words_for("Alex", "{user}", "wait", [TITLE]).intro
        words = words_for("Alex", "{user}", "wait", [TITLE])
        message = build_message(words, [TITLE], to="a@example.com", from_name="Den", from_address="f@example.org")

        assert "not on {user} yet." in page_of(message)


class TestTheOwnersHeadingsAndButtons:
    @pytest.mark.parametrize("parts", ["ask", "ready", "both"])
    def test_they_show_wherever_their_part_does_even_on_its_own(self, parts):
        words = {"ready_heading": "On <now>", "ready_button": "Play it", "ask_heading": "Wishes", "ask_button": "Ask"}
        message = sent(parts, **words)
        page, text = page_of(message), text_of(message)

        for shown, heading, button in (
            (parts != "ask", "On &lt;now&gt;", "Play it"),
            (parts != "ready", "Wishes", "Ask"),
        ):
            assert (f">{heading}</h2>" in page) is shown
            assert (f">{button}</a>" in page) is shown
            assert (f"\n{html.unescape(heading).upper()}\n" in text) is shown
            assert (f"{button}: https://" in text) is shown

    @pytest.mark.parametrize("parts", ["ask", "ready"])
    def test_an_email_with_one_part_has_no_standard_heading(self, parts):
        assert "<h2" not in page_of(sent(parts))


class TestTheColourOfALink:
    COLOURS = ("#000000", "#ffffff", "#f5b722", RED, "#808080", "#0b3d91", "#00ff00", "#777777", "#fefefe", "#010101")

    @pytest.mark.parametrize("colour", COLOURS)
    @pytest.mark.parametrize("style", STYLES)
    def test_it_is_the_buttons_colour_made_readable_on_whatever_it_sits_on(self, style, colour):
        c = STYLES[style]
        for surface in (c.card, c.panel):
            assert contrast(readable(colour, surface), surface) >= 4.5

    @pytest.mark.parametrize(("colour", "on"), [(RED, "#ffffff"), ("#f5b722", "#161618"), ("#000000", "#ffffff")])
    def test_a_colour_that_reads_already_is_left_alone(self, colour, on):
        assert readable(colour, on) == colour

    def test_the_standard_amber_is_darkened_on_the_light_card_and_not_on_the_dark_one(self):
        light, dark = (STYLES[style] for style in ("light", "dark"))

        assert readable(light.button, light.card) == "#936e14"
        assert readable(dark.button, dark.card) == dark.button

    @pytest.mark.parametrize("style", STYLES)
    def test_links_in_a_message_and_a_panel_each_read_on_their_own_background(self, style):
        c = STYLES[style]
        link = "[link](https://example.com)"
        page = page_of(sent("both", Design(style, RED), note=f"A {link}", intro=f"D {link}"))

        found = dict(re.findall(r'([AD]) <a href="https://example.com" style="color:(#\w+);font-weight:600;', page))
        surfaces = {"A": c.card, "D": c.panel}
        assert found.keys() == surfaces.keys()
        for where, colour in found.items():
            assert contrast(colour, surfaces[where]) >= 4.5, where


#: Every tag the owner's words may be drawn with, and the attributes each may carry.
_ALLOWED = {
    "p": {"style"},
    "h2": {"style"},
    "ul": {"style"},
    "ol": {"style"},
    "li": {"style"},
    "div": {"style"},
    "strong": set(),
    "em": set(),
    "a": {"href", "style"},
}


class _Drawn(HTMLParser):
    """Checks what the owner's words were drawn as, tag by tag."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.open: list[str] = []

    def handle_starttag(self, tag, attrs):
        assert tag in _ALLOWED, tag
        assert {name for name, _ in attrs} <= _ALLOWED[tag], (tag, attrs)
        for name, value in attrs:
            if name == "href":
                assert re.match(r"(?i)https?://|mailto:", value), value
            elif name == "style":
                assert not re.search(r"(?i)url\(|expression|javascript:|@import|position:", value), value
        self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open and self.open.pop() == tag, f"</{tag}> closes nothing of its own"

    def handle_comment(self, data):
        raise AssertionError(data)

    def handle_decl(self, decl):
        raise AssertionError(decl)

    handle_pi = unknown_decl = handle_decl


@given(_TYPED, st.sampled_from(sorted(STYLES)), st.sampled_from(["", RED, "#ffffff"]))
@settings(deadline=None, max_examples=300)
def test_whatever_is_typed_only_the_emails_own_markup_is_drawn_and_it_breaks_out_of_nothing(typed, style, colour):
    """In all three boxes at once: the message, the way to ask, which sits in the panel, and the closing line."""
    design = Design(style, colour, request_button_color=colour and BLUE)
    message = sent("both", design, note=typed, intro=typed, closing=typed)
    page = page_of(message)

    # The three boxes sit between these, which are the email's own and must be where they always are.
    note = page.split("</h1>", 1)[1].split(">Ready to watch</h2>", 1)[0].rsplit("<h2", 1)[0]
    titles = 'style="border-collapse:collapse"><tr><td width="80"'
    intro = page.split(">Request this one</h2>", 1)[1].rsplit(titles, 1)[0].rsplit("<table", 1)[0]
    after_titles = page.rsplit("</table></div>", 1)[1]
    closing = after_titles.rsplit('<p style="font-size:14px;margin:0;padding-top:14px', 1)[0]
    for part in (note, intro, closing):
        checker = _Drawn()
        checker.feed(part)
        checker.close()
        assert not checker.open, f"left open: {checker.open}"
    assert page.rstrip().endswith("To stop these emails, reply and ask.</p></div></body></html>")
    assert page.count("<body") == page.count("</body>") == page.count("<h1") == 1
    assert "<" not in re.sub(r"https?://\S+|\S+@\S+", "", text_of(message)) or "<" in typed


@given(_TYPED)
@settings(deadline=None)
def test_the_inside_of_a_line_writes_only_bold_italic_and_links(typed):
    line = typed.replace("\n", " ")
    written = as_html(line)

    rest = _WRITTEN.sub("", written)
    assert "<" not in rest and ">" not in rest and '"' not in rest
    for match in _WRITTEN.finditer(written):
        if match["to"] is not None:
            assert re.match(r"(?i)https?://|mailto:", html.unescape(match["to"]))
    open_tags: list[str] = []
    for closing, tag in re.findall(r"<(/?)(\w+)", written):
        if closing:
            assert open_tags.pop() == tag
        else:
            open_tags.append(tag)
    assert not open_tags


@given(st.text(alphabet=st.characters(exclude_characters="*["), max_size=80))
def test_words_without_a_star_a_bracket_or_an_address_are_only_escaped(typed):
    line = typed.replace("\n", " ")
    assert as_html(line) == html.escape(line)
    assert inline_text(line) == line


@pytest.mark.parametrize(
    "typed",
    [
        "*" * 1500,
        "**a" * 500,
        "[" * 700 + "](https://x)" * 60,
        "*a " * 500,
        "|" * 1500,
        "| a " * 375,
        ("|" + " x |" * 30 + "\n") * 12,
        "![" * 750,
        "![a](https://e.com/a.png) " * 55,
        "> " * 750,
        "[![a](https://e.com/a.png)](https://e.com) " * 34,
        "<br>" * 375,
    ],
)
def test_the_longest_message_made_only_of_marks_is_drawn_quickly(typed):
    started = time.monotonic()

    sent("both", note=typed[:1500], intro=typed[:600], closing=typed[:1500])

    assert time.monotonic() - started < 2
