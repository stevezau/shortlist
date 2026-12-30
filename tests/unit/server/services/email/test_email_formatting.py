"""The formatting of the owner's own words, and that nothing typed becomes markup of its own."""

from __future__ import annotations

import html
import re
import time
from html.parser import HTMLParser

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from shortlist.server.services.email import formatting
from shortlist.server.services.email.formatting import Block, Picture, blocks, inline_html, inline_text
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
        *("-> ", " <-", "->", "<-", "| :-: |", "| --: |"),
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
        (
            "See [our *page*](https://example.com/a?b=1&c=2).",
            f'See <a href="https://example.com/a?b=1&amp;c=2" style="{STYLE}">our <em>page</em></a>.',
            "See our page (https://example.com/a?b=1&c=2).",
        ),
        (
            "Ask at https://example.com/ask, please.",
            f'Ask at <a href="https://example.com/ask" style="{STYLE}">https://example.com/ask</a>, please.',
            "Ask at https://example.com/ask, please.",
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
        "*",
        "[words](javascript:alert(1))",
        "[words](ftp://example.com)",
        "[words](//example.com)",
        "[words](example.com)",
        "<b>bold</b> & <script>alert(1)</script>",
        "A picture ![here](https://example.com/a.png) in a sentence",
        "![a](http://example.com/not-https.png)",
        "![a](data:image/png;base64,AAAA)",
        "a <br> b",
    ],
)
def test_anything_else_stays_as_typed(typed):
    assert as_html(typed) == html.escape(typed)
    assert inline_text(typed) == typed


def test_an_address_cannot_carry_an_attribute_out_of_its_link():
    written = as_html('[x](https://example.com/"onmouseover="alert(1)) https://example.com/"><img>')

    assert [match["to"] for match in _WRITTEN.finditer(written) if match["to"]] == [
        "https://example.com/",
        "https://example.com/",
    ]
    assert "<img" not in written and '"onmouseover' not in written


def test_each_line_is_read_for_what_it_starts_with_or_holds():
    typed = (
        "Hello\n- One\n- Two\nBye\n-not one\n## Films\n# Shows\n#not one\n> **Look**\n> here\n>not one\n---\n-- no\n"
        "[Go](https://example.com) [Write](mailto:a@example.com)\n[Go](https://example.com) now\n"
        "![a](https://example.com/a.png) [![b](https://example.com/b.png)](https://example.com)\n"
        "| a | b |\n| --- | --- |\n| 1 |\n| 2 | 3 | 4 |\n| not a row"
    )

    assert blocks(typed) == [
        Block(lines=("Hello",)),
        Block(formatting.LIST, ("One", "Two")),
        Block(lines=("Bye",)),
        Block(lines=("-not one",)),
        Block(formatting.HEADING, ("Films",)),
        Block(formatting.HEADING, ("Shows",)),
        Block(lines=("#not one",)),
        Block(formatting.BOX, ("**Look**", "here")),
        Block(lines=(">not one",)),
        Block(formatting.DIVIDER),
        Block(lines=("-- no",)),
        Block(formatting.BUTTONS, links=(("Go", "https://example.com"), ("Write", "mailto:a@example.com"))),
        Block(lines=("[Go](https://example.com) now",)),
        Block(
            formatting.PICTURES,
            pictures=(
                Picture("a", "https://example.com/a.png"),
                Picture("b", "https://example.com/b.png", "https://example.com"),
            ),
        ),
        Block(formatting.TABLE, rows=(("a", "b"), ("1", ""), ("2", "3")), header=True, align=("left", "left")),
        Block(lines=("| not a row",)),
    ]


