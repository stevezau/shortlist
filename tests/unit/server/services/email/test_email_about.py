"""The line that says what a title is about, and the shorter reason that goes with it."""

from __future__ import annotations

from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shortlist.engine.models import MediaType, PoolTitle
from shortlist.engine.requests.offers import Offer, default_reason
from shortlist.server.services.email import sender
from shortlist.server.services.email.about import LONGEST, about, brief_reason, reason_parts
from shortlist.server.services.email.message import STYLES, Design, MailTitle, build_message, contrast, words_for
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, world

LONG = (
    "It goes on about the town, the weather and every one of the people in it for a good while longer than anybody "
    "could need, with a great many more words than that."
)
#: One sentence of more than 200 characters, with a comma late in it.
RUN_ON = (
    "A crew of thieves " + "who never stop talking " * 6 + "plan one last job in the city, " + "and then another " * 4
)


@pytest.mark.parametrize(
    ("text", "line"),
    [
        ("", ""),
        ("A short one.", "A short one."),
        ("  Two\nlines\x00 of it.  ", "Two lines of it."),
        # Whole sentences while they fit in 150.
        (
            f"One sentence that sets the scene well enough. Two! {LONG}",
            "One sentence that sets the scene well enough. Two!",
        ),
        (f'He said "no." Then he left the house for good. {LONG}', 'He said "no." Then he left the house for good.'),
        (
            f"She waved (twice.) Then the bus pulled away from her. {LONG}",
            "She waved (twice.) Then the bus pulled away from her.",
        ),
        # A stop after a title, an initial or a letter of "U.S." ends no sentence.
        (
            f"Mr. J. R. Smith of the U.S. Army meets Dr. No in St. Louis. {LONG}",
            "Mr. J. R. Smith of the U.S. Army meets Dr. No in St. Louis.",
        ),
        (f"It cost 1.5 million and nobody ever knew why. {LONG}", "It cost 1.5 million and nobody ever knew why."),
        # A first sentence of 150 to 200 is kept whole.
        (f"{LONG} And more.", LONG),
        # A line that says too little takes the next sentence with it.
        (f"ALOHAAAAA! The family moves to the islands. {LONG}", "ALOHAAAAA! The family moves to the islands."),
        (f"New York, 1896. {LONG}", f"New York, 1896. {LONG}"),
    ],
)
def test_it_is_the_whole_sentences_that_fit(text, line):
    assert len(LONG) in range(151, 181)
    assert about(text) == line


def test_a_sentence_over_two_hundred_is_cut_at_a_late_comma_or_else_at_a_word():
    assert about(RUN_ON) == "A crew of thieves " + "who never stop talking " * 6 + "plan one last job in the city\u2026"
    words = about("word " * 80)
    assert words.endswith("word\u2026") and 190 < len(words) <= LONGEST
    assert about("x" * 400) == "x" * (LONGEST - 1) + "\u2026"
    short_then_long = about(f"Paris. {RUN_ON}")
    assert (
        short_then_long.startswith("Paris. A crew")
        and short_then_long.endswith("\u2026")
        and len(short_then_long) <= LONGEST
    )


@given(st.text(max_size=600))
def test_it_is_never_longer_than_the_limit_and_never_adds_a_word(text):
    line = about(text)

    assert len(line) <= LONGEST and "\n" not in line
    assert " ".join(text.split()).startswith(line.removesuffix("…")) or not text.isprintable()


@pytest.mark.parametrize(
    ("reason", "brief"),
    [
        ("Because you watched Dune: more science fiction and adventure", "Because you watched Dune"),
        ("Because you watched Dune \u2014 more science fiction", "Because you watched Dune"),
        ("Because you watched Dune - more drama", "Because you watched Dune"),
        ("Because you watched Dune", "Because you watched Dune"),
        (
            "Because you watched Dune: a desert epic you may like",
            "Because you watched Dune: a desert epic you may like",
        ),
        ("A quiet story: more tender than sad.", "A quiet story: more tender than sad."),
    ],
)
def test_only_a_rows_own_reason_loses_its_genres(reason, brief):
    assert brief_reason(reason) == brief


