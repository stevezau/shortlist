"""When the missing picks email goes, what is recorded, and that it never goes twice or leaks an address."""

from __future__ import annotations

import smtplib
import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from loguru import logger

from shortlist.engine.breaker import TRIP_AFTER
from shortlist.engine.clients.plextv import MailContact
from shortlist.server.db.models import Event, MissingPick, PickOffer, User
from shortlist.server.services.email import recipients as email_recipients
from shortlist.server.services.email import sender
from shortlist.server.services.email.message import standard_intro
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, FRIDAY, SAM, world


@pytest.fixture
def mailing(sessions, secrets, monkeypatch):
    return world(sessions, secrets, monkeypatch)


def offers(box) -> list[tuple[int, str]]:
    with box.sessions() as session:
        rows = session.query(User.plex_account_id, PickOffer.channel).join(PickOffer, PickOffer.user_id == User.id)
        return sorted((account, channel) for account, channel in rows)


def recipients(box) -> list[str]:
    return sorted(message["To"] for message in box.mail.sent)


def test_each_person_gets_their_own_titles_and_they_are_recorded(mailing):
    result = sender.run_email(mailing.state)

    assert result["detail"].startswith("Sent 2 emails")
    assert recipients(mailing) == sorted(ADDRESSES.values())
    alex = next(m for m in mailing.mail.sent if m["To"] == ADDRESSES[ALEX])
    body = alex.get_body(("plain",)).get_content()
    assert "alex film 1" in body and "sam film" not in body
    assert f"https://watch.plex.tv/movie/film-{ALEX * 100 + 1}" in body
    assert "That asks Den for it." in body
    assert alex["Subject"] == "3 films you might want"
    assert alex["List-Unsubscribe"] == "<mailto:films@example.org?subject=Stop>"
    assert offers(mailing) == [(ALEX, "email")] * 3 + [(SAM, "email")] * 3


def test_a_second_pass_the_same_day_sends_nothing(mailing):
    sender.run_email(mailing.state)

    sender.run_email(mailing.state)

    assert len(mailing.mail.sent) == 2


def test_a_crash_between_the_record_and_the_send_never_mails_twice(mailing):
    def die(message):
        raise KeyboardInterrupt

    mailing.mail.on_send = die
    with pytest.raises(KeyboardInterrupt):
        sender.run_email(mailing.state)
    mailing.mail.on_send = lambda message: None

    sender.run_email(mailing.state)

    assert recipients(mailing) == [ADDRESSES[SAM]]


def test_two_passes_at_once_mail_each_person_once(threaded_sessions, secrets, monkeypatch):
    box = world(threaded_sessions, secrets, monkeypatch)
    together = threading.Barrier(2, timeout=20)
    real = sender.addresses

    def addresses(*args):
        together.wait()
        return real(*args)

    monkeypatch.setattr(sender, "addresses", addresses)
    passes = [threading.Thread(target=sender.run_email, args=(box.state,)) for _ in range(2)]

    for thread in passes:
        thread.start()
    for thread in passes:
        thread.join(30)

    assert recipients(box) == sorted(ADDRESSES.values())


def test_a_refused_recipient_is_not_retried_until_the_next_week(mailing, monkeypatch):
    def refuse(message):
        if message["To"] == ADDRESSES[ALEX]:
            raise smtplib.SMTPRecipientsRefused({ADDRESSES[ALEX]: (550, b"no such user")})

    mailing.mail.on_send = refuse
    sender.run_email(mailing.state)
    mailing.mail.on_send = lambda message: None
    again = sender.run_email(mailing.state)

    assert "1 already emailed lately, 1 refused earlier, to be tried again later" in again["detail"]
    assert recipients(mailing) == [ADDRESSES[SAM]]
    assert {account for account, _ in offers(mailing)} == {SAM}

    monkeypatch.setattr(sender, "local_now", lambda: FRIDAY + timedelta(days=7))
    sender.run_email(mailing.state)
    assert ADDRESSES[ALEX] in recipients(mailing)


