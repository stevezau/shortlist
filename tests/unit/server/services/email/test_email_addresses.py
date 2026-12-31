"""More than one address for one person: what may be typed, and that they are still emailed once."""

from __future__ import annotations

import pytest

from shortlist.engine.clients.plextv import MailContact
from shortlist.server.db.models import PickOffer, User
from shortlist.server.services.email import recipients, sender, transport
from shortlist.server.services.email.transport import MAX_ADDRESSES, joined_addresses, split_addresses
from tests.log_support import captured_messages
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, SAM, world

JOE, DEBRA = "joe@example.com", "debra@example.com"


@pytest.mark.parametrize(
    ("typed", "kept"),
    [
        (JOE, JOE),
        (f"{JOE};{DEBRA}", f"{JOE}; {DEBRA}"),
        (f"  {JOE} ,  {DEBRA} ; ", f"{JOE}; {DEBRA}"),
        (f"{JOE};;,{DEBRA},", f"{JOE}; {DEBRA}"),
        (f"{JOE}; JOE@Example.com; {DEBRA}", f"{JOE}; {DEBRA}"),
        ("; ".join(f"p{n}@example.com" for n in range(MAX_ADDRESSES)), None),
    ],
)
def test_addresses_are_kept_apart_by_a_semicolon_once_each(typed, kept):
    assert joined_addresses(typed) == (typed if kept is None else kept)


@pytest.mark.parametrize(
    "typed",
    [
        "",
        " ; , ",
        "joe",
        f"{JOE}; debra",
        f"{JOE} {DEBRA}",
        f"Joe <{JOE}>; {DEBRA}",
        "; ".join(f"p{n}@example.com" for n in range(MAX_ADDRESSES + 1)),
        "; ".join(f"{'x' * 60}{n}@example.com" for n in range(4)),
        # Nothing between two addresses, or dressed up as one, may start a header or add a hidden recipient.
        f"{JOE};\r\nBcc: other@example.com",
        f"{JOE}\r\nBcc: other@example.com; {DEBRA}",
        f"{JOE};\nSubject: x",
        f"{JOE}; =?utf-8?q?other=40example.com?=",
        f'{JOE}; "a;b"@example.com',
        f"{JOE}; other@example.com\x00",
        f"{JOE}; jöe@example.com",
    ],
)
def test_one_part_that_is_not_a_plain_address_refuses_them_all(typed):
    assert joined_addresses(typed) is None


def test_splitting_alone_says_nothing_about_what_a_part_is():
    assert split_addresses("a; b,c ;; A") == ["a", "b", "c"]


@pytest.mark.parametrize(
    ("address", "masked"),
    [(JOE, "j***@example.com"), (f"{JOE}; {DEBRA}", "j***@example.com, d***@example.com"), ("", "")],
)
def test_every_address_is_masked(address, masked):
    assert recipients.mask(address) == masked


@pytest.fixture
def mailing(sessions, secrets, monkeypatch):
    return world(sessions, secrets, monkeypatch)


def type_address(box, account: int, address: str) -> None:
    with box.sessions() as session:
        session.query(User).filter_by(plex_account_id=account).update({"email_address": address})
        session.commit()


def offers(box, account: int) -> int:
    with box.sessions() as session:
        return session.query(PickOffer).join(User).filter(User.plex_account_id == account).count()


def test_one_message_goes_to_every_address_and_the_person_is_emailed_once(mailing):
    type_address(mailing, ALEX, f"{JOE}; {DEBRA}")

    result = sender.run_email(mailing.state)
    again = sender.run_email(mailing.state)

    assert result["detail"] == "Sent 2 emails"
    assert sorted(message["To"] for message in mailing.mail.sent) == [f"{JOE}, {DEBRA}", ADDRESSES[SAM]]
    assert offers(mailing, ALEX) == 3
    assert again["detail"].startswith("Sent 0 emails") and len(mailing.mail.sent) == 2
    theirs = next(message for message in mailing.mail.sent if JOE in message["To"])
    assert theirs["Cc"] is None and theirs["Bcc"] is None
    assert "alex film 1" in theirs.get_body(("plain",)).get_content()


def test_an_address_the_server_refuses_does_not_stop_the_other_or_send_it_twice(mailing, monkeypatch):
    type_address(mailing, ALEX, f"{JOE}; {DEBRA}")
    smtp = transport.smtplib.SMTP

    class _RefusesDebra(smtp):
        def send_message(self, message):
            super().send_message(message)
            return {DEBRA: (550, b"no such user")} if DEBRA in message["To"] else {}

    monkeypatch.setattr(transport.smtplib, "SMTP", _RefusesDebra)

    with captured_messages("WARNING") as logged:
        result = sender.run_email(mailing.state)
    again = sender.run_email(mailing.state)

    assert result["detail"] == "Sent 2 emails, 1 with an address the mail server refused"
    assert logged == ["email: a message went, without 1 of its addresses the server refused"]
    assert DEBRA not in str(logged)
    assert again["detail"].startswith("Sent 0 emails") and len(mailing.mail.sent) == 2
    assert offers(mailing, ALEX) == 3


def test_when_every_address_is_refused_it_counts_as_refused_and_is_tried_again_later(mailing):
    type_address(mailing, ALEX, f"{JOE}; {DEBRA}")

    def refuse(message):
        if JOE in message["To"]:
            raise transport.smtplib.SMTPRecipientsRefused({JOE: (550, b"no"), DEBRA: (550, b"no")})

    mailing.mail.on_send = refuse

    result = sender.run_email(mailing.state)

    assert result["detail"] == "Sent 1 email, 1 refused by the mail server"
    assert offers(mailing, ALEX) == 0


def test_only_an_address_the_owner_typed_may_be_several(mailing):
    mailing.addresses[ALEX] = f"{JOE}; {DEBRA}"

    result = sender.run_email(mailing.state)

    assert result["detail"] == "Sent 1 email, 1 with no email address"
    assert [message["To"] for message in mailing.mail.sent] == [ADDRESSES[SAM]]


def test_typed_addresses_that_are_no_longer_all_addresses_get_nothing(mailing):
    type_address(mailing, ALEX, f"{JOE}; not-an-address")

    assert sender.run_email(mailing.state)["detail"] == "Sent 1 email, 1 with no email address"


def test_the_test_email_goes_to_every_address_the_owner_typed_for_themselves(mailing):
    with mailing.sessions() as session:
        session.query(User).filter_by(user_type="owner").update({"email_address": f"{JOE}; {DEBRA}"})
        session.commit()

    ok, message = sender.send_test(mailing.state)

    assert ok and message.startswith("Sent to j***@example.com, d***@example.com.")
    assert mailing.mail.sent[0]["To"] == f"{JOE}, {DEBRA}"
    assert mailing.mail.sent[0]["List-Unsubscribe"] == "<mailto:films@example.org?subject=Stop>"


def test_the_page_masks_each_address_and_never_shows_one_whole(mailing):
    type_address(mailing, ALEX, f"{JOE}; {DEBRA}")
    with mailing.sessions() as session:
        people = recipients.people(session)

    found = recipients.addresses(mailing.state, "token", people, for_page=True)

    assert found[ALEX] == MailContact(f"{JOE}; {DEBRA}")
    assert recipients.mask(found[ALEX].address) == "j***@example.com, d***@example.com"
