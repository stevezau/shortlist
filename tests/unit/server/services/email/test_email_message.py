"""Escaping, header safety and the words that follow the Watchlist mode."""

from __future__ import annotations

import re

import pytest

from shortlist.server.services.email import transport
from shortlist.server.services.email.message import MailTitle, build_message, words_for
from shortlist.server.services.settings.validation import VALIDATORS

NASTY = '<script>alert("x")</script>\r\nBcc: other@example.com'


def built():
    titles = [MailTitle(NASTY, 2020, "show", NASTY, "/p.jpg", 'https://watch.plex.tv/show/a"b')]
    words = words_for(NASTY, NASTY, "send_all", titles)
    return build_message(words, titles, to="a@example.com", from_name=NASTY, from_address="f@example.org")


def test_every_value_is_escaped_in_the_html():
    body = built().get_body(("html",)).get_content()

    assert "<script>" not in body
    assert "&lt;script&gt;" in body
    assert 'a"b' not in body


def test_no_value_can_start_a_new_header():
    message = built()
    wire = message.as_bytes().split(b"\n\n", 1)[0].decode()

    assert message["Bcc"] is None
    assert not any(line.startswith("Bcc:") for line in wire.splitlines())


def test_the_send_modes_say_it_is_requested_for_them():
    titles = [MailTitle("Heat", 1995, "movie", "Why.")]

    assert words_for("Alex", "Den", "send_suggested", titles).intro == (
        "Based on what you watch, you might like this one. It's not on Den yet.\n"
        "**To get it, add it to your Plex Watchlist:**\n"
        "1. Tap **Open in Plex**.\n"
        "2. On that page, tap **Add to Watchlist**.\n"
        "Den will try to get it, and it'll show up in Plex when it's ready."
    )
    assert words_for("Alex", "Den", "wait", titles).intro.endswith(
        "That asks Den for it. If it's approved, it'll show up in Plex when it's ready."
    )


def test_the_words_still_read_right_without_a_server_name():
    titles = [MailTitle("Heat", 1995, "movie", "Why.")]

    assert words_for("Alex", "", "send_all", titles).intro.endswith(
        "Your Plex server will try to get it, and it'll show up in Plex when it's ready."
    )
    assert "not on your Plex server yet" in words_for("Alex", "", "wait", titles).intro
    assert "That asks the owner for it." in words_for("Alex", "", "wait", titles).intro


def body_of(message, kind):
    return message.get_body((kind,)).get_content()


def sent(title: MailTitle):
    return build_message(
        words_for("Alex", "Den", "wait", [title]),
        [title],
        to="a@example.com",
        from_name="Den",
        from_address="f@example.org",
    )


@pytest.mark.parametrize("kind", ["html", "plain"])
@pytest.mark.parametrize(
    ("name", "year", "shown"),
    [("Bluey (2018)", 2018, "Bluey (2018)"), ("Low Tide", 2022, "Low Tide (2022)"), ("Low Tide", None, "Low Tide")],
)
def test_a_title_plex_names_with_its_year_says_it_once(kind, name, year, shown):
    body = body_of(sent(MailTitle(name, year, "show", "Why.")), kind)

    assert shown in body
    assert body.count("(20") == shown.count("(20")


def test_long_words_wrap_wherever_the_owner_a_title_or_a_reason_is_written():
    title = MailTitle("T" * 70, 2000, "movie", "R" * 70, url="https://watch.plex.tv", genres=("G" * 70,))
    words = words_for("N" * 70, "Den", "wait", [title], note="M" * 70, intro="I" * 70)
    message = build_message(words, [title], to="a@example.com", from_name="Den", from_address="f@example.org")

    html_part = body_of(message, "html")
    for text in ("T", "R", "G", "M", "I", "N"):
        element = re.search(rf'<(?:div|p|h1) style="([^"]*)">[^<]*{text * 70}', html_part)
        assert element and "overflow-wrap:anywhere;word-break:break-word" in element[1], text


def test_a_title_shows_its_genres_and_links_to_imdb():
    genres = ("Crime", "Drama", "Action", "Thriller")
    message = sent(
        MailTitle(
            "Heat", 1995, "movie", "Why.", url="https://watch.plex.tv/movie/heat", genres=genres, imdb_id="tt0113277"
        )
    )

    assert "Heat (1995)\nCrime, Drama\nWhy.\n" in body_of(message, "plain")
    assert "IMDb: https://www.imdb.com/title/tt0113277/" in body_of(message, "plain")
    assert "Crime, Drama</div>" in body_of(message, "html")
    assert 'href="https://www.imdb.com/title/tt0113277/"' in body_of(message, "html")


@pytest.mark.parametrize("imdb_id", ["", 'tt1"><script>', "nm0000199"])
def test_a_title_without_a_real_imdb_id_has_no_imdb_link(imdb_id):
    message = sent(MailTitle("Heat", 1995, "movie", "Why.", url="https://watch.plex.tv/movie/heat", imdb_id=imdb_id))

    assert "IMDb" not in body_of(message, "plain")
    assert "imdb" not in body_of(message, "html").lower()


def test_a_poster_path_that_is_not_a_tmdb_path_is_not_linked():
    assert MailTitle("Heat", None, "movie", "", "//evil.example/x.jpg").poster_url == ""


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("email.from_address", "a@example.com\r\nBcc: b@example.com"),
        ("email.from_address", "a@example.com, b@example.com"),
        ("email.from_name", "Films\r\nBcc: b@example.com"),
        ("email.server", "http://mail.example.com"),
        ("email.server", "mail.example.com:25"),
        ("email.count", 4),
        ("email.security", "plain"),
    ],
)
def test_a_value_that_could_break_a_message_cannot_be_saved(key, value):
    assert VALIDATORS[key](value) is not None


def test_a_metadata_address_is_never_connected_to():
    with pytest.raises(transport.ServerUnreachable, match="metadata"):
        transport.connect(transport.MailServer("169.254.169.254", 25, "none"))