def test_a_server_that_cannot_be_reached_records_nothing(mailing):
    mailing.mail.unreachable = True

    with pytest.raises(RuntimeError, match="Couldn't connect"):
        sender.run_email(mailing.state)

    assert offers(mailing) == []


def test_a_wrong_password_is_said_in_plain_words(mailing):
    mailing.mail.password = "other"

    with pytest.raises(RuntimeError) as raised:
        sender.run_email(mailing.state)

    assert str(raised.value).startswith("The mail server refused the user name or password.")
    assert "@" not in str(raised.value)


def test_a_connection_that_breaks_mid_send_keeps_the_record_and_stops(mailing):
    def drop(message):
        raise smtplib.SMTPServerDisconnected("gone")

    mailing.mail.on_send = drop
    with pytest.raises(RuntimeError, match="broke while sending"):
        sender.run_email(mailing.state)

    assert {account for account, _ in offers(mailing)} == {ALEX}

    mailing.mail.on_send = lambda message: None
    again = sender.run_email(mailing.state)

    assert recipients(mailing) == [ADDRESSES[SAM]]
    assert "1 whose last email may not have arrived because the connection broke" in again["detail"]
    assert "already emailed" not in again["detail"]


def test_no_address_reaches_a_log_or_the_audit(mailing):
    lines: list[str] = []
    sink = logger.add(lines.append, level="TRACE")

    def refuse(message):
        raise smtplib.SMTPRecipientsRefused({message["To"]: (550, b"no " + message["To"].encode())})

    mailing.mail.on_send = refuse
    try:
        result = sender.run_email(mailing.state)
    finally:
        logger.remove(sink)

    with mailing.sessions() as session:
        events = [str(e.message) for e in session.query(Event).filter_by(scope="email.send")]
    assert len(events) == 1
    assert "@" not in "".join(lines) + result["detail"] + events[0]


@pytest.mark.parametrize("how", ["safe mode", "dry run"])
def test_nothing_is_sent_or_recorded_in_safe_mode_or_a_dry_run(mailing, monkeypatch, how):
    if how == "safe mode":
        monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")

    result = sender.run_email(mailing.state, dry_run=how == "dry run")

    assert result["detail"].startswith("Would have sent 2 emails")
    assert mailing.mail.sent == [] and mailing.mail.logins == []
    assert offers(mailing) == []


@pytest.mark.parametrize(
    ("key", "value", "said"),
    [
        ("email.enabled", False, "The email is off"),
        ("requests.watchlist_mode", "off", "Nothing was sent. First choose what happens under Watchlist requests"),
        ("requests.enabled", False, "Nothing was sent. Turn on Find missing titles first"),
        ("email.audience", "nobody", "Nobody is chosen"),
        ("email.day", 0, "Not due today"),
        ("email.when", "monthly", "Not due today"),
    ],
)
def test_it_waits_until_it_is_switched_on_and_due(mailing, key, value, said):
    mailing.set(key, value)

    assert sender.run_email(mailing.state)["detail"].startswith(said)
    assert mailing.mail.sent == []


def test_choose_people_sends_only_to_those_switched_on(mailing):
    mailing.set("email.audience", "chosen")
    with mailing.sessions() as session:
        session.query(User).filter_by(plex_account_id=SAM).update({"email_picks": True})
        session.commit()

    sender.run_email(mailing.state)

    assert recipients(mailing) == [ADDRESSES[SAM]]


@pytest.mark.parametrize(("audience", "got"), [("everyone", [ALEX]), ("chosen", [])])
def test_a_person_switched_off_is_never_sent_to_and_choose_people_skips_the_undecided(mailing, audience, got):
    mailing.set("email.audience", audience)
    with mailing.sessions() as session:
        session.query(User).filter_by(plex_account_id=SAM).update({"email_picks": False})
        session.commit()

    sender.run_email(mailing.state)

    assert recipients(mailing) == [ADDRESSES[account] for account in got]


