"""The owner's own email template: what it may say, what it is filled with, and what is added to it."""

from __future__ import annotations

import re
import time
from dataclasses import replace
from datetime import date
from html.parser import HTMLParser

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from shortlist.server.services.email.message import (
    DARK,
    IMAGE_POSITIONS,
    LIGHT,
    Design,
    MailImage,
    MailTitle,
    Scores,
    box_for_template,
    html_for,
    words_for,
)
from shortlist.server.services.email.template import (
    MAX_FILLED_CHARS,
    MAX_TEMPLATE_CHARS,
    TITLE_VALUES,
    VALUES,
    TemplateProblem,
    check,
    render,
    values_for,
)
from shortlist.server.services.email.template_starter import starter

STOP = "https://shortlist.example.com/api/email/stop?t=abc&u=1"
STOP_HTML = 'href="https://shortlist.example.com/api/email/stop?t=abc&amp;u=1"'
IMAGE = MailImage(b"", "png", 560, 130)
READY = MailTitle(
    "Low Tide",
    2022,
    "movie",
    "Because you watched Salt Road",
    "/low.jpg",
    "https://app.plex.tv/low",
    ("Drama", "Mystery", "Romance"),
    "tt1234567",
    phone_url="https://watch.plex.tv/movie/low-tide",
    rating_key=7,
    summary="A harbour pilot finds an empty boat.",
    scores=Scores(7.4, 8.4),
)
ASK = MailTitle("Red Kiln Road", None, "show", "A potter and a critic.", url="https://watch.plex.tv/show/kiln")


def values(*, titles=(ASK,), ready=(READY,), name="Sam", stop=STOP, design=None, **options) -> dict[str, object]:
    design = design or Design()
    words = words_for(name, "Den", "wait", titles, ready=ready, stop_link=bool(stop), **options)
    return values_for(
        words,
        titles,
        ready,
        stop_url=stop,
        design=design,
        image_src="cid:banner" if design.image else "",
        server="Den",
        user=name,
        today=date(2026, 12, 31),
        poster_src=lambda title: title.poster_url,
        imdb_href=lambda title: title.imdb_url,
    )


def refusal(source: str) -> str:
    with pytest.raises(TemplateProblem) as caught:
        check(source)
    return str(caught.value)


def allowed(source: str) -> bool:
    try:
        check(source)
    except TemplateProblem:
        return False
    return True


@pytest.mark.parametrize(
    ("source", "said"),
    [
        ("{% set a = 1 %}", "cannot set a value"),
        ("{% set a %}x{% endset %}", "cannot set a value"),
        ("{% with a = 1 %}{% endwith %}", "cannot set a value"),
        ("{% macro m() %}{% endmacro %}", "{% macro %}"),
        ("{% call m() %}{% endcall %}", "{% call %}"),
        ('{% include "x" %}', "another file"),
        ('{% import "x" as y %}', "another file"),
        ('{% from "x" import y %}', "another file"),
        ('{% extends "x" %}', "another file"),
        ("{% block b %}{% endblock %}", "{% block %}"),
        ("{% filter upper %}x{% endfilter %}", "{% filter %}"),
        ("{% autoescape false %}{{ server }}{% endautoescape %}", "cannot do this"),
        ("{% do 1 %}", "{% do %} is not something"),
        ("{{ range(9) }}", "cannot call"),
        ("{{ server.upper() }}", "cannot call"),
        ("{% for t in ready %}{{ loop.cycle(1, 2) }}{% endfor %}", "cannot call"),
        ("{{ message|safe }}", "“safe” is not allowed"),
        ("{{ server|replace('a', 'b') }}", "There is no “|replace”"),
        ("{{ server|attr('upper') }}", "There is no “|attr”"),
        ("{% if server is string %}{% endif %}", "There is no “is string”"),
        ("{{ [1] }}", "list of its own"),
        ("{{ (1, 2) }}", "list of its own"),
        ("{{ {'a': 1} }}", "list of its own"),
        ("{{ 2 * 3 }}", "cannot multiply"),
        ("{{ 2 / 3 }}", "cannot divide"),
        ("{{ 2 // 3 }}", "cannot divide"),
        ("{{ 9 ** 9 ** 9 }}", "to a power"),
        ("{{ none }}", "“none”"),
        ("{{ '%999999999s' % server }}", "% only works as loop.index"),
        ("{% if '%999999999s' is odd %}{% endif %}", "only works on a number"),
        ("{% for t in ready %}{{ loop.index % 0 }}{% endfor %}", "% only works"),
        ("{% for t in ready %}{% if loop.index is divisibleby(0) %}{% endif %}{% endfor %}", "above 0"),
        ("{% for c in server %}{% endfor %}", "can only go through ready, ask"),
        ("{% for c in message %}{% endfor %}", "can only go through ready, ask"),
        ("{% for t in ready if t.year %}{% endfor %}", "name in list"),
        ("{% for t in ready %}{% else %}x{% endfor %}", "name in list"),
        ("{% for t in ready recursive %}{% endfor %}", "name in list"),
        ("{% for a, b in ready %}{% endfor %}", "one name of your own"),
        ("{% for t in ready + ready %}{% endfor %}", "cannot be joined"),
        ("{{ message ~ closing }}", "cannot be joined"),
        ("{{ message|upper }}", "cannot change “message”"),
        ("{{ message|truncate(5) }}", "cannot change “message”"),
        ("{{ ready }}", "“ready” is a list"),
        ("{{ ready[0:2] }}", "is a list"),
        ("{% for t in ready %}{{ t }}{% endfor %}", "whole title"),
        ("{{ ready|first }}", "whole title"),
        ("{{ server == user }}", "True or False"),
        ("{% for t in ready %}{{ loop }}{% endfor %}", "cannot be printed"),
        ("{{ server[0] }}", "take [ ]"),
        ("{{ ready[server].title }}", "whole number"),
        ("{% for t in ready[::0] %}{% endfor %}", "whole numbers"),
        ("{% for t in ready|batch(2, 'x') %}{% endfor %}", "“|batch”"),
        ("{{ server|truncate(length=3) }}", "without names"),
        ("{{ server|trim(user) }}", "you type"),
    ],
)
def test_syntax_outside_the_list_is_refused_in_a_sentence(source, said):
    assert said in refusal(source)


