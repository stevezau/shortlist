"""The two emails about a title someone added to their Watchlist: who gets one, when, and only once."""

from __future__ import annotations

import smtplib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from shortlist.engine.library.table import LibraryTable
from shortlist.server.db.models import Event, RequestCandidate, Server, User, WatchlistTitle
from shortlist.server.services import jobs
from shortlist.server.services.email import account, news
from shortlist.server.services.requests import arrivals
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, SAM, world
from tests.unit.server.services.email.ready_support import film

MACHINE = "0123456789abcdef"
LATELY = timedelta(minutes=5)


@pytest.fixture
def mailing(sessions, secrets, monkeypatch, tmp_path):
    """Alex and Sam can open library 1. Both emails are on, and the picks email is off."""
    box = world(sessions, secrets, monkeypatch, pool=0)
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section("1", "one", [film(n) for n in range(1, 21)])
    table.replace_section("3", "4K", [replace(film(7), section_key="3", rating_key=3007)])
    box.state.run_service.library_table = table
    box.state.run_service.build_tmdb_only().poster_path = lambda tmdb_id, media: f"/poster-{tmdb_id}.jpg"
    box.access = {ALEX: {"1"}, SAM: {"1"}}
    #: What the owner hides from each person in a library they can open, None when Plex could not say.
    box.hidden = {ALEX: set(), SAM: set()}

    class Account:
        """The server read as one person."""

        def __init__(self, who: int) -> None:
            self.who = who

        def sections(self):
            if box.access[self.who] is None:
                raise ConnectionError("Plex did not answer")
            return [SimpleNamespace(key=int(key)) for key in box.access[self.who]]

        def close(self) -> None:
            pass

    def visible_to(token: int, keys: list[int]) -> set[int]:
        if box.hidden[token] is None:
            raise ConnectionError("Plex did not answer")
        return set(keys) - {1000 + n for n in box.hidden[token]}

    box.swapped = set()  # items Plex has given a new key since the library was read
    plex = SimpleNamespace(
        server_name="Den",
        clip_items=lambda keys: {key: True for key in keys if key not in box.swapped},
        holds_real_title=lambda item: item,
        as_account=Account,
        visible_to=visible_to,
    )
    # Each person's token is their account id, so the reads above know whose they are.
    history = SimpleNamespace(server_token_for=lambda profile: profile.plex_account_id)
    box.state.run_service.build_context = lambda **_: SimpleNamespace(plex=plex, history_source=history)
    with sessions() as session:
        session.add(Server(machine_id=MACHINE, url="http://plex.example"))
        session.commit()
    for key, value in {"email.enabled": False, "email.on_request": True, "email.on_ready": True}.items():
        box.set(key, value)
    return box


def lists(box, who: int, tmdb_id: int, *, status: str = "sent", ago: timedelta = LATELY, **changed) -> None:
    """``who`` has the title on their Watchlist, and the request for it is ``status`` ("" for none)."""
    with box.sessions() as session:
        user_id = session.query(User.id).filter_by(plex_account_id=who).scalar()
        fields = {"arrival": arrivals.AWAITED, "first_seen_at": datetime.now(UTC) - ago, **changed}
        if fields["arrival"] == arrivals.ARRIVED:
            fields.setdefault("arrived_at", datetime.now(UTC))
        session.add(WatchlistTitle(user_id=user_id, tmdb_id=tmdb_id, media="movie", title=f"Held {tmdb_id}", **fields))
        if status and session.query(RequestCandidate).filter_by(tmdb_id=tmdb_id).first() is None:
            session.add(RequestCandidate(tmdb_id=tmdb_id, media_type="movie", title=f"Held {tmdb_id}", status=status))
        session.commit()


def rows(box) -> dict[int, WatchlistTitle]:
    with box.sessions() as session:
        return {row.tmdb_id: row for row in session.query(WatchlistTitle)}


def sent(box) -> list[tuple[str, str]]:
    return [(message["To"], message["Subject"]) for message in box.mail.sent]


def body(message, kind: str = "plain") -> str:
    return message.get_body((kind,)).get_content()