FILM = MailTitle(
    "Heat",
    1995,
    "movie",
    "Because you watched Ronin: more crime and thriller",
    "/heat.jpg",
    "https://example.com/1",
    ("Crime",),
    summary=f"A crew of thieves plans one last job in the city. {LONG}",
)
BARE = MailTitle("Dark", 2017, "show", "An AI wrote this: more of a puzzle.", url="https://example.com/2")


def message(titles, ready=(), design=None, **own):
    words = words_for("Alex", "Den", "wait", titles, ready=ready, **own)
    return build_message(
        words, titles, ready=ready, to="a@example.com", from_name="Den", from_address="f@example.org", design=design
    )


@pytest.mark.parametrize("style", STYLES)
@pytest.mark.parametrize("split", [2, 1, 0])
def test_each_title_says_what_it_is_about_between_its_genres_and_a_shorter_reason(style, split):
    """``split`` is how many of the two titles are to request."""
    c = STYLES[style]
    both = [FILM, BARE]
    sent = message(both[:split], both[split:], Design(style), descriptions=True)

    page, text = sent.get_body(("html",)).get_content(), sent.get_body(("plain",)).get_content()
    wraps = "overflow-wrap:anywhere;word-break:break-word"
    look = f"font-size:14px;line-height:1.45;color:{c.about};{wraps}"
    about_line = (
        f'<div class="computer" style="margin:8px 0 0;{look}">A crew of thieves plans one last job in the city.'
    )
    reason = f'<div style="font-size:13px;line-height:1.4;color:{c.muted};margin:6px 0 0;'
    # In a row's own sentence the title they watched stands out after words in italics.
    watched = (
        '<span style="font-style:italic">Because you watched</span> '
        f'<span style="font-weight:600;color:{c.heading}">Ronin</span></div>'
    )
    assert page.index(">Crime</div>") < page.index(about_line) < page.index(watched)
    assert page.count(about_line) == 1 and page.count(reason) == 2 and page.count("font-style:italic") == 1
    # A title nothing is known about goes without the line, and an AI's reason is whole.
    assert ">An AI wrote this: more of a puzzle.</div>" in page and "more crime" not in page
    assert "Heat (1995)\nCrime\nA crew of thieves plans one last job in the city.\nBecause you watched Ronin\n" in text
    assert "Dark (2017)\nAn AI wrote this: more of a puzzle.\n" in text
    assert contrast(c.about, c.card) >= 4.5 and contrast(c.about, c.panel) >= 4.5
    assert contrast(c.about, c.card) > contrast(c.muted, c.card)


def test_the_poster_is_bigger_beside_the_line_and_smaller_on_a_phone():
    page = message([FILM, BARE], descriptions=True).get_body(("html",)).get_content()

    assert '<img class="poster" src="https://image.tmdb.org/t/p/w342/heat.jpg" alt="" width="106" height="159" ' in page
    assert '<div class="poster" style="width:106px;height:159px;' in page
    assert page.count('<td class="poster" width="120" valign="top"') == 2
    head = page.split("</head>")[0]
    assert "@media (max-width:480px){td.poster{width:94px!important;" in head
    assert "img.poster,div.poster{width:80px!important;height:120px!important}" in head


def test_a_phone_has_the_line_and_the_button_under_the_poster_and_no_other_mail_app_sees_them_twice():
    ready = FILM.__class__(**{**vars(FILM), "phone_url": "https://example.com/phone", "title": "A <b> & c"})
    page = message([BARE], [ready], descriptions=True).get_body(("html",)).get_content()

    # Hidden unless a phone's own style shows it, from Outlook too: the row and its one cell.
    below = '<tr class="below" style="display:none;mso-hide:all"><td colspan="2" style="mso-hide:all;'
    assert page.count(below) == 2 and page.count("A crew of thieves plans one last job in the city.</div>") == 2
    first, second = page.split(below)[1:]
    assert first.startswith('padding:10px 0 16px"><div style="margin:0 0 12px;')
    # A title nothing is known about has only its button there.
    assert second.startswith('padding:10px 0 16px"><a href="https://example.com/2"')
    # What a phone hides is the first of each pair, and nothing else is in the email twice.
    assert (
        page.count('<div class="computer" style="margin:10px 0 0"><a ') == 2
        and page.count("A &lt;b&gt; &amp; c (1995)") == 1
    )
    assert page.count('<a class="phone" href="https://example.com/phone"') == 2
    head = page.split("</head>")[0]
    assert ".computer{display:none!important}" in head and "tr.below{display:table-row!important}" in head
    assert "<b>" not in page