@pytest.mark.parametrize(
    "source",
    [
        "{% if ready and not ask %}a{% elif ask or message %}b{% else %}c{% endif %}",
        "{% for row in ready|batch(2) %}{% for t in row %}{{ t.title ~ ' ' ~ t.year }}{% endfor %}{% endfor %}",
        "{% for t in ready[1:3] %}{{ loop.index % 2 }}{% if loop.index is odd %}{% endif %}{% endfor %}",
        "{% for t in ask %}{% if loop.index is divisibleby(2) and loop.first %}{% endif %}{% endfor %}",
        "{{ ready[0].title|upper }}{{ ready|length + 1 }}{{ (ready|last).title|lower|capitalize }}",
        "{{ server|title|trim|truncate(8, true, '...') }}{{ user|default('you')|first|last }}",
        "{{ 'a' if ready|length > 1 else 'b' }}{{ message or closing }}{% if server is defined %}{% endif %}",
        "{% for t in ready %}{% if t.title in server and t.year != 2000 %}{% endif %}{% endfor %}",
        "{% for row in ready|batch(99) %}{{ row|length - 1 }}{% endfor %}",
        "<style>a { color: red }</style>{% raw %}{{ kept }}{% endraw %}",
        "",
    ],
)
def test_allowed_syntax_passes(source):
    check(source)


@pytest.mark.parametrize(
    ("source", "said"),
    [
        ("{{ nope }}", "There is no “nope”."),
        ("{{ headlin }}", "Did you mean “headline”?"),
        ("{% for t in ready %}{{ t.titel }}{% endfor %}", "There is no “t.titel”. Did you mean “t.title”?"),
        ("{% if false %}{% for t in ready %}{{ t.titel }}{% endfor %}{% endif %}", "“t.titel”"),
        ("{% for row in ready|batch(2) %}{% for t in row %}{{ t.titel }}{% endfor %}{% endfor %}", "“t.titel”"),
        ("{% for row in ready|batch(2) %}{{ row.title }}{% endfor %}", "There is no “row.title”"),
        ("{{ ready[0].titel }}", "Did you mean “ready[0].title”?"),
        ("{% for t in ready %}{% endfor %}{{ t.title }}", "There is no “t”"),
        ("{{ loop.index }}", "There is no “loop”"),
        ("{{ server.__class__ }}", "There is no “server.__class__”"),
        ("{% for t in ready %}{{ t.items }}{% endfor %}", "There is no “t.items”"),
        ("{{ _inbox_line }}", "There is no “_inbox_line”"),
    ],
)
def test_an_unknown_name_is_refused_even_where_no_email_goes(source, said):
    assert said in refusal(source)


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_a_problem_says_the_owners_line(newline):
    source = newline.join(["<p>", "{{ server }}", "{{ nope }}"])

    assert refusal(source).startswith("Line 3: ")