def test_a_person_switched_off_is_not_in_the_dry_run_count(mailing):
    with mailing.sessions() as session:
        session.query(User).filter_by(plex_account_id=SAM).update({"email_picks": False})
        session.commit()

    assert sender.run_email(mailing.state, dry_run=True)["detail"].startswith("Would have sent 1 email")


@pytest.mark.parametrize("why", ["age limit", "restriction profile", "stopped it", "not chosen", None])
def test_the_page_counts_the_people_the_schedule_sends_to(mailing, why):
    if why == "age limit":
        mailing.rated.add(ALEX)
    with mailing.sessions() as session:
        alex = session.query(User).filter_by(plex_account_id=ALEX).one()
        alex.restriction_profile = "teen" if why == "restriction profile" else ""
        alex.email_picks = False if why in ("stopped it", "not chosen") else None
        alex.email_stopped_at = datetime.now(UTC) if why == "stopped it" else None
        session.commit()
        store = SettingsStore(session, mailing.state.secrets)
        cfg, everyone = sender.saved_config(store), email_recipients.people(session)
        accounts = {user.id: user.plex_account_id for user in session.query(User)}
    contacts = email_recipients.addresses(mailing.state, "token", everyone)

    counted = sender.on_the_schedule(cfg, everyone, contacts)
    sender.run_email(mailing.state)

    assert sorted(ADDRESSES[accounts[user]] for user in counted) == recipients(mailing)
    assert len(counted) == (1 if why else 2)


def test_a_restriction_profile_and_a_missing_address_get_nothing_and_are_counted(mailing):
    with mailing.sessions() as session:
        session.query(User).filter_by(plex_account_id=ALEX).update({"restriction_profile": "teen"})
        session.commit()
    del mailing.addresses[SAM]

    detail = sender.run_email(mailing.state)["detail"]

    assert mailing.mail.sent == []
    assert "1 with no email address" in detail and "1 limited by age rating" in detail


def test_a_share_limited_by_age_rating_gets_nothing(mailing):
    mailing.rated.add(ALEX)

    detail = sender.run_email(mailing.state)["detail"]

    assert recipients(mailing) == [ADDRESSES[SAM]]
    assert "1 limited by age rating" in detail


@pytest.mark.parametrize("change", ["person", "email", "audience", "paused", "removed"])
def test_a_switch_moved_while_it_is_sending_is_obeyed(mailing, change):
    def after_alex(message):
        if change == "email":
            mailing.set("email.enabled", False)
        elif change == "audience":
            mailing.set("email.audience", "nobody")
        elif change == "paused":
            mailing.set("paused_all", True)
        else:
            gone = {"email_picks": False} if change == "person" else {"removed_at": datetime.now(UTC)}
            with mailing.sessions() as session:
                session.query(User).filter_by(plex_account_id=SAM).update(gone)
                session.commit()

    mailing.mail.on_send = after_alex

    detail = sender.run_email(mailing.state)["detail"]

    assert recipients(mailing) == [ADDRESSES[ALEX]]
    assert {account for account, _ in offers(mailing)} == {ALEX}
    assert "1 switched off while it was sending" in detail


@pytest.mark.parametrize("odd", ["=?utf-8?q?a=0D=0AQUIT?=@x.example", "jörg@example.com"])
def test_an_address_that_cannot_be_mailed_does_not_stop_the_others(mailing, odd):
    mailing.addresses[ALEX] = odd

    detail = sender.run_email(mailing.state)["detail"]

    assert recipients(mailing) == [ADDRESSES[SAM]]
    assert "1 with no email address" in detail


def test_a_title_with_no_page_is_left_out_and_none_means_no_email(mailing):
    mailing.slugs[ALEX * 100 + 1] = None
    for n in (1, 2, 3):
        mailing.slugs[SAM * 100 + n] = None

    sender.run_email(mailing.state)

    assert recipients(mailing) == [ADDRESSES[ALEX]]
    assert mailing.mail.sent[0]["Subject"] == "2 films you might want"


