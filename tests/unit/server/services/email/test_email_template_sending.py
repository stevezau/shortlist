"""The picks email drawn from the owner's own template: who gets what, and what happens when it cannot be filled."""

from __future__ import annotations

import pytest
from loguru import logger

from shortlist.server.db.models import Event, PickOffer, User
from shortlist.server.services.email import image, sender, stop
from tests.unit.server.services.email.design_support import picture
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, OWNER, SAM, world

PUBLIC = "https://shortlist.example.com"
OWN = (
    '<html><body><h1>OWN {{ headline }}</h1><p>For {{ user }}</p>{% if banner %}<img src="{{ banner }}" alt="">'
    '{% endif %}{% for t in ask %}<p>{{ t.title }} <img src="{{ t.poster }}" alt="">'
    '<a href="{{ t.link }}">{{ t.button }}</a></p>{% endfor %}'
    '{% if stop_link %}<a href="{{ stop_link }}">{{ stop_text }}</a>{% else %}{{ stop_text }}{% endif %}</body></html>'
)
#: Passes the check, whose made-up person is "Sam", and fails for the real "sam".
FAILS_FOR_SAM = OWN.replace("<body>", '<body>{% if user == "sam" %}{{ headline + 1 }}{% endif %}')
NO_IMAGE = OWN.replace('{% if banner %}<img src="{{ banner }}" alt="">{% endif %}', "")


@pytest.fixture
def mailing(sessions, secrets, monkeypatch, tmp_path):
    box = world(sessions, secrets, monkeypatch, config_dir=tmp_path)
    box.set("email.public_url", PUBLIC)
    box.tmp = tmp_path
    return box


def use(box, source: str = OWN) -> None:
    """Saved as the store holds it, as an earlier version may have left it: no check."""
    box.set("email.template_mode", "own")
    box.set("email.template", source)


def html_to(box, address: str) -> str:
    message = next(m for m in box.mail.sent if m["To"] == address)
    return message.get_body(("html",)).get_content()


def person_id(box, account: int) -> int:
    with box.sessions() as session:
        return session.query(User).filter_by(plex_account_id=account).one().id


def link_of(box, account: int) -> str:
    return stop.stop_url(box.state, PUBLIC, account)


def in_html(link: str) -> str:
    return link.replace("&", "&amp;")


def test_the_html_part_is_the_template_and_the_rest_of_the_message_is_unchanged(mailing):
    sender.run_email(mailing.state)
    standard = next(m for m in mailing.mail.sent if m["To"] == ADDRESSES[ALEX])
    mailing.mail.sent.clear()
    with mailing.sessions() as session:
        session.query(PickOffer).delete()
        session.commit()
    mailing.set("email.state", {})
    use(mailing)

    result = sender.run_email(mailing.state)

    own = next(m for m in mailing.mail.sent if m["To"] == ADDRESSES[ALEX])
    page = own.get_body(("html",)).get_content()
    assert "OWN " in page and "For alex" in page and "alex film 1" in page and "sam film" not in page
    assert "https://image.tmdb.org/t/p/w342/poster.jpg" in page
    assert f'href="{in_html(link_of(mailing, ALEX))}"' in page
    assert own.get_body(("plain",)).get_content() == standard.get_body(("plain",)).get_content()
    assert own["Subject"] == standard["Subject"]
    assert own["List-Unsubscribe"] == standard["List-Unsubscribe"]
    assert "Standard email" not in result["detail"]


def test_the_template_is_left_alone_while_the_mode_is_standard(mailing):
    mailing.set("email.template", OWN)

    sender.run_email(mailing.state)

    assert "OWN " not in html_to(mailing, ADDRESSES[ALEX])


@pytest.mark.parametrize(("source", "attached"), [(OWN, 1), (NO_IMAGE, 0)])
def test_the_image_is_attached_only_when_the_template_shows_it(mailing, source, attached):
    image.save(mailing.tmp, image.normalize(picture((40, 10))))
    use(mailing, source)

    sender.run_email(mailing.state)

    message = mailing.mail.sent[0]
    pictures = [part for part in message.walk() if part.get_content_maintype() == "image"]
    assert len(pictures) == attached
    if attached:
        cid = pictures[0]["Content-ID"].strip("<>")
        assert f'src="cid:{cid}"' in message.get_body(("html",)).get_content()


def test_a_broken_template_saved_earlier_still_sends_the_standard_email_to_everyone(mailing):
    use(mailing, "{% set x = 1 %}<p>{{ headline }}</p>")

    result = sender.run_email(mailing.state)

    assert len(mailing.mail.sent) == 2
    assert all("<h1" in html_to(mailing, address) for address in ADDRESSES.values())
    assert result["detail"] == (
        "Sent 2 emails, 2 got the Standard email because your template could not be filled in: "
        "Line 1: A template cannot set a value of its own. Take {% set %} out"
    )