@pytest.mark.parametrize(
    ("source", "line", "said"),
    [
        ("a\n{% for t in ready %}\n{% if t.title %}\n{% endif %}\nb", 2, "This {% for %} is never closed."),
        ("a\n{% endfor %}", 2, "has nothing to close"),
        ("a\n{{ server", 2, "cannot be read"),
        ("<style>\n@media(x){#a{}}\n</style>", 2, "Put a space between { and #."),
        ("a\n{# never closed", 2, "Put a space between { and #."),
    ],
)
def test_broken_writing_is_said_plainly(source, line, said):
    with pytest.raises(TemplateProblem) as caught:
        check(source)

    assert (caught.value.line, said in caught.value.message) == (line, True)
    assert not any(word in str(caught.value).lower() for word in ("jinja", "undefined", "nonetype"))


def test_a_line_that_cannot_be_filled_in_says_which():
    source = "a\n{% for t in ask %}\n{{ t.year - 1 }}\n{% endfor %}"

    assert refusal(source).startswith("Line 3: This line cannot be filled in.")


def test_four_loops_deep_is_refused():
    loops = "".join(f"{{% for t{at} in ready %}}" for at in range(4)) + "{% endfor %}" * 4

    assert "3 deep" in refusal(loops)
    check("".join(f"{{% for t{at} in ready %}}" for at in range(3)) + "{% endfor %}" * 3)


_LOOPS = "{% for a in ready %}{% for b in ready %}{% for c in ready %}"
_ENDS = "{% endfor %}{% endfor %}{% endfor %}"


@pytest.mark.parametrize(
    "source",
    [
        _LOOPS + "{% if a.title %}{% endif %}" * 190 + _ENDS,
        _LOOPS + "{% if (server" + "~server" * 180 + ")|title %}{% endif %}" + _ENDS,
        _LOOPS + "{% if '" + "a b " * 20000 + "'|title %}{% endif %}" + _ENDS,
        _LOOPS + "x" * 2000 + _ENDS,
        "{{ server" + " ~ server" * 10000 + " }}",
        "{{ " + "(" * 5000 + "1" + ")" * 5000 + " }}",
        "{{ 1" + " + 1" * 5000 + " }}",
        "{% if 1 %}" * 500 + "{% endif %}" * 500,
        "{{ " + "9" * 90_000 + " }}",
        "<body " * 15_000,
        "<!--" * 20_000,
        "<a " * 30_000,
        "{" * 90_000,
        " " * 90_000 + "{",
        "<style" * 15_000,
        "{% if x" * 10_000,
    ],
    ids=range(16),
)
def test_a_hostile_template_ends_quickly_and_small(source):
    filled = values(ready=[READY] * 8)
    started = time.monotonic()
    try:
        page = render(source, filled)
    except TemplateProblem:
        page = ""

    assert time.monotonic() - started < 20
    assert len(page) <= MAX_FILLED_CHARS


def test_too_long_a_template_too_much_work_and_too_big_an_email_are_refused():
    assert "too long" in refusal("x" * (MAX_TEMPLATE_CHARS + 1))
    assert "too much inside its loops" in refusal(_LOOPS + "{% if a.title %}{% endif %}" * 500 + _ENDS)
    assert "too big" in refusal(_LOOPS + "x" * 2000 + _ENDS)


@pytest.mark.parametrize("descriptions", [False, True])
@pytest.mark.parametrize("style", [LIGHT, DARK])
@pytest.mark.parametrize("position", IMAGE_POSITIONS)
def test_the_starter_passes_in_every_look(style, position, descriptions):
    design = Design(style, "#112233", image=IMAGE, image_position=position, request_button_color="#445566")
    source = starter(design, descriptions=descriptions)

    check(source)
    page = render(source, values(design=design, descriptions=descriptions))

    assert "#112233" in page and "#445566" in page
    assert page.count("cid:banner") == 1
    assert page.count(STOP_HTML) == 1