def test_a_title_links_to_imdb_and_still_goes_when_tmdb_does_not_answer(mailing):
    mailing.imdb.update({ALEX * 100 + 1: "tt0113277", ALEX * 100 + 2: ConnectionError("down")})

    sender.run_email(mailing.state)

    alex = next(m for m in mailing.mail.sent if m["To"] == ADDRESSES[ALEX])
    plain = alex.get_body(("plain",)).get_content()
    assert plain.count("Open in Plex: ") == 3
    assert plain.count("IMDb: ") == 1
    assert "https://www.imdb.com/title/tt0113277/" in plain


def test_a_tmdb_outage_is_not_waited_out_for_every_title(mailing):
    mailing.imdb.update({who * 100 + n: ConnectionError("down") for who in (ALEX, SAM) for n in (1, 2, 3)})

    sender.run_email(mailing.state)

    assert len(mailing.mail.sent) == 2
    assert len(mailing.imdb_asked) == TRIP_AFTER < 6


def test_a_dry_run_looks_up_no_imdb_links(mailing):
    sender.run_email(mailing.state, dry_run=True)

    assert mailing.imdb_asked == []


def test_the_same_title_is_not_offered_again_within_sixty_days(mailing, monkeypatch):
    sender.run_email(mailing.state)
    monkeypatch.setattr(sender, "local_now", lambda: FRIDAY + timedelta(days=7))

    result = sender.run_email(mailing.state)

    assert len(mailing.mail.sent) == 2
    assert "2 with nothing to offer" in result["detail"]


def test_the_test_goes_to_the_owner_and_records_no_offer(mailing):
    ok, message = sender.send_test(mailing.state)

    assert (ok, message) == (
        True,
        "Sent to o***@example.com, your Plex address. To use another, type it on your page under Users.",
    )
    assert recipients(mailing) == ["owner@example.com"]
    assert offers(mailing) == []


def test_the_test_goes_to_the_address_the_owner_typed(mailing):
    with mailing.sessions() as session:
        session.query(User).filter_by(user_type="owner").one().email_address = "me@example.net"
        session.commit()

    ok, message = sender.send_test(mailing.state)

    assert (ok, message) == (True, "Sent to m***@example.net.")
    assert recipients(mailing) == ["me@example.net"]


def test_the_test_says_so_when_the_owner_has_no_address(mailing, monkeypatch):
    monkeypatch.setattr(email_recipients, "plextv_account", lambda token, client_id, **_: {"email": ""})

    ok, message = sender.send_test(mailing.state)

    assert (ok, mailing.mail.sent) == (False, [])
    assert message.startswith("Your Plex account has no email address. Type one in")


def test_the_test_says_when_it_shows_sample_titles(mailing):
    with mailing.sessions() as session:
        owner = session.query(User).filter_by(user_type="owner").one()
        session.query(MissingPick).filter_by(user_id=owner.id).delete()
        session.commit()

    ok, message = sender.send_test(mailing.state)

    assert (ok, message) == (
        True,
        "Sent to o***@example.com, your Plex address. To use another, type it on your page under Users. "
        "It shows sample titles, because there is nothing to offer you yet.",
    )


@pytest.mark.parametrize(
    ("typed", "server", "shown"),
    [("Films", "Den", "Films"), ("", "Den", "Den"), ("   ", "Den", "Den"), ("", "", "Shortlist")],
)
def test_the_email_is_from_the_typed_name_else_the_servers(mailing, typed, server, shown):
    mailing.state.run_service.build_context = lambda **kwargs: SimpleNamespace(plex=SimpleNamespace(server_name=server))
    with mailing.sessions() as session:
        SettingsStore(session, mailing.state.secrets).set("email.from_name", typed)

    sender.run_email(mailing.state)

    assert {str(m["From"]) for m in mailing.mail.sent} == {f"{shown} <films@example.org>"}


