"""An email calls someone by their Plex username. The names the owner keeps for them can hold private notes."""

from __future__ import annotations

import pytest

from shortlist.server.db.models import MissingPick, User
from shortlist.server.services.email import news, recipients, request_emails, sender
from shortlist.server.services.requests import arrivals
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, world
from tests.unit.server.services.email.news_support import lists, news_world

NICKNAME, FRIENDLY = "Lex from work", "Alex (Eric's mate) (P)"


def noted(box) -> int:
    """The owner has their own names for Alex. Returns Alex's id."""
    with box.sessions() as session:
        alex = session.query(User).filter_by(plex_account_id=ALEX).one()
        alex.nickname, alex.friendly_name = NICKNAME, FRIENDLY
        session.commit()
        return alex.id


def calls_them_by_username(*texts: str) -> bool:
    text = "\n".join(texts)
    return "alex" in text and "Lex from work" not in text and "mate" not in text


@pytest.fixture
def owner_address(monkeypatch):
    monkeypatch.setattr(recipients, "plextv_account", lambda *_, **__: {"email": "owner@example.com"})


def test_the_picks_email_its_preview_and_its_test(sessions, secrets, monkeypatch, owner_address):
    box = world(sessions, secrets, monkeypatch)
    alex = noted(box)
    with box.sessions() as session:
        session.query(MissingPick).filter_by(user_id=alex).update({"title": "Heat"})
        session.commit()
    box.set("email.subject", "Picks for {user}")
    box.set("email.note", "Hello {user}")

    previewed = sender.preview(box.state, alex, {})
    sender.send_test(box.state, user_id=alex)
    sender.run_email(box.state)

    sent = [m for m in box.mail.sent if m["To"] in ("owner@example.com", ADDRESSES[ALEX])]
    assert len(sent) == 2
    assert previewed.words.subject == "Picks for alex" and calls_them_by_username(previewed.html)
    for message in sent:
        assert message["Subject"] == "Picks for alex"
        assert all(calls_them_by_username(part.get_content()) for part in message.iter_parts())


@pytest.mark.parametrize(("kind", "arrival"), [("asked", arrivals.AWAITED), ("arrived", arrivals.ARRIVED)])
def test_the_two_about_a_request(sessions, secrets, monkeypatch, tmp_path, owner_address, kind, arrival):
    box = news_world(sessions, secrets, monkeypatch, tmp_path)
    alex = noted(box)
    lists(box, ALEX, 7, arrival=arrival)

    previewed = request_emails.preview(box.state, alex, kind, {}, {})
    request_emails.send_test(box.state, alex, kind, {}, {})
    news.run_news(box.state)

    assert [m["To"] for m in box.mail.sent] == ["owner@example.com", ADDRESSES[ALEX]]
    assert calls_them_by_username(previewed.words.heading, previewed.html)
    for message in box.mail.sent:
        assert all(calls_them_by_username(message["Subject"], p.get_content()) for p in message.iter_parts())


def test_the_owner_still_reads_their_own_name_for_them(sessions, secrets, monkeypatch, tmp_path, owner_address):
    box = news_world(sessions, secrets, monkeypatch, tmp_path)

    _, said = request_emails.send_test(box.state, noted(box), "asked", {}, {})

    assert f"because {NICKNAME} has no request waiting" in said


TYPED = "Lexie"
#: ``email.user_name``, the name typed for them, whether Alex has a nickname, and what they are then called.
ORDER = [
    ("username", TYPED, True, TYPED),
    ("shortlist", TYPED, True, TYPED),
    ("shortlist", None, True, NICKNAME),
    ("shortlist", None, False, FRIENDLY),
    ("username", None, True, "alex"),
]


def called(box, choice: str, typed: str | None, nicknamed: bool) -> int:
    alex = noted(box)
    with box.sessions() as session:
        user = session.get(User, alex)
        user.shown_name = typed
        if not nicknamed:
            user.nickname = ""
        session.commit()
    box.set("email.user_name", choice)
    return alex


@pytest.mark.parametrize(("choice", "typed", "nicknamed", "expected"), ORDER)
def test_what_the_picks_email_and_its_preview_call_them(
    sessions, secrets, monkeypatch, owner_address, choice, typed, nicknamed, expected
):
    box = world(sessions, secrets, monkeypatch)
    alex = called(box, choice, typed, nicknamed)
    with box.sessions() as session:
        session.query(MissingPick).filter_by(user_id=alex).update({"title": "Heat"})
        session.commit()
    box.set("email.subject", "Picks for {user}")

    previewed = sender.preview(box.state, alex, {})
    sender.send_test(box.state, user_id=alex)
    sender.run_email(box.state)

    sent = [m for m in box.mail.sent if m["To"] in ("owner@example.com", ADDRESSES[ALEX])]
    assert previewed.words.subject == f"Picks for {expected}"
    assert [m["Subject"] for m in sent] == [f"Picks for {expected}"] * 2


@pytest.mark.parametrize(("kind", "arrival"), [("asked", arrivals.AWAITED), ("arrived", arrivals.ARRIVED)])
@pytest.mark.parametrize(("choice", "typed", "nicknamed", "expected"), ORDER)
def test_what_the_two_about_a_request_call_them(
    sessions, secrets, monkeypatch, tmp_path, owner_address, kind, arrival, choice, typed, nicknamed, expected
):
    box = news_world(sessions, secrets, monkeypatch, tmp_path)
    alex = called(box, choice, typed, nicknamed)
    lists(box, ALEX, 7, arrival=arrival)
    box.set(f"email.{kind}_subject", "For {user}")

    previewed = request_emails.preview(box.state, alex, kind, {}, {})
    request_emails.send_test(box.state, alex, kind, {}, {})
    news.run_news(box.state)

    assert previewed.words.subject == f"For {expected}"
    assert [m["Subject"] for m in box.mail.sent] == [f"For {expected}"] * 2