def test_the_starter_opens_a_title_to_watch_on_the_server_from_a_computer_and_in_the_app_from_a_phone():
    design = Design()
    words = words_for("Sam", "Den", "wait", (ASK,), ready=(READY,), stop_link=True)

    def buttons(page: str) -> list[tuple[str, str, bool]]:
        """Each button's class, where it goes, and whether it shows without the page's <style>."""
        found = re.findall(
            r'<a (?:class="(\w+)" )?href="([^"]*)" style="display:(inline-block|none;mso-hide:all);', page
        )
        return [(name, url, shown == "inline-block") for name, url, shown in found]

    own = render(starter(design), values(design=design))

    assert buttons(own) == [
        ("computer", READY.url, True),
        ("phone", READY.phone_url, False),
        ("", ASK.url, True),
    ]
    assert buttons(own) == buttons(html_for(words, (ASK,), (READY,), stop_url=STOP, design=design))
    on_a_phone = re.search(r"@media \(max-width: 480px\) {(.*?)\n  }", own, re.DOTALL)[1]
    assert [rule.strip() for rule in on_a_phone.splitlines() if rule] == [
        ".computer { display: none !important; }",
        ".phone { display: inline-block !important; }",
    ]


def test_a_title_plex_has_no_page_for_opens_on_the_server_from_a_phone_too():
    title = values(ready=(replace(READY, phone_url=""),))["ready"][0]

    assert title["phone_link"] == title["link"] == READY.url


def test_the_starter_shows_the_scores_there_are():
    title = MailTitle("Low Tide", 2020, "movie", "Why.", url="https://x/low", imdb_id="tt1", scores=Scores(7.4, 8.4))
    source = starter(Design())

    both = render(source, values(ready=(title,)))
    bare = render(source, values(ready=(replace(title, scores=Scores()),)))
    off = render(source, values(ready=(title,), imdb_links=False))

    assert ">IMDb</span> 7.4</a>" in both and "84%</a>" in both
    assert ">IMDb</span> </a>" in bare and "rottentomatoes" not in bare
    assert "imdb.com" not in off and "rottentomatoes" not in off


@pytest.mark.parametrize("descriptions", [False, True])
@pytest.mark.parametrize("style", [LIGHT, DARK])
def test_the_starter_uses_the_colours_and_poster_size_of_the_standard_email(style, descriptions):
    design = Design(style)
    words = words_for("Sam", "Den", "wait", (ASK,), ready=(READY,), stop_link=True, descriptions=descriptions)
    standard = html_for(words, (ASK,), (READY,), stop_url=STOP, design=design)
    own = render(starter(design, descriptions=descriptions), values(design=design, descriptions=descriptions))

    def look(page: str) -> tuple[set[str], set[str]]:
        return set(re.findall(r"background:(#\w{6})", page)), set(re.findall(r'<img[^>]* width="(\d+)"', page))

    # Where a title has no poster the standard email draws a blank, and the template nothing.
    assert look(own)[0] == look(standard)[0] - {design.palette.blank}
    assert look(own)[1] == look(standard)[1]


@pytest.mark.parametrize("style", [LIGHT, DARK])
def test_the_starter_sets_its_text_colour_and_font_on_the_card_too(style):
    """Proton Mail, Yahoo's phone apps and Outlook for Mac drop the styles of <body>."""
    design = Design(style)
    page = render(starter(design), values(design=design))

    card = re.search(r"<body[^>]*>\s*(<div[^>]*>)", page)[1]
    assert f"background:{design.palette.card};color:{design.palette.text};" in card
    assert "Arial,Helvetica,sans-serif" in card


@pytest.mark.parametrize(
    ("name", "year", "shown"),
    [
        ("Bluey (2018)", 2018, "Bluey (2018)"),
        ("Bluey (2018)", 2019, "Bluey (2018)"),
        ("Bluey (2018)", None, "Bluey (2018)"),
        ("Low Tide", 2022, "Low Tide (2022)"),
        ("Low Tide", None, "Low Tide"),
    ],
)
def test_the_starter_says_the_year_once_as_the_standard_email_does(name, year, shown):
    title = MailTitle(name, year, "show", "r")

    assert title.heading == shown
    assert f">{shown}</b>" in render(starter(Design()), values(ready=(title,)))


def test_a_show_named_with_its_year_can_still_have_its_year_compared():
    source = "{% for t in ready %}{{ t.title }}{% if t.year > 2000 %} from {{ t.year }}{% endif %}{% endfor %}"

    assert "Bluey from 2018" in render(source, values(ready=(MailTitle("Bluey (2018)", 2018, "show", "r"),)))


def test_a_show_named_only_with_its_year_keeps_its_name():
    assert "(2018)" in render(
        "{% for t in ready %}{{ t.title }}{% endfor %}", values(ready=(MailTitle("(2018)", 2018, "show", "r"),))
    )