@pytest.mark.parametrize(
    ("typed", "columns", "rows", "header"),
    [
        ("| a |", 1, 1, False),
        ("| a | b |\n| c | d |", 2, 2, False),
        ("| a | b | c | d | e |\n| f |", 4, 2, False),
        ("| a | b |\n|---|:-:|", 2, 1, True),
        ("| a | b |\n| c | d |\n| --- | --- |", 2, 3, False),
    ],
)
def test_a_table_has_the_columns_of_its_first_row_and_four_at_most(typed, columns, rows, header):
    (table,) = blocks(typed)

    assert (len(table.rows), table.header) == (rows, header)
    assert {len(row) for row in table.rows} == {columns}


@pytest.mark.parametrize("typed", ["![a](https://e.com/1.png) " * 4, "![a](https://e.com/a.png) and words", "![a](x)"])
def test_more_than_three_pictures_or_a_picture_beside_words_is_no_row_of_pictures(typed):
    assert [block.kind for block in blocks(typed.strip())] == [formatting.PARAGRAPH]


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

    def test_a_heading_is_the_size_and_colour_of_the_emails_own_and_only_a_later_one_has_room_above(self):
        page = page_of(sent("both", note="## First\nWords\n## Second **part**"))

        own = re.search(r'<h2 style="([^"]*)">Ready to watch</h2>', page)[1]
        first = re.search(r'<h2 style="([^"]*)">First</h2>', page)[1]
        second = re.search(r'<h2 style="([^"]*)">Second <strong>part</strong></h2>', page)[1]
        assert first.startswith(own) and "margin:0 0 6px" in first
        assert second == first.replace("margin:0 0 6px", "margin:8px 0 6px")

    @pytest.mark.parametrize("style", STYLES)
    def test_a_highlight_box_holds_its_lines_with_the_buttons_colour_on_its_edge(self, style):
        c = STYLES[style]
        page = page_of(sent(design=Design(style, RED), closing="> **Look**\n> at [this](https://example.com)\nAfter"))

        box = re.search(r'<div style="background:(#\w+);border-left:3px solid (#\w+);[^"]*">(.*?)</div>', page)
        assert (box[1], box[2]) == (c.panel, RED)
        first, second = re.findall(r'<p style="[^"]*?margin:(\d)px 0 0;color:(#\w+);[^"]*">', box[3])
        assert first == ("0", c.heading) and second == ("4", c.muted)
        assert "<strong>Look</strong></p>" in box[3] and ">this</a></p>" in box[3]
        assert page.index("</div>", box.start()) < page.index(">After</p>")

    def test_a_box_among_titles_to_request_is_told_from_the_panel_it_sits_on(self):
        c = STYLES["light"]
        page = page_of(sent("both", intro="> Ask kindly"))

        assert f'<div style="background:{c.card};border-left:3px solid {c.button}' in page.split(c.panel, 1)[1]

    def test_a_divider_is_a_line_in_the_rule_colour_that_outlook_draws_too(self):
        page = page_of(sent(note="One\n---\nTwo"))

        assert f'>One</p><div style="border-top:1px solid {STYLES["light"].rule};' in page
        assert '">&nbsp;</div><p' in page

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

    CELL_BUTTON = re.compile(
        r'<a href="([^"]*)" style="display:inline-block;background:([#\w]+);color:(#\w+);border:1px solid (#\w+);'
        r'font-weight:600;font-size:14px;text-decoration:none;padding:8px 10px;[^"]*">([^<]*)</a>'
    )
    TABLES = (
        "| Ask | More |\n| --- | --- |\n"
        "| [Request a title](https://requests.example.com) | [Home](https://example.com) |",
        "| **Ask**<br>[Request a title](https://requests.example.com) | **More**<br>[Home](https://example.com) |",
    )

    @pytest.mark.parametrize("typed", TABLES)
    @pytest.mark.parametrize(
        ("where", "first"),
        [
            ("closing", ("transparent", "#1a1a1e", "#55555c")),
            ("note", ("#f5b722", "#1a1a1e", "#f5b722")),
            ("ready_text", ("#f5b722", "#1a1a1e", "#f5b722")),
            ("intro", ("#f5b722", "#1a1a1e", "#f5b722")),
        ],
    )
    def test_a_line_of_links_in_a_cell_is_buttons_with_the_looks_of_where_it_is_typed(self, typed, where, first):
        """Each cell is a row of its own. A link to where people request looks like any other."""
        design = Design(request_button_color=BLUE)
        page = page_of(sent("both", design, overseerr=True, **{where: typed}))

        assert [(found[0], found[1:4], found[4]) for found in self.CELL_BUTTON.findall(page)] == [
            ("https://requests.example.com", first, "Request a title"),
            ("https://example.com", first, "Home"),
        ]
        text = text_of(sent("both", **{where: typed}))
        assert "Request a title (https://requests.example.com)" in text and "Home (https://example.com)" in text

    def test_a_link_with_other_words_in_a_cell_stays_a_link(self):
        page = page_of(sent(closing="| See [Home](https://home.example.com) | b |"))

        assert not self.CELL_BUTTON.search(page) and ">Home</a> </p>" not in page and ">Home</a></p>" in page

    def test_a_link_in_a_sentence_stays_a_link(self):
        page = page_of(sent(note="Go [there](https://example.com) now"))

        assert "display:inline-block" not in page.split("<table", 1)[0]
        assert ">there</a> now</p>" in page

    def test_a_picture_alone_on_a_line_is_never_wider_than_the_text_or_than_itself(self):
        page = page_of(sent(note='![The "sea" <at> night](https://example.com/a.png?x=1&y=2)'))

        assert (
            '<img src="https://example.com/a.png?x=1&amp;y=2" alt="The &quot;sea&quot; &lt;at&gt; night" width="100%" '
            'style="display:block;width:auto;max-width:100%;height:auto;border:0;border-radius:8px;margin:0 0 16px">'
        ) in page

    def test_a_picture_can_be_pressed(self):
        page = page_of(sent(note="[![Logo](https://example.com/a.png)](https://example.com/home)"))

        assert (
            '<a href="https://example.com/home" style="text-decoration:none"><img src="https://example.com/a.png"'
            in page
        )

    @pytest.mark.parametrize(("count", "share"), [(2, "50%"), (3, "33%")])
    def test_two_or_three_pictures_on_a_line_share_its_width_equally(self, count, share):
        typed = " ".join(f"![p{n}](https://example.com/{n}.png)" for n in range(count))

        page = page_of(sent(note=typed))

        row = re.search(
            r'<table role="presentation" width="100%"[^>]*table-layout:fixed"><tr>(.*?)</tr></table>', page
        )[1]
        assert row.count(f'<td width="{share}" valign="top"') == row.count("<img") == count
        assert row.count("width:100%;height:auto") == count

    def test_a_table_with_a_header_has_named_columns_and_rules_between_rows(self):
        typed = "| Night | Film |\n| --- | --- |\n| **Friday** | See [Heat](https://example.com/heat) |\n| Saturday |"

        page = page_of(sent(note=typed))

        table = re.search(r'<table width="100%" cellpadding="0" cellspacing="0" style="[^"]*">(.*?)</table>', page)[1]
        assert table.count("<tr>") == 3 and table.count("<th ") == 2 and table.count("<td ") == 4
        assert "border-top" not in table.split("</tr>")[0] and table.count("border-top:1px solid #e2e2e6") == 4
        assert ">Night</p></th>" in table and "<strong>Friday</strong></p></td>" in table and ">Heat</a></p>" in table

    @pytest.mark.parametrize("style", STYLES)
    def test_a_table_without_a_header_is_tiles_that_a_phone_shows_two_across(self, style):
        c = STYLES[style]
        cell = "![FM](https://example.com/fm.png)<br>**[Den FM](https://example.com/fm)**<br>Music for every mood"
        page = page_of(sent(design=Design(style), closing=f"| {cell} | Two | Three |\n| Four |"))

        tiles = re.findall(r'<div class="tile" style="([^"]*)">(.*?)</div>', page)
        assert len(tiles) == 4
        # The gap is only between two tiles, so the outer ones reach the edges of the text: 3 x 32 + 2 x 2 = 100.
        assert [re.search(r"width:(\d+)%;.*margin:0 (\d)%? 8px 0;", look).groups() for look, _ in tiles] == [
            ("32", "2"),
            ("32", "2"),
            ("32", "0"),
            ("32", "0"),
        ]
        assert all("min-width:130px;max-width:100%;" in look and f"background:{c.panel}" in look for look, _ in tiles)
        assert tiles[0][1].startswith(
            '<img src="https://example.com/fm.png" alt="FM" width="100%" style="display:block;width:100%;'
        )
        assert ">Den FM</a></strong></p>" in tiles[0][1] and ">Music for every mood</p>" in tiles[0][1]
        assert "<br" not in page
        phones = "@media (max-width:480px){.tile{width:49%!important;margin-right:2%!important}"
        assert phones + ".tile:nth-child(even){margin-right:0!important}}" in page.split("</head>")[0]
        # Outlook draws no box beside another, so each row is also a table only it reads.
        assert page.count("<!--[if mso]><table") == page.count("</table><![endif]-->") == 2

    def test_tiles_under_a_heading_get_the_room_the_emails_own_headings_leave(self):
        under, alone = (page_of(sent(note=f"{before}| a | b |")) for before in ("## Explore\n", "Words\n"))

        assert '</h2><div style="margin:10px 0 8px"><div style="font-size:0">' in under
        assert '</p><div style="margin:0 0 8px"><div style="font-size:0">' in alone

    def test_an_email_without_tiles_has_no_style_for_them(self):
        assert ".tile" not in page_of(sent(note="| a | b |\n| --- | --- |\n| c | d |"))

    def test_the_plain_text_says_all_of_it_without_a_mark_or_a_tag(self):
        typed = (
            "## Films\n> **Look**\n> at [this](https://example.com)\n---\n"
            "[Watch](https://example.com/w) [Write](mailto:a@b.co)\n"
            "![The sea](https://example.com/a.png)\n[![Logo](https://example.com/l.png)](https://example.com/home)\n"
            "| Night | Film |\n| --- | --- |\n"
            "| ![x](https://example.com/x.png)<br>**Friday** | [Heat](https://example.com/h) |\nEnd"
        )

        text = text_of(sent(note=typed))

        assert (
            "\nFilms\n\nLook\nat this (https://example.com)\n\n\nWatch: https://example.com/w\nWrite: a@b.co\n\n"
            "The sea\n\nLogo (https://example.com/home)\n\nNight | Film\nx Friday | Heat (https://example.com/h)\n\nEnd\n"
        ) in text
        assert "<" not in text.split("Films", 1)[1].split("End")[0]