def test_a_request_is_confirmed_once_and_only_to_who_made_it(mailing):
    lists(mailing, ALEX, 7)

    first, again = news.run_news(mailing.state), news.run_news(mailing.state)

    assert sent(mailing) == [(ADDRESSES[ALEX], "We got your request: Held 7")]
    text = body(mailing.mail.sent[0])
    assert "You added this to your Watchlist, so Den will try to get it" in text and "We're looking for it now." in text
    assert "You'll get another email when it's ready to watch." in text
    assert "Open in Plex" not in text and "None" not in body(mailing.mail.sent[0], "html")
    assert first["detail"] == "Told 1 person their request came in" and again["quiet"]
    assert rows(mailing)[7].asked_told_at is not None


def test_one_waiting_for_the_owner_says_so_and_a_refused_one_says_nothing(mailing):
    lists(mailing, ALEX, 7, status="pending")
    lists(mailing, SAM, 8, status="rejected")

    news.run_news(mailing.state)

    assert [to for to, _ in sent(mailing)] == [ADDRESSES[ALEX]]
    assert "It may need approval first." in body(mailing.mail.sent[0])


def test_an_arrival_opens_the_title_in_plex_and_is_told_once(mailing):
    lists(mailing, ALEX, 7, arrival=arrivals.ARRIVED, asked_told_at=datetime.now(UTC))

    news.run_news(mailing.state)
    news.run_news(mailing.state)

    assert sent(mailing) == [(ADDRESSES[ALEX], "Held 7 is ready to watch")]
    text = body(mailing.mail.sent[0])
    assert f"/server/{MACHINE}/details?key=" in text and "It was on your Watchlist" in text
    assert rows(mailing)[7].arrival == arrivals.DONE


def test_titles_added_together_share_one_email_that_shows_eight(mailing):
    for n in range(1, 11):
        lists(mailing, ALEX, n)

    news.run_news(mailing.state)

    [(_, subject)] = sent(mailing)
    text = body(mailing.mail.sent[0])
    assert subject == "We got your 10 requests" and "There are 2 more, not listed here." in text
    assert text.count("We're looking for it now.") == 8


def test_only_someone_still_adding_waits_and_their_titles_then_share_one_email(mailing):
    lists(mailing, ALEX, 7)
    lists(mailing, ALEX, 8, ago=timedelta(seconds=5))
    lists(mailing, SAM, 9)

    with pytest.raises(jobs.JobPostponed):
        news.run_news(mailing.state)
    assert sent(mailing) == [(ADDRESSES[SAM], "We got your request: Held 9")]

    with mailing.sessions() as session:
        session.query(WatchlistTitle).filter_by(tmdb_id=8).update({"first_seen_at": datetime.now(UTC) - LATELY})
        session.commit()
    news.run_news(mailing.state)
    assert sent(mailing)[1:] == [(ADDRESSES[ALEX], "We got your 2 requests")]
    text = body(mailing.mail.sent[1])
    assert "Held 7" in text and "Held 8" in text


@pytest.mark.parametrize("arrival", [arrivals.AWAITED, arrivals.ARRIVED])
@pytest.mark.parametrize("stopped", ["restricted", "said no", "age limit", "not chosen", "not on plex.tv"])
def test_nobody_is_emailed_who_should_not_be(mailing, arrival, stopped):
    lists(mailing, ALEX, 7, arrival=arrival)
    with mailing.sessions() as session:
        alex = session.query(User).filter_by(plex_account_id=ALEX).one()
        if stopped == "restricted":
            alex.restriction_profile = "little_kid"
        if stopped == "said no":
            alex.email_picks = False
        session.commit()
    if stopped == "age limit":
        mailing.rated.add(ALEX)
    if stopped == "not on plex.tv":
        del mailing.addresses[ALEX]
    if stopped == "not chosen":
        mailing.set("email.audience", "chosen")

    news.run_news(mailing.state)

    assert sent(mailing) == []