@pytest.mark.parametrize("descriptions", [False, True])
def test_the_starter_shows_no_broken_picture_year_or_heading_without_them(descriptions):
    page = render(
        starter(Design(), descriptions=descriptions),
        values(ready=(), titles=(ASK,), stop="", descriptions=descriptions),
    )

    assert "<img" not in page
    assert "None" not in page and "()" not in page and "<h2" not in page
    assert page.count("To stop these emails, reply and ask.") == 1


def test_a_title_and_a_person_come_out_escaped_and_unfilled():
    title = MailTitle('<b>x</b> & "y"', 2020, "movie", "r")
    filled = values(ready=(title,), name="{{ server }}", note="Hi {user}, try {title}.")
    source = "{{ headline }}{{ message }}{{ user }}{% for t in ready %}<i title='{{ t.title }}'>{% endfor %}"

    page = render(source, filled)

    assert "<b>" not in page
    assert "&lt;b&gt;x&lt;/b&gt; &amp; &#34;y&#34;" in page
    assert "{{ server }}, want" in page and "Hi {{ server }}, try &lt;b&gt;" in page


@pytest.mark.parametrize(
    "source",
    [
        "<body></body>",
        "<body>{% if false %}<a href='{{ stop_link }}'>x</a>{% endif %}</body>",
        "<body><!-- <a href='{{ stop_link }}'>x</a> --></body>",
        "<body><p>{{ stop_link }}</p></body>",
    ],
)
def test_a_missing_stop_link_is_added_before_the_end_of_the_body(source):
    page = render(source, values())

    assert f'<a {STOP_HTML} style="color:inherit">Stop these emails</a></p></body>' in page


def test_a_stop_link_that_is_there_is_not_added_again():
    page = render('<body><a href="{{ stop_link }}">go</a></body>', values())

    assert page.count(STOP_HTML) == 1
    assert "Stop these emails" not in page


@pytest.mark.parametrize("opening", ["<!--", "<style>"])
def test_a_template_that_would_swallow_the_stop_line_is_a_problem(opening):
    assert "stop link cannot be added" in refusal(opening)


def test_without_a_public_address_the_words_that_say_how_are_there_once():
    missing = render("<body></body>", values(stop=""))
    present = render("<body>{{ stop_text }}</body>", values(stop=""))

    assert missing.count("To stop these emails, reply and ask.") == 1
    assert present.count("To stop these emails, reply and ask.") == 1
    assert "<a" not in missing


def test_the_inbox_line_goes_first_in_the_body_or_the_page():
    filled = values(inbox_line="Peek <here>")

    with_body = render('<html><body class="a>b">{{ server }}</body></html>', filled)
    without = render("{{ server }}", filled)

    assert with_body.startswith('<html><body class="a>b"><div style="display:none')
    assert without.startswith('<div style="display:none')
    assert "Peek &lt;here&gt;" in without


def test_the_titles_of_one_part_stay_in_it():
    page = render("{% for t in ask %}[{{ t.title }}]{% endfor %}", values())

    assert "[Red Kiln Road]" in page and "Low Tide" not in page


def test_the_values_are_the_listed_ones_and_an_option_that_is_off_is_empty():
    on = values(kind_labels=True, descriptions=True)
    off = values(reasons=False, genres=False, imdb_links=False)

    assert set(on) - {"_inbox_line"} == {value.name for value in VALUES}
    assert set(on["ready"][0]) == {value.name for value in TITLE_VALUES}
    assert on["ready"][0] == {
        "title": "Low Tide",
        "year": 2022,
        "poster": READY.poster_url,
        "genres": "Drama, Mystery",
        "about": "A harbour pilot finds an empty boat.",
        "why": "Because you watched Salt Road",
        "kind": "Movie",
        "imdb": "https://www.imdb.com/title/tt1234567/",
        "imdb_score": "7.4",
        "tomatoes": "https://www.rottentomatoes.com/search?search=Low%20Tide",
        "tomatoes_score": "84%",
        "link": "https://app.plex.tv/low",
        "phone_link": "https://watch.plex.tv/movie/low-tide",
        "button": "Watch on Plex",
    }
    empty = ("why", "genres", "imdb", "imdb_score", "tomatoes", "tomatoes_score", "about", "kind")
    assert [off["ready"][0][name] for name in empty] == [""] * 8
    assert (on["ask"][0]["year"], on["ask"][0]["button"], on["ask"][0]["link"]) == ("", "Open in Plex", ASK.url)
    assert on["ask"][0]["phone_link"] == ASK.url
    assert (on["date"], on["month"], on["banner"]) == ("31 December 2026", "December", "")