SPACER = '<div style="height:{0}px;line-height:{0}px;font-size:1px">&nbsp;</div>'


class TestAnEmptyLine:
    #: One of every kind of block, each a line or two.
    KINDS = (
        "Words",
        "## Heading",
        "[Go](https://example.com) [More](https://example.com/more)",
        "- one\n- two",
        "> boxed\n> again",
        "---",
        "| a | b |\n| --- | --- |\n| c | d |",
        "| tile | tile |",
        "![x](https://example.com/x.png)",
    )

    @pytest.mark.parametrize(("empty", "room"), [(1, 22), (2, 44), (3, 66), (4, 66), (9, 66)])
    def test_each_one_between_two_lines_is_a_line_of_room_up_to_three(self, empty, room):
        message = sent(note="One" + "\n" * (empty + 1) + "Two")

        assert f">One</p>{SPACER.format(room)}<p" in page_of(message)
        assert "\nOne\n" + "\n" * min(empty, 3) + "\nTwo\n" in text_of(message)

    @pytest.mark.parametrize("typed", ["\n\nOne\nTwo\n\n", " \n\t\nOne\nTwo\n \n", "One\nTwo"])
    def test_those_before_the_first_line_and_after_the_last_are_nothing(self, typed):
        assert page_of(sent(note=typed, closing=typed)) == page_of(sent(note="One\nTwo", closing="One\nTwo"))
        assert "line-height:22px" not in page_of(sent(note=typed))

    @pytest.mark.parametrize("after", KINDS)
    @pytest.mark.parametrize("before", KINDS)
    @pytest.mark.parametrize("style", STYLES)
    def test_it_is_the_same_room_between_any_two_kinds(self, style, before, after):
        design = Design(style)
        apart, together = (page_of(sent(design=design, closing=f"{before}{gap}{after}")) for gap in ("\n\n", "\n"))

        assert apart.count(SPACER.format(22)) == 1 and "line-height:22px" not in together
        # A paragraph, a heading or a divider on each side is drawn the same with the room or without it.
        if not {before, after} - {"Words", "---"}:
            assert apart.replace(SPACER.format(22), "") == together
        assert text_of(sent(closing=f"{before}\n\n{after}")).count("\n\n\n") == 1

    @pytest.mark.parametrize(
        ("typed", "kinds"),
        [
            ("- a\n\n- b", ["list", "space", "list"]),
            ("> a\n\n> b", ["box", "space", "box"]),
            ("| a |\n\n| b |", ["table", "space", "table"]),
            ("| a |\n| - |\n| b |\n\n\n| c |\n| - |\n| d |", ["table", "space", "table"]),
            ("- a\n- b", ["list"]),
            ("| a |\n| b |", ["table"]),
        ],
    )
    def test_it_ends_a_list_a_box_or_a_table_so_two_can_follow_each_other(self, typed, kinds):
        assert [block.kind for block in blocks(typed)] == kinds

    def test_the_limit_counts_what_is_typed_and_the_way_to_ask_and_to_watch_take_them_too(self):
        message = sent("both", intro="Ask\n\nkindly", ready_text="Play\n\nnow")

        assert page_of(message).count(SPACER.format(22)) == 2
        assert words_for("Alex", "Den", "wait", [TITLE], intro=" \n ").intro.startswith("Picked for you")