def test_only_someone_who_can_open_the_library_hears_it_arrived(mailing):
    lists(mailing, ALEX, 7, arrival=arrivals.ARRIVED)
    lists(mailing, SAM, 8, arrival=arrivals.ARRIVED)
    mailing.access = {ALEX: {"2"}, SAM: None}  # Plex could not say for Sam

    news.run_news(mailing.state)

    assert sent(mailing) == []
    assert (rows(mailing)[7].arrival, rows(mailing)[8].arrival) == (arrivals.DONE, arrivals.ARRIVED)
    mailing.access[SAM] = {"1"}
    news.run_news(mailing.state)
    assert [to for to, _ in sent(mailing)] == [ADDRESSES[SAM]]


def test_what_happened_while_an_email_was_off_is_not_sent_later(mailing):
    mailing.set("email.on_request", False)
    mailing.set("email.on_ready", False)
    lists(mailing, ALEX, 7)
    lists(mailing, ALEX, 8, arrival=arrivals.ARRIVED)

    news.run_news(mailing.state)
    mailing.set("email.on_request", True)
    mailing.set("email.on_ready", True)
    news.run_news(mailing.state)

    assert sent(mailing) == []


@pytest.mark.parametrize("off", ["safe mode", "paused", "stopped meanwhile"])
def test_nothing_is_sent_in_safe_mode_or_once_switched_off(mailing, monkeypatch, off):
    lists(mailing, ALEX, 7)
    if off == "safe mode":
        monkeypatch.setenv("SHORTLIST_DRY_RUN", "1")
    if off == "paused":
        mailing.set("paused_all", True)
    if off == "stopped meanwhile":
        real = news.addresses

        def addresses(*args, **kwargs):
            mailing.set("email.on_request", False)
            return real(*args, **kwargs)

        monkeypatch.setattr(news, "addresses", addresses)

    news.run_news(mailing.state)

    assert sent(mailing) == []
    assert rows(mailing)[7].asked_told_at is None


def test_nothing_to_record_never_asks_the_database():
    """It would wait for whoever is writing, and hold up that person's emails."""
    asked = []

    news._record(SimpleNamespace(sessions=lambda: asked.append("a session")), [], sent=False)

    assert asked == []


def test_a_mail_server_that_is_down_is_tried_again_and_a_refused_address_is_not(mailing):
    lists(mailing, ALEX, 7)
    mailing.mail.unreachable = True
    with pytest.raises(RuntimeError):
        news.run_news(mailing.state)
    assert rows(mailing)[7].asked_told_at is None

    mailing.mail.unreachable = False

    def refuse(message):
        raise smtplib.SMTPRecipientsRefused({ADDRESSES[ALEX]: (550, b"no such user")})

    mailing.mail.on_send = refuse
    assert news.run_news(mailing.state)["detail"] == "1 email refused by the mail server"
    assert news.run_news(mailing.state)["quiet"]
    with mailing.sessions() as session:
        logged = [event.message for event in session.query(Event).filter_by(scope="email.requests")]
    assert ADDRESSES[ALEX] not in str(logged) and [entry["refused"] for entry in logged] == [0, 1]


def test_the_owners_look_is_used_and_every_address_of_a_person(mailing):
    mailing.set("email.style", "dark")
    mailing.set("email.imdb_links", False)
    mailing.set("email.ready_button", "Play it")
    mailing.imdb[7] = "tt0000007"
    with mailing.sessions() as session:
        session.query(User).filter_by(plex_account_id=ALEX).one().email_address = "one@example.com; two@example.com"
        session.commit()
    lists(mailing, ALEX, 7, arrival=arrivals.ARRIVED)

    news.run_news(mailing.state)

    [message] = mailing.mail.sent
    html = body(message, "html")
    assert message["To"] == "one@example.com, two@example.com"
    assert "#161618" in html and "Play it" in html and "imdb.com" not in html


def test_disconnecting_the_account_switches_both_emails_off(mailing):
    account.disconnect(mailing.state)
    lists(mailing, ALEX, 7)

    news.run_news(mailing.state)

    assert sent(mailing) == []
    with mailing.sessions() as session:
        store = SettingsStore(session, mailing.state.secrets)
        assert not store.get("email.on_request") and not store.get("email.on_ready")


