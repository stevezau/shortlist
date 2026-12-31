"""The IMDb and Rotten Tomatoes scores beside each title's button, and where they come from."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from shortlist.engine.clients.mdblist import MdbListRateLimitError
from shortlist.engine.library.table import LibraryTable, TitleScores
from shortlist.engine.models import MediaType
from shortlist.server.db.models import Collection, RequestCandidate, Server, User, WatchlistTitle
from shortlist.server.services.email import news, scores, sender
from shortlist.server.services.email.message import DARK, NO_SCORES, Design, MailTitle, Scores, build_message, words_for
from shortlist.server.services.email.scores import ListedScores
from shortlist.server.services.requests import arrivals
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, world
from tests.unit.server.services.email.ready_support import deliver, film

HEAT = MailTitle("Heat", 1995, "movie", "Why.", url="https://x/heat", imdb_id="tt0113277", scores=Scores(8.3, 8.7))


class MdbList:
    """Answers like `MdbListClient`: from what is on file for nothing, and otherwise at one lookup a title."""

    def __init__(self, found=None, *, on_file=()):
        self.found, self.on_file = found or {}, set(on_file)
        self.cached_only, self.live_lookups, self.error = False, 0, None

    def rating(self, tmdb_id, media_type, source):
        if tmdb_id not in self.on_file:
            if self.cached_only:
                return None
            self.live_lookups += 1
            if self.error:
                raise self.error
            self.on_file.add(tmdb_id)
        score = self.found.get(tmdb_id, {}).get(source)
        return (score, 0) if score else None


@pytest.fixture
def mailing(sessions, secrets, monkeypatch):
    return world(sessions, secrets, monkeypatch)


def parts(title: MailTitle, **options) -> tuple[str, str]:
    """The HTML and the plain text of an email with one title to request."""
    message = build_message(
        words_for("Alex", "Den", "wait", [title], **options),
        [title],
        to="a@example.com",
        from_name="Den",
        from_address="f@example.org",
        design=Design(DARK),
    )
    return tuple(message.get_body((kind,)).get_content() for kind in ("html", "plain"))


def sent_to(mailing, account: int) -> str:
    message = next(m for m in mailing.mail.sent if m["To"] == ADDRESSES[account])
    return message.get_body(("plain",)).get_content()


def test_each_score_is_shown_and_links_to_its_site():
    html, plain = parts(HEAT)

    imdb = re.search(r'<a href="https://www\.imdb\.com/title/tt0113277/"[^>]*>(.*?)</a>', html)[1]
    tomatoes = re.search(r'<a href="https://www\.rottentomatoes\.com/search\?search=Heat"[^>]*>(.*?)</a>', html)[1]
    assert ">IMDb</span>" in imdb and imdb.endswith("8.3")
    assert tomatoes.endswith("87%")
    assert "IMDb 8.3: https://www.imdb.com/title/tt0113277/\nRotten Tomatoes 87%: https://www.rotten" in plain


@pytest.mark.parametrize(
    ("known", "imdb", "tomatoes"),
    [(NO_SCORES, "IMDb: ", ""), (Scores(8.3), "IMDb 8.3: ", ""), (Scores(None, 0.8), "IMDb: ", "Rotten Tomatoes 8%: ")],
)
def test_a_score_nobody_knows_is_left_out(known, imdb, tomatoes):
    html, plain = parts(replace(HEAT, scores=known))

    assert imdb in plain and "None" not in html + plain
    assert ("Rotten Tomatoes" in plain) == ("rottentomatoes" in html) == bool(tomatoes)
    assert tomatoes in plain


def test_a_show_is_searched_for_without_the_year_in_its_name():
    html, _ = parts(replace(HEAT, title="Bluey & Co (2018)", year=2018))

    assert 'search?search=Bluey%20%26%20Co"' in html


def test_the_switch_leaves_out_both_sites():
    html, plain = parts(HEAT, imdb_links=False)

    assert not re.search("imdb|rotten|8.3|87%", (html + plain).lower())


class TestListedScores:
    def test_both_scores_of_a_title_cost_one_lookup(self):
        client = MdbList({7: {"imdb": 6.9, "tomatoes": 7.8}})

        assert ListedScores(client).of(7, MediaType.MOVIE) == Scores(6.9, 7.8)
        assert client.live_lookups == 1

    def test_without_a_key_there_are_none(self):
        assert ListedScores(None).of(7, MediaType.MOVIE) == NO_SCORES

    def test_a_failure_leaves_the_scores_out_and_the_rest_come_from_what_is_on_file(self):
        client = MdbList({7: {"imdb": 6.9}, 8: {"imdb": 5.0}}, on_file=[8])
        client.error = MdbListRateLimitError("spent")
        listed = ListedScores(client)

        assert listed.of(7, MediaType.MOVIE) == NO_SCORES
        assert listed.of(8, MediaType.MOVIE) == Scores(5.0)
        assert listed.of(9, MediaType.MOVIE) == NO_SCORES
        assert client.live_lookups == 1

    def test_one_pass_asks_about_only_so_many_titles(self, monkeypatch):
        monkeypatch.setattr(scores, "MOST_LOOKUPS", 2)
        client = MdbList({n: {"imdb": 7.0} for n in range(1, 5)}, on_file=[4])
        listed = ListedScores(client)

        found = [listed.of(n, MediaType.MOVIE).imdb for n in range(1, 5)]

        assert found == [7.0, 7.0, None, 7.0]


def test_an_email_has_the_scores_of_titles_to_request(mailing):
    first = ALEX * 100 + 1
    mailing.imdb[first] = "tt0113277"
    mailing.state.run_service.build_mdblist_only = lambda: MdbList({first: {"imdb": 6.9, "tomatoes": 7.8}})

    sender.run_email(mailing.state)

    plain = sent_to(mailing, ALEX)
    assert "IMDb 6.9: https://www.imdb.com/title/tt0113277/" in plain
    assert "Rotten Tomatoes 78%: https://www.rottentomatoes.com/search?search=alex%20film%201" in plain


def test_an_email_has_the_library_scores_of_titles_ready_to_watch(mailing, tmp_path):
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "films", [film(1)])
    table.save_ratings([(1001, 1, TitleScores(imdb=8.3, rt_critic=8.7))])
    mailing.state.run_service.library_table = table
    with mailing.sessions() as session:
        session.add(Server(machine_id="0123456789abcdef", url="http://plex.example"))
        session.add(Collection(slug="picked", name="Picked", enabled=True, sort_order=0))
        session.commit()
    deliver(mailing, ALEX, [1])
    mailing.set("email.ready_count", 1)
    mailing.imdb[1] = "tt0113277"

    sender.run_email(mailing.state)

    text = sent_to(mailing, ALEX)
    assert "IMDb 8.3: https://www.imdb.com/title/tt0113277/\n" in text
    assert "Rotten Tomatoes 87%: https://www.rottentomatoes.com/search?search=Held%201\n" in text


def test_the_emails_about_a_request_have_the_scores_too(mailing):
    client = MdbList({7: {"imdb": 6.9, "tomatoes": 7.8}})
    mailing.state.run_service.build_mdblist_only = lambda: client
    mailing.imdb[7] = "tt0113277"
    for key, value in {"email.enabled": False, "email.on_request": True}.items():
        mailing.set(key, value)
    with mailing.sessions() as session:
        user_id = session.query(User.id).filter_by(plex_account_id=ALEX).scalar()
        seen = datetime.now(UTC) - timedelta(minutes=5)
        title = {"tmdb_id": 7, "title": "Held 7"}
        session.add(
            WatchlistTitle(user_id=user_id, media="movie", arrival=arrivals.AWAITED, first_seen_at=seen, **title)
        )
        session.add(RequestCandidate(media_type="movie", status="sent", **title))
        session.commit()

    news.run_news(mailing.state)

    text = sent_to(mailing, ALEX)
    assert "IMDb 6.9: https://www.imdb.com/title/tt0113277/\nRotten Tomatoes 78%: https://www.rotten" in text


def test_mdblist_is_asked_only_by_an_email_that_shows_the_scores(mailing):
    client = MdbList({ALEX * 100 + 1: {"imdb": 6.9}})
    mailing.state.run_service.build_mdblist_only = lambda: client

    sender.preview(mailing.state, 2, {})
    sender.run_email(mailing.state, dry_run=True)
    mailing.set("email.imdb_links", False)
    sender.run_email(mailing.state)

    assert mailing.mail.sent and client.live_lookups == 0


def test_the_preview_shows_a_score_already_on_file(mailing):
    first = ALEX * 100 + 1
    client = MdbList({first: {"imdb": 6.9, "tomatoes": 7.8}}, on_file=[first])
    mailing.state.run_service.build_mdblist_only = lambda: client

    page = sender.preview(mailing.state, 2, {}).html

    assert "&nbsp; 6.9</a>" in page and "78%</a>" in page