def test_a_title_they_watched_is_escaped_and_marked_only_in_a_rows_own_sentence():
    own = MailTitle("One", 2001, "movie", "Because you watched Tom & <Jerry>: more comedy", url="https://example.com/1")
    other = MailTitle(
        "Two", 2002, "movie", "Because you watched Dune and wanted more sand", url="https://example.com/2"
    )
    page = message([own, other], descriptions=True).get_body(("html",)).get_content()

    assert ">Tom &amp; &lt;Jerry&gt;</span></div>" in page and page.count("font-style:italic") == 1
    assert ">Because you watched Dune and wanted more sand</div>" in page


def test_a_title_they_watched_is_marked_without_genres_only_when_it_is_the_one_on_record():
    known = MailTitle(
        "One", 2001, "movie", "Because you watched Up & <Away>", url="https://example.com/1", watched="Up & <Away>"
    )
    retold = replace(known, title="Two", reason="Because you watched Up & <Away> twice")
    page = message([known, retold], descriptions=True).get_body(("html",)).get_content()

    assert page.count(">Up &amp; &lt;Away&gt;</span></div>") == 1 and page.count("font-style:italic") == 1
    assert ">Because you watched Up &amp; &lt;Away&gt; twice</div>" in page


def test_a_title_to_request_keeps_the_watched_title_behind_it():
    title = PoolTitle(5, MediaType.MOVIE, "Five", 2005, seed_title="Harbour")
    mail = sender._mail_title(Offer(title, default_reason(title)), "https://example.com/5")

    assert mail.watched == "Harbour" and reason_parts(mail.reason, mail.watched) == ("Because you watched", "Harbour")


def test_without_it_a_phone_has_less_room_around_the_text_of_every_email():
    page = message([BARE], [FILM]).get_body(("html",)).get_content()

    head = page.split("</head>")[0]
    assert "@media (max-width:480px){.card{padding:20px!important}.panel{padding:16px 16px 2px!important}}" in head
    assert page.count('<div class="card" style="') == 1 and page.count('<div class="panel" style="') == 1
    assert "padding:28px" in page and "padding:20px 20px 4px" in page


@pytest.mark.parametrize("style", STYLES)
def test_with_it_the_email_is_set_closer_and_both_parts_are_in_a_panel(style):
    c = STYLES[style]
    typed = "[One](https://example.com/a) [Two](https://example.com/b)"
    sent = message([BARE], [FILM, BARE], Design(style), descriptions=True, closing=typed, ready_text="Any time.")
    page = sent.get_body(("html",)).get_content()

    head = page.split("</head>")[0]
    assert "@media (max-width:480px){.card{padding:16px!important}.panel{padding:14px 14px 2px!important}" in head
    assert f';padding:24px"><h1 style="font-size:21px;line-height:1.2;margin:0 0 10px;color:{c.heading};' in page
    panel = f'<div style="background:{c.panel};border-radius:12px;overflow:hidden;margin:0 0 '
    assert page.count(panel) == 2 and page.index(f"{panel}16px") < page.index(f"{panel}20px")
    ready, ask = page.split(panel)[1:]
    # Each heading is on a strip across the top of its panel, and the owner's words stay under it.
    strip = 'px"><h2 class="head" style="font-size:18px;line-height:1.3;margin:0;padding:11px 20px;'
    strip += f"background:{c.panel_head};"
    under = f'color:{c.heading}">{{}}</h2><div class="panel" style="padding:18px 20px 4px"><p '
    assert ready.startswith(f"16{strip}") and under.format("Ready to watch") in ready
    assert ask.startswith(f"20{strip}") and under.format("Request this one") in ask
    # No rule over the first title of a panel, and one over each of the others.
    first = '<td class="poster" width="120" valign="top" style="padding:0 0 16px">'
    other = f'<td class="poster" width="120" valign="top" style="padding:16px 0;border-top:1px solid {c.panel_rule}">'
    assert ready.count(first) == 1 and ready.count(other) == 1 and ask.count(first) == 1 and ask.count(other) == 0
    # A title's button and a typed one are both 32 high: 16 of line, and 8 of padding or 7 and a border.
    assert page.count("font-size:14px;line-height:16px;text-decoration:none;padding:8px 14px;") == 6
    assert page.count("font-size:14px;line-height:16px;text-decoration:none;padding:7px 13px;") == 2
    assert f"border:1px solid {c.muted};font-weight:600;font-size:14px;line-height:16px;" in page