def test_an_email_that_cannot_be_written_stops_nobody_else_and_is_tried_again(mailing, monkeypatch):
    lists(mailing, ALEX, 7)
    lists(mailing, SAM, 8)
    write = news.build_message

    def fails_for_alex(words, *args, **kwargs):
        if kwargs["to"] == ADDRESSES[ALEX]:
            raise ValueError("no")
        return write(words, *args, **kwargs)

    with monkeypatch.context() as broken:
        broken.setattr(news, "build_message", fails_for_alex)
        news.run_news(mailing.state)
    assert [to for to, _ in sent(mailing)] == [ADDRESSES[SAM]]

    news.run_news(mailing.state)
    assert [to for to, _ in sent(mailing)] == [ADDRESSES[SAM], ADDRESSES[ALEX]]


def test_nobody_hears_of_a_title_the_owner_hides_from_them(mailing):
    lists(mailing, ALEX, 7, arrival=arrivals.ARRIVED)
    lists(mailing, SAM, 8, arrival=arrivals.ARRIVED)
    mailing.hidden = {ALEX: {7}, SAM: None}  # Plex could not say for Sam

    news.run_news(mailing.state)

    assert sent(mailing) == []
    assert (rows(mailing)[7].arrival, rows(mailing)[8].arrival) == (arrivals.DONE, arrivals.ARRIVED)


@pytest.mark.parametrize("ago, told", [(timedelta(hours=20), 1), (timedelta(days=2), 0)])
def test_what_arrived_long_before_a_pause_ended_is_not_sent(mailing, ago, told):
    lists(mailing, ALEX, 7, arrival=arrivals.ARRIVED, arrived_at=datetime.now(UTC) - ago)
    mailing.set("paused_all", True)
    news.run_news(mailing.state)
    mailing.set("paused_all", False)

    news.run_news(mailing.state)

    assert len(sent(mailing)) == told and rows(mailing)[7].arrival == arrivals.DONE


def test_an_email_switched_on_during_a_pause_leaves_out_what_came_before(mailing):
    mailing.set("email.on_ready", False)
    mailing.set("paused_all", True)
    lists(mailing, ALEX, 7, arrival=arrivals.ARRIVED)
    news.run_news(mailing.state)

    mailing.set("email.on_ready", True)
    mailing.set("paused_all", False)
    news.run_news(mailing.state)

    assert sent(mailing) == []


def test_titles_that_arrive_soon_after_an_email_share_the_next(mailing):
    lists(mailing, ALEX, 7, arrival=arrivals.ARRIVED)
    news.run_news(mailing.state)
    lists(mailing, ALEX, 8, arrival=arrivals.ARRIVED)
    lists(mailing, ALEX, 9, arrival=arrivals.ARRIVED)
    lists(mailing, SAM, 10, arrival=arrivals.ARRIVED)

    with pytest.raises(jobs.JobPostponed):
        news.run_news(mailing.state)
    assert [subject for _, subject in sent(mailing)] == ["Held 7 is ready to watch", "Held 10 is ready to watch"]

    with mailing.sessions() as session:
        session.query(WatchlistTitle).filter(WatchlistTitle.arrived_told_at.is_not(None)).update(
            {"arrived_told_at": datetime.now(UTC) - timedelta(minutes=31)}
        )
        session.commit()
    news.run_news(mailing.state)
    assert sent(mailing)[-1] == (ADDRESSES[ALEX], "2 titles you wanted are ready to watch")


def test_a_copy_they_can_see_counts_though_another_is_hidden(mailing):
    lists(mailing, ALEX, 7, arrival=arrivals.ARRIVED)
    mailing.access[ALEX] = {"1", "3"}
    mailing.hidden[ALEX] = {7}  # the one in library 1

    news.run_news(mailing.state)

    assert [to for to, _ in sent(mailing)] == [ADDRESSES[ALEX]]
    assert "metadata%2F3007" in body(mailing.mail.sent[0])


def test_a_title_whose_item_just_changed_waits_for_the_library_to_be_read_again(mailing):
    lists(mailing, ALEX, 8, arrival=arrivals.ARRIVED)
    mailing.swapped = {1008}
    news.run_news(mailing.state)
    assert sent(mailing) == [] and rows(mailing)[8].arrival == arrivals.ARRIVED

    mailing.swapped = set()
    news.run_news(mailing.state)
    assert len(sent(mailing)) == 1
