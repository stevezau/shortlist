"""Sending once at a time, going back a version, refused addresses, long descriptions, small pictures, and quiet
people."""

from __future__ import annotations

import asyncio
import io
import time
from datetime import UTC, date, datetime, timedelta

import pytest
from PIL import Image

from shortlist.server.db.models import Job, User, WatchedTitle, WatchSyncState
from shortlist.server.services import jobs
from shortlist.server.services.email import image, sender
from shortlist.server.services.email.about import about
from shortlist.server.settings_store import EMAIL_STATE_KEY, SettingsStore
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, FRIDAY, SAM, world

NEXT_FRIDAY = FRIDAY + timedelta(days=7)


@pytest.fixture
def mailing(sessions, secrets, monkeypatch):
    return world(sessions, secrets, monkeypatch, pool=9)


def user_id(box, account: int) -> int:
    with box.sessions() as session:
        return session.query(User.id).filter_by(plex_account_id=account).scalar()


def stored(box) -> dict:
    with box.sessions() as session:
        return SettingsStore(session, box.state.secrets).get(EMAIL_STATE_KEY)


def by_hand(box, *accounts: int, send: str = "one") -> sender.ByHand:
    return sender.ByHand(send, frozenset(user_id(box, account) for account in accounts))


def watched(box, account: int, viewed: date, *, really: date | None = None) -> None:
    def noon(day: date) -> datetime:
        return datetime(day.year, day.month, day.day, 12, tzinfo=UTC)

    with box.sessions() as session:
        uid = session.query(User.id).filter_by(plex_account_id=account).scalar()
        number = session.query(WatchedTitle).count() + 1
        session.add(
            WatchedTitle(
                user_id=uid,
                section_key="1",
                rating_key=number,
                media_type="movie",
                title="Heat",
                viewed_at=noon(viewed),
                source_viewed_at=noon(really) if really else None,
            )
        )
        session.commit()


def titles_of(message) -> set[str]:
    body = message.get_body(("plain",)).get_content()
    return {f"alex film {n}" for n in range(1, 10) if f"alex film {n}" in body}


def test_a_second_send_is_not_claimed_while_one_runs(sessions):
    jobs.enqueue(sessions, "email.send", {"send": "one", "user_ids": [1]})
    jobs.enqueue(sessions, "email.send")

    assert jobs._claim(sessions) is not None
    assert jobs._claim(sessions) is None


def test_a_scheduled_send_behind_send_now_picks_different_titles(threaded_sessions, secrets, monkeypatch):
    box = world(threaded_sessions, secrets, monkeypatch, pool=9)
    jobs.enqueue(box.sessions, "email.send", {"send": "one", "user_ids": [user_id(box, ALEX)]})
    jobs.enqueue(box.sessions, "email.send")

    for _ in range(2):
        asyncio.run(jobs.run_pending(box.state))

    first, second = [m for m in box.mail.sent if m["To"] == ADDRESSES[ALEX]]
    assert titles_of(first) and titles_of(second)
    assert not titles_of(first) & titles_of(second)


def test_the_queued_job_sends_to_the_ticked_people_alone(threaded_sessions, secrets, monkeypatch):
    box = world(threaded_sessions, secrets, monkeypatch)
    # Off, so a job read as a scheduled send would send nothing.
    box.set("email.enabled", False)
    payload = {"send": "abc", "user_ids": [user_id(box, SAM)]}

    async def send() -> jobs.JobReport:
        return await jobs.run_now(box.state, "email.send", payload)

    report = asyncio.run(send())

    assert report.status == "done", report.error
    assert [m["To"] for m in box.mail.sent] == [ADDRESSES[SAM]]
    assert stored(box)["hand"][str(user_id(box, SAM))]["send"] == "abc"


def test_a_second_send_by_hand_is_refused_while_one_waits(threaded_sessions):
    jobs.enqueue(threaded_sessions, "email.send")

    with pytest.raises(jobs.AlreadyQueued):
        jobs._enqueue_alone(threaded_sessions, "email.send", {"send": "two", "user_ids": [1]})

    with threaded_sessions() as session:
        assert session.query(Job).count() == 1


def test_the_version_before_can_still_read_what_a_send_by_hand_stored(mailing):
    sender.run_email(mailing.state, by_hand=by_hand(mailing, ALEX))
    sender.run_email(mailing.state)
    sender.run_email(mailing.state, by_hand=by_hand(mailing, SAM, send="two"))

    value = stored(mailing)

    # How that version reads it: `on`, from every entry under `people`.
    for entry in value["people"].values():
        assert date.fromisoformat(entry["on"]) == FRIDAY.date()
    assert set(value["hand"]) == {str(user_id(mailing, ALEX)), str(user_id(mailing, SAM))}


def test_someone_only_sent_it_by_hand_has_no_scheduled_record(mailing):
    sender.run_email(mailing.state, by_hand=by_hand(mailing, ALEX))

    assert stored(mailing)["people"] == {}
    with mailing.sessions() as session:
        store = SettingsStore(session, mailing.state.secrets)
        assert sender.last_sent(store) == {user_id(mailing, ALEX): FRIDAY.date().isoformat()}
        assert sender.scheduled_on(store) == {}


