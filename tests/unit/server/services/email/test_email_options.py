"""Every two weeks, the owner's own words, a typed address and the link that stops the emails."""

from __future__ import annotations

from datetime import timedelta
from email import policy
from email.parser import BytesParser
from email.policy import SMTP

import pytest

from shortlist.server.db.models import Event, User
from shortlist.server.services.email import sender, stop
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, FRIDAY, SAM, world

TYPED = "alex.typed@example.net"


@pytest.fixture
def mailing(sessions, secrets, monkeypatch):
    return world(sessions, secrets, monkeypatch, pool=9)


def recipients(box) -> list[str]:
    return sorted(message["To"] for message in box.mail.sent)


def type_address(box, account: int, address: str) -> None:
    with box.sessions() as session:
        session.query(User).filter_by(plex_account_id=account).update({"email_address": address})
        session.commit()


def person_id(box, account: int) -> int:
    with box.sessions() as session:
        return session.query(User).filter_by(plex_account_id=account).one().id


@pytest.mark.parametrize(("when", "days_sent"), [("weekly", [0, 7, 14]), ("fortnightly", [0, 14])])
def test_every_two_weeks_sends_on_every_second_chosen_day(mailing, monkeypatch, when, days_sent):
    mailing.set("email.when", when)
    sent_on = []
    for days in (0, 7, 14):
        monkeypatch.setattr(sender, "local_now", lambda days=days: FRIDAY + timedelta(days=days))
        before = len(mailing.mail.sent)
        detail = sender.run_email(mailing.state)["detail"]
        if len(mailing.mail.sent) > before:
            sent_on.append(days)
        else:
            assert "already emailed lately" in detail

    assert sent_on == days_sent


def test_a_custom_schedule_decides_the_day_alone(mailing, monkeypatch):
    mailing.set("email.when", "custom")
    assert sender.run_email(mailing.state)["detail"] == "It has no schedule yet"
    # Written past the settings page, which refuses more than once a week.
    mailing.set("email.send_cron", "0 19 * * 2,4")
    sent_on = []
    for days in range(8):
        monkeypatch.setattr(sender, "local_now", lambda days=days: FRIDAY + timedelta(days=days))
        before = len(mailing.mail.sent)
        detail = sender.run_email(mailing.state)["detail"]
        if "Not due today" not in detail:
            sent_on.append(days)
            assert (len(mailing.mail.sent) > before) == (days == 4)

    assert sent_on == [4, 6]


def test_another_day_says_it_goes_every_two_weeks(mailing):
    mailing.set("email.when", "fortnightly")
    mailing.set("email.day", 0)

    detail = sender.run_email(mailing.state)["detail"]

    assert detail == "Not due today. The email goes on Mondays, every 2 weeks"


def test_the_owners_subject_and_message_are_sent_escaped_above_the_standard_words(mailing):
    mailing.set("email.subject", "Films\x07 for <you>")
    mailing.set("email.note", "Hello <b>there</b>\n\n  Second\x00 line  \n")

    sender.run_email(mailing.state)

    message = mailing.mail.sent[0]
    assert message["Subject"] == "Films for <you>"
    plain = message.get_body(("plain",)).get_content()
    assert "Hello <b>there</b>\n\nSecond line\n\nBased on what you watch, you might like these." in plain
    markup = message.get_body(("html",)).get_content()
    assert "<b>there" not in markup
    assert (
        markup.index("Hello &lt;b&gt;there&lt;/b&gt;</p>")
        < markup.index(">Second line</p>")
        < markup.index("Based on what you watch")
    )


def test_the_owners_way_to_ask_replaces_the_standard_words_and_is_escaped(mailing):
    mailing.set("email.intro", "Tap <b>Open in Plex</b>.\n\nThen the bookmark.")

    sender.run_email(mailing.state)

    message = mailing.mail.sent[0]
    plain = message.get_body(("plain",)).get_content()
    assert "want any of these?\n\nTap <b>Open in Plex</b>.\n\nThen the bookmark.\n\n" in plain
    assert "Not on Den" not in plain
    markup = message.get_body(("html",)).get_content()
    assert "Tap &lt;b&gt;Open in Plex&lt;/b&gt;.</p>" in markup
    assert ">Then the bookmark.</p>" in markup


def test_the_preview_shows_what_is_typed_over_what_is_saved(mailing):
    mailing.set("email.subject", "Saved subject")
    mailing.set("email.note", "Saved note")
    mailing.set("email.intro", "Saved way to ask")
    alex = person_id(mailing, ALEX)

    saved = sender.preview(mailing.state, alex, {}).words
    typed = sender.preview(
        mailing.state, alex, {"subject": "", "note": "Typed note", "intro": "Typed way to ask"}
    ).words
    standard = sender.preview(mailing.state, alex, {"intro": ""}).words

    assert (saved.subject, saved.note) == ("Saved subject", "Saved note")
    assert (saved.intro, typed.intro) == ("Saved way to ask", "Typed way to ask")
    assert standard.intro.startswith("Based on what you watch, you might like these. They're not on Den yet.")
    assert sender.preview(mailing.state, alex, {"intro": "Typed way to ask"}).standard_intro == standard.intro
    assert (typed.subject, typed.note) == ("3 films you might want", "Typed note")
    assert saved.footer == "To stop these emails, reply and ask."