class TestACentredLine:
    CENTRE = ' align="center" style="'

    def test_a_line_between_arrows_is_centred_whatever_it_is_and_the_plain_text_has_no_arrows(self):
        typed = (
            "-> Hello **there** <-\n-> ## Films <-\n## -> Shows <-\n"
            "-> [Go](https://example.com) [More](https://example.com/more) <-\n"
            "-> [one link](https://example.com/one) <-\n->   ![x](https://example.com/x.png)   <-"
        )
        message = sent(note=typed)

        page, text = page_of(message), text_of(message)
        assert re.search(r'<p align="center" style="[^"]*;text-align:center">Hello <strong>there</strong></p>', page)
        for heading in ("Films", "Shows"):
            assert re.search(rf'<h2 align="center" style="[^"]*;text-align:center">{heading}</h2>', page)
        rows = re.findall(r'<div align="center" style="margin:0 0 8px;text-align:center">(.*?)</div>', page)
        # The same room on both sides of every button, or the row would sit off centre.
        assert [row.count('margin:0 5px 8px"') for row in rows] == [2, 1] and "margin:0 10px 8px 0" not in page
        assert 'margin:0 auto 16px">' in page
        assert "-&gt;" not in page and "&lt;-" not in page and "<-" not in text and "->" not in text
        assert "Hello there\n\nFilms\n\nShows\n\nGo: https://example.com\nMore: https://example.com/more" in text

    @pytest.mark.parametrize(
        "typed",
        [
            "-> words",
            "words <-",
            "->words<-",
            "-> <-",
            "a -> b <- c",
            "<- words <-",
            "->",
            "-> -",
            "x -> words <-",
            "x <- words ->",
            "<-words->",
            "a -> b",
        ],
    )
    def test_arrows_that_do_not_go_round_a_whole_line_stay_as_typed(self, typed):
        page = page_of(sent(note=typed))

        assert "text-align:" not in page and f">{html.escape(typed)}</p>" in page

    def test_arrows_to_the_right_put_a_line_on_the_right_whatever_it_is(self):
        typed = (
            "-> Hello **there** ->\n-> ## Films ->\n## -> Shows ->\n"
            "-> [Go](https://example.com) [More](https://example.com/more) ->\n-> ![x](https://example.com/x.png) ->"
        )
        message = sent(note=typed)

        page, text = page_of(message), text_of(message)
        assert re.search(r'<p align="right" style="[^"]*;text-align:right">Hello <strong>there</strong></p>', page)
        for heading in ("Films", "Shows"):
            assert re.search(rf'<h2 align="right" style="[^"]*;text-align:right">{heading}</h2>', page)
        (row,) = re.findall(r'<div align="right" style="margin:0 0 8px;text-align:right">(.*?)</div>', page)
        # The room is between the two, so the last one reaches the edge.
        assert 'margin:0 0 8px 0px">Go</a>' in row and 'margin:0 0 8px 10px">More</a>' in row
        assert 'margin:0 0 16px auto">' in page
        assert "-&gt;" not in page and "->" not in text
        assert "Hello there\n\nFilms\n\nShows\n\nGo: https://example.com" in text

    def test_arrows_outwards_make_a_paragraph_reach_both_edges_and_leave_anything_else_on_the_left(self):
        typed = (
            "<- Words that go on ->\n<- ## Films ->\n## <- Shows ->\n"
            "<- [Go](https://example.com) ->\n<- ![x](https://example.com/x.png) ->"
        )
        message = sent(note=typed)

        page, text = page_of(message), text_of(message)
        assert re.search(r'<p align="justify" style="[^"]*;text-align:justify">Words that go on</p>', page)
        assert page.count("justify") == 2 and "text-align:" not in page.replace("text-align:justify", "", 1)
        assert ">Films</h2>" in page and ">Shows</h2>" in page and 'margin:0 0px 8px 0">Go</a>' in page
        assert "&lt;-" not in page and "<-" not in text and "->" not in text

    def test_each_kind_of_line_says_where_it_sits(self):
        typed = "-> a <-\n-> b ->\n<- c ->\nd\n<- ## e ->\n-> ## f ->"

        assert [(block.kind, block.place) for block in blocks(typed)] == [
            ("paragraph", "center"),
            ("paragraph", "right"),
            ("paragraph", "justify"),
            ("paragraph", "left"),
            ("heading", "left"),
            ("heading", "right"),
        ]

    def test_a_list_item_or_a_line_of_a_box_is_not_centred(self):
        kinds = [(block.kind, block.place) for block in blocks("- -> a <-\n> -> b <-\n-> - c <-\n---")]

        assert kinds == [("list", "left"), ("box", "left"), ("paragraph", "center"), ("divider", "left")]

    def test_a_table_takes_each_columns_place_from_the_colons_under_its_header(self):
        typed = "| L | C | R | D |\n| :--- | :---: | ---: | --- |\n| a | [Go](https://example.com) | c | d |"
        (table,) = blocks(typed)
        page = page_of(sent(closing=typed))

        assert table.align == ("left", "center", "right", "left")
        cells = re.findall(r'<(th|td) align="(\w+)" valign="top" style="([^"]*)">', page.split("</table>")[-2])
        assert [side for _, side, _ in cells] == ["left", "center", "right", "left"] * 2
        assert all((f"text-align:{side}" in look) is (side != "left") for _, side, look in cells)
        assert all(("padding:8px 12px 8px 0" in look) is (side == "left") for _, side, look in cells)
        assert blocks("| a | b |\n| --- | --- |")[0].align == ("left", "left")

    def test_a_line_of_a_tile_between_arrows_is_centred(self):
        typed = "| -> **Ask** <-<br>-> [Go](https://example.com) <-<br>left | plain |"
        message = sent(closing=typed)

        page = page_of(message)
        assert re.search(r'<p align="center" style="[^"]*;text-align:center"><strong>Ask</strong></p>', page)
        assert '<div align="center" style="margin:6px 0 2px;text-align:center"><a href="https://example.com"' in page
        assert re.search(r'<p style="[^"]*word-break:break-word">left</p>', page)
        assert "Ask Go (https://example.com) left | plain" in text_of(message)

    def test_a_line_of_a_tile_sits_on_the_right_or_reaches_both_edges_and_its_buttons_never_stretch(self):
        typed = "| -> Ask -><br><- Long words -><br><- [Go](https://example.com) -> | -> [On](https://example.com) -> |"
        message = sent(closing=typed)

        page = page_of(message)
        assert re.search(r'<p align="right" style="[^"]*;text-align:right">Ask</p>', page)
        assert re.search(r'<p align="justify" style="[^"]*;text-align:justify">Long words</p>', page)
        assert '<div style="margin:6px 0 2px"><a href="https://example.com"' in page
        assert '<div align="right" style="margin:6px 0 2px;text-align:right"><a href="https://example.com"' in page
        assert "Ask Long words Go (https://example.com) | On (https://example.com)" in text_of(message)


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
    def test_links_in_a_message_a_box_a_panel_and_a_tile_each_read_on_their_own_background(self, style):
        c = STYLES[style]
        link = "[link](https://example.com)"
        page = page_of(
            sent("both", Design(style, RED), note=f"A {link}\n> B {link}\n| C {link} |", intro=f"D {link}\n> E {link}")
        )

        found = dict(re.findall(r'([A-E]) <a href="https://example.com" style="color:(#\w+);font-weight:600;', page))
        surfaces = {"A": c.card, "B": c.panel, "C": c.panel, "D": c.panel, "E": c.card}
        assert found.keys() == surfaces.keys()
        for where, colour in found.items():
            assert contrast(colour, surfaces[where]) >= 4.5, where