def test_removing_a_person_drops_both_of_their_records(mailing):
    sender.run_email(mailing.state)
    sender.run_email(mailing.state, by_hand=by_hand(mailing, ALEX))

    with mailing.sessions() as session:
        sender.forget_person_in_session(session, user_id(mailing, ALEX))
        session.commit()

    value = stored(mailing)
    assert list(value["people"]) == [str(user_id(mailing, SAM))]
    assert not value.get("hand")


def test_sixty_thousand_characters_are_read_at_once():
    text = "a. " * 20_000

    started = time.perf_counter()
    about(text)

    assert time.perf_counter() - started < 0.1


def test_a_description_with_a_link_is_left_out():
    assert about("A heist goes wrong. See more at films.example.com today.") == ""


@pytest.mark.parametrize("mode", ["1", "P"])
def test_a_palette_or_one_bit_picture_is_smoothed_as_it_is_made_smaller(mode):
    stripes = Image.new("L", (2240, 64))
    stripes.putdata([255 * (x % 2) for _ in range(64) for x in range(2240)])
    raw = io.BytesIO()
    stripes.convert(mode).save(raw, format="PNG")

    out = Image.open(io.BytesIO(image.normalize(raw.getvalue()))).convert("L")

    # Dropping every other column leaves it all black or all white.
    assert out.width == 1120
    assert 80 < out.getpixel((500, 30)) < 180


def history_read(mailing, account: int, at: datetime) -> None:
    """Plex last answered for this person's history at ``at``."""
    with mailing.sessions() as session:
        user = user_id(mailing, account)
        session.query(WatchSyncState).filter_by(user_id=user).delete()
        session.add(WatchSyncState(user_id=user, section_key="1", last_incremental_at=at.astimezone(UTC)))
        session.commit()


def quiet_on(mailing, monkeypatch) -> None:
    """Both sent the email a week ago, and Alex has watched nothing since."""
    mailing.set("email.skip_quiet", True)
    sender.run_email(mailing.state)
    mailing.mail.sent.clear()
    monkeypatch.setattr(sender, "local_now", lambda: NEXT_FRIDAY)
    watched(mailing, ALEX, date(2026, 12, 20))
    watched(mailing, SAM, date(2026, 12, 20))
    watched(mailing, SAM, date(2026, 12, 27))
    history_read(mailing, ALEX, NEXT_FRIDAY)
    history_read(mailing, SAM, NEXT_FRIDAY)


def test_someone_who_watched_nothing_since_their_last_email_is_left_out(mailing, monkeypatch):
    quiet_on(mailing, monkeypatch)

    result = sender.run_email(mailing.state)

    assert [m["To"] for m in mailing.mail.sent] == [ADDRESSES[SAM]]
    assert "1 who haven't watched anything since their last email" in result["detail"]


def test_a_watch_copied_from_another_account_counts_on_its_real_day(mailing, monkeypatch):
    quiet_on(mailing, monkeypatch)
    watched(mailing, ALEX, date(2026, 12, 30), really=date(2026, 12, 1))

    sender.run_email(mailing.state)

    assert [m["To"] for m in mailing.mail.sent] == [ADDRESSES[SAM]]


def test_a_watch_on_the_day_of_the_last_email_is_not_quiet(mailing, monkeypatch):
    quiet_on(mailing, monkeypatch)
    watched(mailing, ALEX, FRIDAY.date())

    sender.run_email(mailing.state)

    assert len(mailing.mail.sent) == 2


def test_someone_never_emailed_is_not_left_out(mailing):
    mailing.set("email.skip_quiet", True)
    watched(mailing, ALEX, date(2026, 1, 1))

    sender.run_email(mailing.state)

    assert len(mailing.mail.sent) == 2


def test_someone_who_never_watched_anything_is_quiet_too(mailing, monkeypatch):
    quiet_on(mailing, monkeypatch)
    with mailing.sessions() as session:
        session.query(WatchedTitle).filter_by(user_id=user_id(mailing, ALEX)).delete()
        session.commit()

    sender.run_email(mailing.state)

    assert [m["To"] for m in mailing.mail.sent] == [ADDRESSES[SAM]]


def test_nobody_is_quiet_while_plex_has_not_said_what_they_watched_since(mailing, monkeypatch):
    quiet_on(mailing, monkeypatch)
    history_read(mailing, ALEX, FRIDAY)

    sender.run_email(mailing.state)

    assert len(mailing.mail.sent) == 2


def test_send_now_takes_no_notice_of_who_is_quiet(mailing, monkeypatch):
    quiet_on(mailing, monkeypatch)

    sender.run_email(mailing.state, by_hand=by_hand(mailing, ALEX))

    assert [m["To"] for m in mailing.mail.sent] == [ADDRESSES[ALEX]]