def test_the_preview_is_that_persons_titles(mailing):
    with mailing.sessions() as session:
        sam = session.query(User).filter_by(plex_account_id=SAM).one().id

    preview = sender.preview(mailing.state, sam, {"count": 2})

    assert [t.title for t in preview.titles] == ["sam film 1", "sam film 2"]
    assert preview.words.heading == "sam, want any of these?"

    one = sender.preview(mailing.state, sam, {"count": 1}).words

    assert one.heading == "sam, want this one?"
    # The owner can start from the standard words and save them, so what they are given suits the most they send.
    assert preview.words.intro == preview.standard_intro
    assert one.intro == sender.preview(mailing.state, sam, {"count": 1}).standard_intro
    assert one.intro.startswith("Based on what you watch, you might like this one. It's not on Den yet.\n**To get it, ")


def test_the_steps_name_the_button_people_see():
    several, one = standard_intro("Den", "wait", button="Get it"), standard_intro("", "wait", one=True, overseerr=True)

    assert "these. They're not on Den yet.\n**To get one, add it" in several and "\n1. Tap **Get it**.\n" in several
    assert "this one. It's not on your Plex server yet.\n**To get it, request it:**\n1. Tap **Request it**." in one
    assert "2. On the page that opens, tap **Request**.\n" in one


def test_the_preview_promises_no_automatic_request_while_watchlist_requests_are_off():
    assert standard_intro("Den", "off") == standard_intro("Den", "wait")
    assert "If it's approved" in standard_intro("Den", "off")


def test_an_age_limit_is_known_without_an_address(monkeypatch):
    """Otherwise the owner is asked for an address that would then be sent nothing."""
    listed = {7: MailContact("", rated=True), 8: MailContact("not an address")}
    monkeypatch.setattr(email_recipients.PlexTvClient, "mail_contacts", lambda self, **_: dict(listed))

    found = email_recipients.addresses(SimpleNamespace(client_id="c"), "token", [])

    assert found == {7: MailContact("", rated=True), 8: MailContact("")}


def test_sending_by_hand_reaches_only_the_ticked_people_and_a_retry_never_mails_twice(sessions, secrets, monkeypatch):
    """It goes while the email is off, on any day and soon after the last one."""
    mailing = world(sessions, secrets, monkeypatch, pool=9)
    sender.run_email(mailing.state)
    mailing.mail.sent.clear()
    with mailing.sessions() as session:
        ids = {user.plex_account_id: user.id for user in session.query(User)}
        sam = session.get(User, ids[SAM])
        sam.email_picks, sam.email_stopped_at = False, datetime.now(UTC)
        session.commit()
    mailing.set("email.enabled", False)
    mailing.set("email.audience", "nobody")
    by_hand = sender.ByHand("one", frozenset(ids.values()))

    first = sender.run_email(mailing.state, by_hand=by_hand)
    again = sender.run_email(mailing.state, by_hand=by_hand)

    assert recipients(mailing) == [ADDRESSES[ALEX]]
    assert first["detail"].startswith("Sent 1 email") and "stopped the emails themselves" in first["detail"]
    assert again["detail"].startswith("Sent 0 emails")


def test_an_email_sent_by_hand_leaves_the_schedule_alone_and_repeats_no_title(sessions, secrets, monkeypatch):
    mailing = world(sessions, secrets, monkeypatch, pool=9)
    with mailing.sessions() as session:
        alex = session.query(User).filter_by(plex_account_id=ALEX).one().id
    sender.run_email(mailing.state, by_hand=sender.ByHand("one", frozenset({alex})))
    by_hand = mailing.mail.sent[0].get_body(("plain",)).get_content()
    with mailing.sessions() as session:
        assert sender.last_sent(SettingsStore(session, secrets)) == {alex: FRIDAY.date().isoformat()}

    # The scheduled one, the same day.
    assert sender.run_email(mailing.state)["detail"].startswith("Sent 2 emails")
    scheduled = next(m for m in mailing.mail.sent[1:] if m["To"] == ADDRESSES[ALEX]).get_body(("plain",)).get_content()
    assert "alex film 1 " in by_hand and "alex film 1 " not in scheduled
    # One by hand after it does not let the schedule go twice.
    sender.run_email(mailing.state, by_hand=sender.ByHand("two", frozenset({alex})))
    assert sender.run_email(mailing.state)["detail"].startswith("Sent 0 emails")
