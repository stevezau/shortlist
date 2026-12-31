"""The two emails about a request in the owner's own words and from their own template, their previews and tests."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest

from shortlist.server.db.models import RequestCandidate, User, WatchlistTitle
from shortlist.server.services.email import image, news, recipients, request_emails, sender
from shortlist.server.services.email.message import Design
from shortlist.server.services.email.template import TemplateProblem, always_empty, check, render, values_in
from shortlist.server.services.email.template_starter import starter
from shortlist.server.services.requests import arrivals
from tests.unit.server.services.email.design_support import picture
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, FRIDAY, OWNER, SAM
from tests.unit.server.services.email.news_support import MACHINE, body, lists, news_world, sent

BOTH = pytest.mark.parametrize("kind", ["asked", "arrived"])
PUBLIC = "https://shortlist.example.com"
OWN = (
    "<html><body><h1>OWN {{ headline }}</h1>{{ opening }}"
    "{% for t in ask %}<p>{{ t.title }}, {{ t.why }}</p>{% endfor %}"
    '{% for t in ready %}<p><a href="{{ t.link }}">{{ t.button }}: {{ t.title }}</a></p>{% endfor %}'
    '<a href="{{ stop_link }}">{{ stop_text }}</a></body></html>'
)


@pytest.fixture
def mailing(sessions, secrets, monkeypatch, tmp_path):
    box = news_world(sessions, secrets, monkeypatch, tmp_path)
    box.state.config_dir = tmp_path
    return box


def save(box, kind: str, **values: str) -> None:
    for name, value in values.items():
        box.set(f"email.{kind}_{name}", value)


def arrives(box, who: int, tmdb_id: int) -> None:
    lists(box, who, tmdb_id, arrival=arrivals.ARRIVED)


def id_of(box, account: int) -> int:
    with box.sessions() as session:
        return session.query(User).filter_by(plex_account_id=account).one().id


def shown(box, kind: str, own: dict | None = None, *, who: int = ALEX, **draft):
    return request_emails.preview(box.state, id_of(box, who), kind, own or {}, draft)


def by_address(box) -> dict:
    return {message["To"]: message for message in box.mail.sent}


def test_with_nothing_written_both_say_the_standard_words(mailing):
    lists(mailing, ALEX, 7)
    arrives(mailing, SAM, 8)

    news.run_news(mailing.state)

    told = by_address(mailing)
    assert body(told[ADDRESSES[ALEX]]).startswith(
        "alex, we got your request\n\nYou added this to your Watchlist, so Den will try to get it.\n"
    )
    assert "You'll get another email when it's ready to watch." in body(told[ADDRESSES[ALEX]])
    assert body(told[ADDRESSES[SAM]]).startswith(
        "sam, Held 8 is ready to watch\n\nIt was on your Watchlist, and is now on Den.\n\nHeld 8"
    )


@BOTH
def test_the_owners_words_replace_the_standard_ones_in_that_email_only(mailing, monkeypatch, kind):
    monkeypatch.setattr(request_emails, "local_now", lambda: FRIDAY)
    save(
        mailing,
        kind,
        subject="{user}: {titles}",
        heading="Hi {user}",
        note="**Hello** {user}",
        text="{title} is on the list.\nBack soon.",
        closing="From {month}",
    )
    lists(mailing, ALEX, 7)
    arrives(mailing, SAM, 8)

    news.run_news(mailing.state)

    asked, arrived = by_address(mailing)[ADDRESSES[ALEX]], by_address(mailing)[ADDRESSES[SAM]]
    ours, other = (asked, arrived) if kind == "asked" else (arrived, asked)
    name, title = ("alex", "Held 7") if kind == "asked" else ("sam", "Held 8")
    assert ours["Subject"] == f"{name}: {title}"
    for part in (body(ours), body(ours, "html")):
        assert f"Hi {name}" in part and f"{title} is on the list." in part and "From December" in part
        assert "Watchlist" not in part
    assert f"<strong>Hello</strong> {name}" in body(ours, "html")
    assert "is on the list" not in body(other) and "Watchlist" in body(other)


def test_the_button_is_its_own_then_the_picks_emails_then_the_standard_one(mailing):
    def button() -> str:
        return shown(mailing, "arrived").words.watch_button

    standard = button()
    mailing.set("email.ready_button", "Play it")
    picks = button()
    save(mailing, "arrived", button="Watch now")

    assert (standard, picks, button()) == ("Watch on Plex", "Play it", "Watch now")
    assert shown(mailing, "arrived").standard.watch_button == "Play it"


def test_the_owners_words_still_say_how_many_titles_are_not_listed(mailing):
    save(mailing, "asked", subject="{titles}", text="On its way.")
    for n in range(1, 11):
        lists(mailing, ALEX, n)

    news.run_news(mailing.state)

    message = mailing.mail.sent[0]
    assert message["Subject"] == "Held 1, Held 2 and 8 more"
    for part in (body(message), body(message, "html")):
        assert "On its way." in part and "There are 2 more, not listed here." in part


@BOTH
def test_an_own_template_draws_that_email_and_no_other(mailing, kind):
    mailing.set("email.public_url", PUBLIC)
    save(mailing, kind, template_mode="own", template=OWN)
    lists(mailing, ALEX, 7)
    arrives(mailing, SAM, 8)

    result = news.run_news(mailing.state)

    asked, arrived = (body(by_address(mailing)[ADDRESSES[who]], "html") for who in (ALEX, SAM))
    assert ("OWN " in asked, "OWN " in arrived) == (kind == "asked", kind == "arrived")
    if kind == "asked":
        assert "OWN alex, we got your request</h1>" in asked and "<p>Held 7, We&#39;re looking for it now.</p>" in asked
    else:
        assert f"server/{MACHINE}/details" in arrived and "Watch on Plex: Held 8</a>" in arrived
    assert "/api/email/stop?t=" in asked and "/api/email/stop?t=" in arrived
    assert "Standard email" not in result["detail"]
    assert not any("OWN" in body(message) for message in mailing.mail.sent)


def test_the_picks_template_never_draws_these_two(mailing):
    mailing.set("email.template_mode", "own")
    mailing.set("email.template", OWN)
    lists(mailing, ALEX, 7)

    news.run_news(mailing.state)

    assert "OWN" not in body(mailing.mail.sent[0], "html")


def test_a_template_that_cannot_be_filled_in_sends_the_standard_email_and_says_so(mailing):
    # Passes the check, whose made-up person is "Sam", and fails for the real "alex".
    broken = OWN.replace("<body>", '<body>{% if user == "alex" %}{{ headline + 1 }}{% endif %}')
    save(mailing, "asked", template_mode="own", template=broken)
    lists(mailing, ALEX, 7)
    lists(mailing, SAM, 8)

    result = news.run_news(mailing.state)

    alex, sam = (body(by_address(mailing)[ADDRESSES[who]], "html") for who in (ALEX, SAM))
    assert "OWN" not in alex and "Held 7" in alex and "OWN" in sam
    assert result["detail"].startswith("Told 2 people their request came in. 1 got the Standard email because")
    assert shown(mailing, "asked").template_problem and not shown(mailing, "asked").refused


@BOTH
def test_a_copy_of_the_picks_template_leaves_no_empty_button(mailing, kind):
    page = shown(mailing, kind, {"template_mode": "own", "template": starter(Design())})

    assert page.template_problem is None and "A sample film" in page.html
    assert ("Watch on Plex</a>" in page.html) is (kind == "arrived")
    assert 'href=""' not in page.html


@BOTH
@pytest.mark.parametrize("position", ["full", "left"])
def test_the_starter_can_be_saved_and_holds_what_the_standard_email_does(mailing, kind, position):
    image.save(mailing.state.config_dir, picture((600, 200)))
    source = starter(Design(image_position=position), email=kind, descriptions=True)

    check(source, kind)

    written = " ".join(re.findall(r"\{\{.*?\}\}", source, re.DOTALL))
    assert not [name for name in always_empty(kind) if re.search(rf"(?<![\w.]){re.escape(name)}\b", written)]
    standard = shown(mailing, kind, image_position=position)
    own = shown(mailing, kind, {"template_mode": "own", "template": source}, image_position=position)
    for words in ("A sample film", "IMDb", "7.4", "84%", "/api/email/image?v=", own.words.heading):
        assert words in own.html and words in standard.html, words
    assert own.html.count("Watch on Plex</a>") == (2 if kind == "arrived" else 0)


@pytest.mark.parametrize(
    ("kind", "source", "wrong"),
    [
        ("asked", "{% for t in ask %}{% if not t.button %}{{ t.title + 1 }}{% endif %}{% endfor %}", "Line 1"),
        (
            "asked",
            '{% for t in ask %}{% if not t.link %}<a title={{ t.title }} href="#">x</a>{% endif %}{% endfor %}',
            "quotes",
        ),
        ("arrived", "{% for t in ready %}{% if not t.why %}{{ t.title + 1 }}{% endif %}{% endfor %}", "Line 1"),
    ],
)
def test_a_part_only_that_email_reaches_is_checked_too(kind, source, wrong):
    check(source)
    with pytest.raises(TemplateProblem, match=wrong):
        check(source, kind)


def test_a_picks_email_keeps_a_link_that_goes_nowhere():
    values = {"stop_link": "", "stop_text": "bye"}

    pages = {email: render('<a href=""> </a>bye', values, email=email) for email in ("picks", "asked", "arrived")}

    assert pages == {"picks": '<a href=""> </a>bye', "asked": "bye", "arrived": "bye"}


def test_the_editor_is_offered_only_what_each_email_has():
    (asked, of_asked), (arrived, of_arrived) = (
        [{value.name for value in values} for values in values_in(kind)] for kind in ("asked", "arrived")
    )

    assert "ask" in asked and "ready" not in asked and "why" in of_asked and "button" not in of_asked
    assert "ready" in arrived and "ask" not in arrived and "button" in of_arrived and "why" not in of_arrived


def test_a_preview_shows_a_title_they_asked_for_and_one_that_arrived_for_them(mailing):
    lists(mailing, ALEX, 7, status="pending")
    with mailing.sessions() as session:
        session.query(RequestCandidate).one().poster_path = "/asked.jpg"
        session.commit()
    arrives(mailing, ALEX, 8)
    lists(mailing, SAM, 9)

    asked, arrived = shown(mailing, "asked"), shown(mailing, "arrived")

    assert asked.words.subject == "We got your request: Held 7"
    assert "It may need approval first." in asked.html and "/asked.jpg" in asked.html
    assert "Held 8" in arrived.html and "/api/picks/1008/poster" in arrived.html
    assert "Held 9" not in asked.html + arrived.html


@pytest.mark.parametrize("found", ["", "/tmdb.jpg"])
def test_the_poster_is_the_requests_pages_only_when_tmdb_gives_none(mailing, found):
    mailing.state.run_service.build_tmdb_only().poster_path = lambda tmdb_id, media: found
    lists(mailing, ALEX, 7)
    with mailing.sessions() as session:
        session.query(RequestCandidate).one().poster_path = "/kept.jpg"
        session.commit()

    news.run_news(mailing.state)

    page = body(mailing.mail.sent[0], "html")
    assert ("/kept.jpg" in page, "/tmdb.jpg" in page) == (not found, bool(found))


@pytest.mark.parametrize("status", ["rejected", ""])
def test_a_preview_shows_no_request_they_would_not_be_told_of(mailing, status):
    lists(mailing, ALEX, 7, ago=timedelta(hours=1))
    lists(mailing, ALEX, 8, status=status)

    page = shown(mailing, "asked")

    assert "Held 7" in page.html and "Held 8" not in page.html


def test_a_preview_shows_a_sample_to_someone_with_no_request(mailing):
    lists(mailing, SAM, 9)

    assert "A sample film" in shown(mailing, "asked").html
    assert "A sample film" in shown(mailing, "arrived", who=SAM).html


def test_a_preview_is_drawn_with_what_is_not_saved_and_saves_nothing(mailing):
    save(mailing, "asked", heading="Saved")

    page = shown(mailing, "asked", {"heading": "Typed for {user}"}, style="dark", on_ready=False)

    assert page.words.heading == "Typed for alex" and page.standard.heading == "alex, we got your request"
    assert "another email" not in page.standard.intro
    assert 'content="dark"' in page.html and 'content="dark"' not in shown(mailing, "asked").html
    assert shown(mailing, "asked").words.heading == "Saved"


def test_a_preview_shows_no_email_from_a_template_a_save_would_refuse(mailing):
    for source in ("", "{{ nothing }}"):
        page = shown(mailing, "arrived", {"template_mode": "own", "template": source})
        assert page.refused and page.html == "" and page.template_problem


def test_nobody_has_no_preview_and_no_test(mailing):
    assert request_emails.preview(mailing.state, 999, "asked", {}, {}) is None
    assert request_emails.send_test(mailing.state, 999, "asked", {}, {}) is None


class TestSendThisToMe:
    @pytest.fixture(autouse=True)
    def owner_address(self, monkeypatch):
        monkeypatch.setattr(recipients, "plextv_account", lambda *_, **__: {"email": "owner@example.com"})

    def test_it_is_that_persons_email_with_the_owners_stop_link(self, mailing):
        mailing.set("email.public_url", PUBLIC)
        arrives(mailing, ALEX, 8)
        own = {"subject": "{title} is in", "template_mode": "own", "template": OWN}

        ok, said = request_emails.send_test(
            mailing.state, id_of(mailing, ALEX), "arrived", own, {"public_url": "https://elsewhere.example.com"}
        )

        message = mailing.mail.sent[0]
        page = body(message, "html")
        assert ok and said.startswith("Sent to o***@example.com") and "sample" not in said
        assert (message["To"], message["Subject"]) == ("owner@example.com", "Held 8 is in")
        assert "OWN alex, Held 8 is ready to watch" in page and f"server/{MACHINE}/details" in page
        stop_link = sender.stop_url(mailing.state, PUBLIC, OWNER)
        assert stop_link.replace("&", "&amp;") in page and "elsewhere" not in page

    @pytest.mark.parametrize(
        ("kind", "why"),
        [
            ("asked", "because alex has no request waiting."),
            ("arrived", "because nothing alex asked for has arrived yet."),
        ],
    )
    def test_it_says_when_the_title_is_a_sample(self, mailing, kind, why):
        ok, said = request_emails.send_test(mailing.state, id_of(mailing, ALEX), kind, {}, {})

        assert ok and why in said and "A sample film" in body(mailing.mail.sent[0])

    @BOTH
    def test_a_title_that_could_not_be_read_is_not_called_missing(self, mailing, kind):
        lists(mailing, ALEX, 7)
        arrives(mailing, ALEX, 8)

        def unread():
            raise RuntimeError("no key")

        mailing.state.run_service.build_tmdb_only = unread

        ok, said = request_emails.send_test(mailing.state, id_of(mailing, ALEX), kind, {}, {})

        assert ok and "because the real one couldn't be read. Try again." in said
        assert "no request" not in said and "has arrived" not in said
        assert "A sample film" in body(mailing.mail.sent[0])

    def test_it_goes_to_nobody_else_and_records_nothing(self, mailing):
        lists(mailing, ALEX, 7)

        request_emails.send_test(mailing.state, id_of(mailing, ALEX), "asked", {}, {})

        assert [to for to, _ in sent(mailing)] == ["owner@example.com"]
        with mailing.sessions() as session:
            assert session.query(WatchlistTitle).one().asked_told_at is None

    def test_a_template_that_cannot_be_saved_is_not_sent(self, mailing):
        own = {"template_mode": "own", "template": "{{ nothing }}"}

        ok, said = request_emails.send_test(mailing.state, id_of(mailing, ALEX), "asked", own, {})

        assert not ok and "There is no “nothing”" in said and not mailing.mail.sent