def test_a_box_takes_the_templates_colours_and_the_designs_button():
    words = words_for(
        "Sam",
        "Den",
        "wait",
        [ASK],
        note="# Hi\n[a](https://a.example) b\n[Go](https://a.example) [No](https://b.example)",
        closing="[End](https://c.example)",
    )
    design = Design(button_color="#112233")

    note = box_for_template(words, "note", design)
    closing = box_for_template(words, "closing", design)

    assert "color:inherit;text-decoration:underline" in note
    assert "background:#112233" in note and "color:inherit" in note
    assert "#55555c" not in note and "#1a1a1e" not in note
    assert "background:transparent" in closing and "#112233" not in closing


class _Shape(HTMLParser):
    def __init__(self, page: str) -> None:
        super().__init__()
        self.shape: list[tuple[str, tuple[str, ...]]] = []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        self.shape.append((tag, tuple(name for name, _ in attrs)))

    def handle_endtag(self, tag):
        self.shape.append((f"/{tag}", ()))


_HOSTILE = st.text(st.sampled_from("abc <>/\"'&=!-{}%#*[]()_:.\r\n"), min_size=1, max_size=40).filter(str.strip)


def _shape_of(title: str, name: str, reason: str) -> list[tuple[str, tuple[str, ...]]]:
    design = Design(image=IMAGE, image_position="left")
    filled = values(
        ready=(MailTitle(title, 2020, "movie", reason, url="https://a.example", genres=(reason,)),),
        name=name,
        design=design,
        note="Hi {user}, try {title} and {titles}.",
        inbox_line="{title} {user}",
    )
    return _Shape(render(starter(design), filled)).shape


@settings(max_examples=60, deadline=None)
@given(title=_HOSTILE, name=_HOSTILE, reason=_HOSTILE)
def test_a_title_or_a_name_never_adds_markup(title, name, reason):
    assert _shape_of(title, name, reason) == _shape_of("word", "word", "word")


@pytest.mark.parametrize(
    "source",
    [
        "{% for t in ready %}<img alt={{ t.title }}>{% endfor %}",
        "{% for t in ask %}<span title={{ t.genres }}>x</span>{% endfor %}",
        "<p class=a{{ headline }}>x</p>",
        "<p {{ user }}>x</p>",
        "<p title={{ date }}>x</p>",
        '{% for t in ready %}{% if t.kind == "Show" %}<img alt={{ t.title }}>{% endif %}{% endfor %}',
    ],
)
def test_a_value_inside_a_tag_without_quotes_is_refused(source):
    assert refusal(source) == 'Put quotes around every value inside a tag, like alt="{{ t.title }}".'


@pytest.mark.parametrize(
    "source",
    [
        '{% for t in ready %}<a href="https://example.com/?q={{ t.title }}">{{ t.title }}</a>{% endfor %}',
        "{% for t in ready %}<img alt='{{ t.title }}' width=96>{% endfor %}",
        '<p title="{{ headline }} on {{ date }}">{{ user }}</p>',
    ],
)
def test_a_value_in_quotes_or_between_tags_passes(source):
    check(source)


@pytest.mark.parametrize(
    ("source", "said"),
    [
        ("{{ server|trim('" + "a" * 21 + "') }}", "“|trim” takes at most 20 characters."),
        ("{{ server|truncate(80, true, '" + "a" * 21 + "') }}", "The ending of “|truncate” is at most 20 characters."),
    ],
)
def test_long_text_typed_into_a_filter_is_refused(source, said):
    assert refusal(source) == f"Line 1: {said}"
    check(source.replace("a" * 21, "a" * 20))


@pytest.mark.parametrize("changed", ["title", "capitalize", "upper", "trim('" + "b" * 19 + "a')", "truncate(1500)"])
def test_the_most_a_template_can_change_text_stays_quick(changed):
    """The longest text a filter takes, in words of one letter, as often as three loops are allowed to."""
    body = "{% if '" + "a " * 1000 + "'|" + changed + " %}{% endif %}"
    times = next(count for count in range(20, 0, -1) if allowed(_LOOPS + body * count + _ENDS))

    started = time.monotonic()
    check(_LOOPS + body * times + _ENDS)

    # A second or two here: the room is for a busy machine.
    assert time.monotonic() - started < 15