def test_a_typed_address_replaces_the_plex_one(mailing):
    type_address(mailing, ALEX, TYPED)

    sender.run_email(mailing.state)

    assert recipients(mailing) == sorted([TYPED, ADDRESSES[SAM]])


def test_someone_with_no_plex_address_is_sent_to_the_typed_one(mailing):
    mailing.addresses[ALEX] = ""
    type_address(mailing, ALEX, TYPED)

    sender.run_email(mailing.state)

    assert TYPED in recipients(mailing)


def test_a_typed_address_never_gets_round_an_age_limit(mailing):
    mailing.addresses[ALEX] = ""
    mailing.rated.add(ALEX)
    type_address(mailing, ALEX, TYPED)

    detail = sender.run_email(mailing.state)["detail"]

    assert recipients(mailing) == [ADDRESSES[SAM]]
    assert "1 limited by age rating" in detail


def test_someone_plex_tv_does_not_list_gets_nothing_even_with_a_typed_address(mailing):
    del mailing.addresses[ALEX]
    type_address(mailing, ALEX, TYPED)

    detail = sender.run_email(mailing.state)["detail"]

    assert recipients(mailing) == [ADDRESSES[SAM]]
    assert "1 with no email address" in detail


def test_the_test_email_goes_to_the_owners_typed_address(mailing):
    type_address(mailing, 1, TYPED)

    ok, _ = sender.send_test(mailing.state)

    assert ok
    assert recipients(mailing) == [TYPED]


def test_with_no_public_address_the_footer_asks_for_a_reply(mailing):
    sender.run_email(mailing.state)

    message = mailing.mail.sent[0]
    assert message["List-Unsubscribe"] == "<mailto:films@example.org?subject=Stop>"
    assert message["List-Unsubscribe-Post"] is None
    assert "To stop these emails, reply and ask." in message.get_body(("plain",)).get_content()


@pytest.mark.parametrize(
    ("public_url", "one_click"),
    [("https://shortlist.example.com/a/rather/long/base/path", True), ("http://shortlist.example.com", False)],
)
def test_a_public_address_puts_each_persons_stop_link_in_their_email(mailing, public_url, one_click):
    mailing.set("email.public_url", public_url)

    sender.run_email(mailing.state)

    alex = next(m for m in mailing.mail.sent if m["To"] == ADDRESSES[ALEX])
    url = stop.stop_url(mailing.state, public_url, ALEX)
    assert url.startswith(f"{public_url}/api/email/stop?t=")
    assert f"Stop these emails: {url}" in alex.get_body(("plain",)).get_content()
    assert f'<a href="{url}"' in alex.get_body(("html",)).get_content()
    # On the wire: a folded or encoded-word header is no link to a mail app.
    wire = alex.as_bytes(policy=alex.policy.clone(linesep=SMTP.linesep))
    assert f"List-Unsubscribe: <{url}>, <mailto:films@example.org?subject=Stop>\r\n".encode() in wire
    assert (b"\r\nList-Unsubscribe-Post: List-Unsubscribe=One-Click\r\n" in wire) is one_click
    # Quoted-printable lines may hold 76 characters (RFC 2045); spam filters mark longer ones down.
    assert max(len(line) for line in wire.partition(b"\r\n\r\n")[2].splitlines()) <= 78


def test_a_long_subject_with_accents_is_split_as_mail_servers_expect(mailing):
    mailing.set("email.public_url", "https://shortlist.example.com/a/rather/long/base/path")
    subject = (
        "Les films et séries que vous pourriez aimer cette semaine, choisis pour vous à partir de ce que vous regardez"
    )
    mailing.set("email.subject", subject)

    sender.run_email(mailing.state)

    message = mailing.mail.sent[0]
    head = message.as_bytes(policy=message.policy.clone(linesep=SMTP.linesep)).partition(b"\r\n\r\n")[0].split(b"\r\n")
    # RFC 2047: a line with an encoded word holds at most 76 characters.
    assert max(len(line) for line in head if b"=?" in line) <= 78
    assert BytesParser(policy=policy.default).parsebytes(message.as_bytes())["Subject"] == subject


def test_an_address_corrected_during_a_pass_sends_nothing_to_the_old_one(mailing):
    type_address(mailing, SAM, "wrong.person@example.net")
    mailing.mail.on_send = lambda message: type_address(mailing, SAM, "sam.right@example.net")

    sender.run_email(mailing.state)
    assert recipients(mailing) == [ADDRESSES[ALEX]]
    mailing.mail.on_send = lambda message: None
    sender.run_email(mailing.state)

    assert recipients(mailing) == [ADDRESSES[ALEX], "sam.right@example.net"]


def test_a_stop_pressed_during_a_pass_is_obeyed(mailing):
    mailing.set("email.public_url", "https://shortlist.example.com")
    token = stop.stop_url(mailing.state, "https://x", SAM).partition("?t=")[2]
    mailing.mail.on_send = lambda message: stop.stop_emails(mailing.state, token, change=True)

    detail = sender.run_email(mailing.state)["detail"]

    assert recipients(mailing) == [ADDRESSES[ALEX]]
    assert "1 switched off while it was sending" in detail
    with mailing.sessions() as session:
        assert session.query(Event).filter_by(scope="email.stopped").count() == 1