def test_a_template_that_fails_for_one_person_logs_their_id_and_never_their_name(mailing):
    use(mailing, FAILS_FOR_SAM)
    lines: list[str] = []
    sink = logger.add(lines.append, format="{message}", level="WARNING")

    try:
        result = sender.run_email(mailing.state)
    finally:
        logger.remove(sink)

    assert "OWN " in html_to(mailing, ADDRESSES[ALEX])
    assert "OWN " not in html_to(mailing, ADDRESSES[SAM])
    assert "1 got the Standard email because your template could not be filled in: Line 1:" in result["detail"]
    said = [line for line in lines if "template" in line]
    assert len(said) == 1 and f"person {person_id(mailing, SAM)} " in said[0]
    assert "sam" not in said[0]
    with mailing.sessions() as session:
        event = session.query(Event).filter_by(scope="email.send").one()
    assert event.message["standard_instead"] == 1


def test_a_dry_run_sends_and_records_nothing(mailing):
    use(mailing, FAILS_FOR_SAM)

    result = sender.run_email(mailing.state, dry_run=True)

    assert mailing.mail.sent == []
    assert result["detail"].startswith("Would have sent 2 emails, 1 would have got the Standard email")
    with mailing.sessions() as session:
        assert session.query(PickOffer).count() == 0


def test_a_test_for_somebody_goes_to_the_owner_with_the_owners_stop_link(mailing):
    alex = person_id(mailing, ALEX)

    ok, message = sender.send_test(mailing.state, user_id=alex, draft={"template_mode": "own", "template": OWN})

    assert ok, message
    assert [m["To"] for m in mailing.mail.sent] == ["owner@example.com"]
    sent = mailing.mail.sent[0]
    page = sent.get_body(("html",)).get_content()
    assert "For alex" in page and "alex film 1" in page
    assert sent["List-Unsubscribe"].startswith(f"<{link_of(mailing, OWNER)}>")
    assert in_html(link_of(mailing, OWNER)) in page
    assert link_of(mailing, ALEX) not in sent["List-Unsubscribe"]
    assert in_html(link_of(mailing, ALEX)) not in page
    assert ADDRESSES[ALEX] not in sent.as_string()
    with mailing.sessions() as session:
        assert session.query(PickOffer).count() == 0


def test_a_draft_cannot_move_the_stop_link(mailing):
    draft = {"public_url": "https://elsewhere.example.com"}

    ok, message = sender.send_test(mailing.state, user_id=person_id(mailing, ALEX), draft=draft)

    assert ok, message
    assert mailing.mail.sent[0]["List-Unsubscribe"].startswith(f"<{link_of(mailing, OWNER)}>")
    assert "elsewhere" not in mailing.mail.sent[0].as_string()


@pytest.mark.parametrize(
    ("source", "said"),
    [
        ("<p>{{ titel }}</p>", "Line 1: There is no “titel”."),
        ("<p title={{ user }}>x</p>", "Put quotes around every value inside a tag"),
        ("", "Write a template first, or choose Standard."),
    ],
)
def test_a_test_of_a_template_with_a_problem_sends_nothing(mailing, source, said):
    ok, message = sender.send_test(
        mailing.state, user_id=person_id(mailing, ALEX), draft={"template_mode": "own", "template": source}
    )

    assert not ok
    assert message.startswith(said)
    assert mailing.mail.sent == []


def test_a_test_of_a_template_that_fails_for_that_person_sends_the_standard_email(mailing):
    ok, message = sender.send_test(
        mailing.state, user_id=person_id(mailing, SAM), draft={"template_mode": "own", "template": FAILS_FOR_SAM}
    )

    assert ok, message
    page = html_to(mailing, "owner@example.com")
    assert "OWN " not in page and "<h1" in page
    assert " This is the Standard email, because your template could not be filled in: Line 1: " in message
    assert message.endswith("so it only runs when the value is there.")


def test_a_test_for_nobody_known_is_no_answer(mailing):
    assert sender.send_test(mailing.state, user_id=9999, draft={}) is None
    assert mailing.mail.sent == []


def test_the_preview_is_what_the_template_sends_but_for_addresses(mailing):
    use(mailing)
    previewed = sender.preview(mailing.state, person_id(mailing, ALEX), {})
    sender.run_email(mailing.state)

    sent = html_to(mailing, ADDRESSES[ALEX])
    assert previewed.template_problem is None
    assert 'href="#stop"' in previewed.html
    assert "stop?t=" not in previewed.html
    assert previewed.html.count("alex film") == sent.count("alex film") == 3