def test_with_it_an_email_of_one_part_has_no_panel_and_a_banner_sits_right_over_the_words():
    from shortlist.server.services.email.message import MailImage

    banner = Design(image=MailImage(b"png", "png", 1120, 300), image_position="full")
    sent = message([FILM, BARE], design=banner, descriptions=True)
    page = sent.get_body(("html",)).get_content()

    assert 'class="panel"' not in page and 'style="padding:0 0 16px"' not in page
    assert page.count('<td class="poster" width="120" valign="top" style="padding:16px 0;border-top:1px solid') == 2
    assert '<div class="card" style="padding:12px 24px 24px"><h1 ' in page
    assert ".card{padding:8px 16px 16px!important}" in page.split("</head>")[0]


@pytest.mark.parametrize("descriptions", [False, True])
@pytest.mark.parametrize(("reasons", "genres"), [(False, True), (True, False), (False, False)])
def test_why_it_was_picked_and_its_genres_can_each_be_left_out_of_both_parts(descriptions, reasons, genres):
    title = replace(FILM, reason="The reason it is here.", genres=("Heist", "Noir"))

    sent = message([title], descriptions=descriptions, reasons=reasons, genres=genres)

    for kind in ("html", "plain"):
        content = sent.get_body((kind,)).get_content()
        assert ("The reason it is here." in content) is reasons
        assert ("Heist, Noir" in content) is genres


def test_the_last_typed_button_has_no_room_beside_it_so_two_fit_a_phone():
    typed = "[One](https://example.com/a) [Two](https://example.com/b)"
    page = message([BARE], closing=typed).get_body(("html",)).get_content()

    assert 'margin:0 10px 8px 0">One</a>' in page and 'margin:0 0px 8px 0">Two</a>' in page


def test_without_the_switch_the_email_is_as_it_was():
    with_summary, without = message([FILM, BARE]), message([FILM.__class__(**{**vars(FILM), "summary": ""}), BARE])

    for kind in ("html", "plain"):
        assert with_summary.get_body((kind,)).get_content() == without.get_body((kind,)).get_content()
    assert "A crew of thieves" not in with_summary.get_body(("html",)).get_content()
    assert "more crime and thriller" in with_summary.get_body(("plain",)).get_content()


def test_the_saved_switch_is_sent_with_what_tmdb_said_and_the_preview_takes_it_unsaved(sessions, secrets, monkeypatch):
    from shortlist.server.db.models import MissingPick

    box = world(sessions, secrets, monkeypatch, pool=1)
    with box.sessions() as session:
        session.query(MissingPick).update({"overview": "A lighthouse keeper finds a letter."})
        session.commit()

    assert "lighthouse keeper" not in sender.preview(box.state, 2, {}).html
    assert "A lighthouse keeper finds a letter.</div>" in sender.preview(box.state, 2, {"descriptions": True}).html
    box.set("email.descriptions", True)
    sender.run_email(box.state)

    alex = next(m for m in box.mail.sent if m["To"] == ADDRESSES[ALEX])
    assert "A lighthouse keeper finds a letter.</div>" in alex.get_body(("html",)).get_content()
    assert (
        "\nA lighthouse keeper finds a letter.\nBecause you watched Heat\n" in alex.get_body(("plain",)).get_content()
    )


def test_a_sample_title_has_a_line_about_it(sessions, secrets, monkeypatch):
    box = world(sessions, secrets, monkeypatch, pool=0)

    html = sender.preview(box.state, 2, {"descriptions": True}).html

    assert "this says what the film is about, in a sentence or two.</div>" in html