#: Every tag the owner's words may be drawn with, and the attributes each may carry.
_ALLOWED = {
    "p": {"style", "align"},
    "h2": {"style", "align"},
    "ul": {"style"},
    "li": {"style"},
    "div": {"style", "class", "align"},
    "strong": set(),
    "em": set(),
    "a": {"href", "style"},
    "img": {"src", "alt", "width", "style"},
    "table": {"role", "width", "cellpadding", "cellspacing", "style"},
    "tr": set(),
    "th": {"align", "valign", "style"},
    "td": {"align", "valign", "style", "width"},
}
_COMMENTS = re.compile(
    r'\[if mso\]>(<table role="presentation" width="100%"><tr>|</td>)?(<td width="\d+%" valign="top">)?<!\[endif\]'
    r"|\[if mso\]></td></tr></table><!\[endif\]"
    # A picture alone on a line is written twice: once for Outlook, inside one comment, and once for the rest.
    r'|\[if mso\]>(<a href="[^"<>]*" style="text-decoration:none">)?<img src="https://[^"<>]*" alt="[^"<>]*" '
    r'width="504" style="[^"<>]*">(</a>)?<!\[endif\]'
    r"|\[if !mso\]><!|<!\[endif\]"
)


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
            elif name == "src":
                assert value.lower().startswith("https://"), value
            elif name == "style":
                assert not re.search(r"(?i)url\(|expression|javascript:|@import|position:", value), value
            elif name == "class":
                assert value == "tile"
            elif name == "align":
                assert value in ("left", "center", "right")
        if tag != "img":
            self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open and self.open.pop() == tag, f"</{tag}> closes nothing of its own"

    def handle_comment(self, data):
        assert _COMMENTS.fullmatch(data), data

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


@given(st.text(alphabet=st.characters(exclude_characters="*[h!"), max_size=80))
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
