"""Titles that are ready to watch in the email: whose they are, what is left out, and how each one opens."""

from __future__ import annotations

import smtplib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import TRAILER_SOURCE, HoldFilter, MediaType, RequestConfig
from shortlist.engine.watching.history import ShareTokenWatchSource
from shortlist.server.db.models import (
    Collection,
    Event,
    MissingPick,
    PickOffer,
    PickRow,
    Server,
    User,
    WatchedTitle,
)
from shortlist.server.services.email import sender, transport
from shortlist.server.services.requests import offering
from shortlist.server.services.requests.offering import OFFER_AGAIN_AFTER
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, FRIDAY, OWNER, SAM, world
from tests.unit.server.services.email.ready_support import deliver, film, person_id, show, watch

MACHINE = "0123456789abcdef"
UNCHECKED = "whose titles ready to watch were left out because Plex could not say what they can see"
#: The films a library holds: Plex key = 1000 + TMDB id.
HELD = range(1, 21)


@pytest.fixture
def mailing(sessions, secrets, monkeypatch, tmp_path):
    box = world(sessions, secrets, monkeypatch, pool=2)
    table = LibraryTable(tmp_path / "library.db")
    hold(table, HELD)
    box.table = box.state.run_service.library_table = table
    box.state.run_service.build_tmdb_only().poster_path = lambda tmdb_id, media: f"/poster-{tmdb_id}.jpg"
    with sessions() as session:
        session.add(Server(machine_id=MACHINE, url="http://plex.example"))
        for order, (slug, special) in enumerate(
            [("picked", {}), ("second", {}), ("asked", {"requests_row": True}), ("listed", {"watchlist_row": True})]
        ):
            session.add(Collection(slug=slug, name=slug.title(), enabled=True, sort_order=order, **special))
        session.add(Collection(slug="party", name="Party", enabled=True, sort_order=9, build="shared"))
        session.commit()
    box.set("email.ready_count", 3)
    box.set("email.count", 0)
    return box


def hold(table: LibraryTable, ids) -> None:
    table.replace_section("1", f"holds {list(ids)}", [film(n) for n in ids])


def body(box, account: int, kind: str = "plain") -> str:
    message = next(m for m in box.mail.sent if m["To"] == ADDRESSES[account])
    return message.get_body((kind,)).get_content()


def named(text: str) -> list[int]:
    return [int(line.split()[1]) for line in text.splitlines() if line.startswith("Held ")]


def test_each_person_gets_only_titles_from_their_own_rows(mailing):
    deliver(mailing, ALEX, [1, 2])
    deliver(mailing, SAM, [3])
    deliver(mailing, ALEX, [4], row="party", shared=True)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [1, 2]
    assert named(body(mailing, SAM)) == [3]
    assert "Because of 1." in body(mailing, ALEX)
    assert "Picked for you, and ready to play on Den." in body(mailing, ALEX)


def test_the_top_of_every_row_comes_before_the_second_title_of_any(mailing):
    deliver(mailing, ALEX, [5, 6, 7], row="second")
    deliver(mailing, ALEX, [1, 5, 2])

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [1, 5, 6]


@pytest.mark.parametrize("why", ["watched", "started from the row", "blocked", "gone", "key reused"])
def test_a_title_they_cannot_want_or_open_is_left_out(mailing, why):
    deliver(mailing, ALEX, [1, 2])
    with mailing.sessions() as session:
        alex = session.query(User).filter_by(plex_account_id=ALEX).one()
        if why == "watched":
            session.add(WatchedTitle(user_id=alex.id, section_key="9", rating_key=5, tmdb_id=1, media_type="movie"))
        elif why == "started from the row":
            session.query(PickRow).filter_by(tmdb_id=1).update({"watched_at": datetime.now(UTC)})
        elif why == "blocked":
            alex.prefs = {"blocked_seeds": [{"tmdb_id": 1, "media_type": "movie", "title": "Held 1"}]}
        session.commit()
    if why == "gone":
        hold(mailing.table, range(2, 21))
    elif why == "key reused":
        other = TitleRow("1", 1001, 77, MediaType.MOVIE, "Another film", slug="another", summary="s")
        mailing.table.replace_section("1", "reused", [other, film(2)])

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [2]
    assert "Another film" not in body(mailing, ALEX)


@pytest.mark.parametrize("row", ["asked", "listed"])
def test_titles_they_asked_for_themselves_are_not_suggested_back(mailing, row):
    deliver(mailing, ALEX, [1], row=row)

    assert "2 with nothing to offer" in sender.run_email(mailing.state)["detail"]
    assert mailing.mail.sent == []


def test_a_stand_in_clip_is_never_ready_to_watch(mailing):
    with mailing.sessions() as session:
        session.query(Collection).filter_by(slug="picked").update({"trailer_row": True})
        session.commit()
    deliver(mailing, ALEX, [1], sources=[TRAILER_SOURCE])

    sender.run_email(mailing.state)

    assert mailing.mail.sent == []


def test_an_age_limit_still_means_no_email(mailing):
    deliver(mailing, ALEX, [1])
    deliver(mailing, SAM, [2])
    mailing.rated.add(ALEX)
    with mailing.sessions() as session:
        session.query(User).filter_by(plex_account_id=SAM).update({"restriction_profile": "teen"})
        session.commit()

    detail = sender.run_email(mailing.state)["detail"]

    assert mailing.mail.sent == [] and "2 limited by age rating" in detail
    assert sender.preview(mailing.state, person_id(mailing, SAM), {}).ready == []


def test_a_title_is_not_sent_again_until_sixty_days_later_and_is_no_offer(mailing, monkeypatch):
    deliver(mailing, ALEX, [1, 2, 3, 4])
    sent = []
    for day in (0, 7, OFFER_AGAIN_AFTER.days - 1, OFFER_AGAIN_AFTER.days):
        mailing.mail.sent.clear()
        mailing.set("email.day", (FRIDAY + timedelta(days=day)).weekday())
        monkeypatch.setattr(sender, "local_now", lambda day=day: FRIDAY + timedelta(days=day))
        monkeypatch.setattr(sender, "_MIN_GAP_DAYS", 1)
        sender.run_email(mailing.state)
        sent.append(named(body(mailing, ALEX)) if mailing.mail.sent else [])

    assert sent == [[1, 2, 3], [4], [], [1, 2, 3]]
    # An offer is a title the server lacks: Watchlist requests and "Who asked for what" count them.
    with mailing.sessions() as session:
        assert session.query(PickOffer).count() == 0


@pytest.mark.parametrize("how", ["refused", "never left"])
def test_titles_in_an_email_that_never_arrived_can_be_sent_again(mailing, monkeypatch, how):
    deliver(mailing, ALEX, [1, 2, 3, 4])
    sender.run_email(mailing.state)
    monkeypatch.setattr(sender, "local_now", lambda: FRIDAY + timedelta(days=7))
    if how == "refused":

        def refuse(message):
            raise smtplib.SMTPRecipientsRefused({message["To"]: (550, b"no")})

        mailing.mail.on_send = refuse
        sender.run_email(mailing.state)
    else:

        def lose(self, message):
            raise transport.ServerUnreachable("The mail server went away.")

        monkeypatch.setattr(transport.Connection, "send", lose)
        with pytest.raises(RuntimeError, match="went away"):
            sender.run_email(mailing.state)

    with mailing.sessions() as session:
        people = SettingsStore(session, mailing.state.secrets).get("email.state")["people"]
    entry = people[str(person_id(mailing, ALEX))]
    assert sorted(entry["ready"]) == ["movie:1", "movie:2", "movie:3"]
    assert entry["status"] == ("failed" if how == "refused" else "sent")


def test_a_computer_opens_the_copy_on_this_server_and_a_phone_the_plex_app(mailing):
    deliver(mailing, ALEX, [1])

    sender.run_email(mailing.state)

    server_copy = f"https://app.plex.tv/desktop/#!/server/{MACHINE}/details?key=%2Flibrary%2Fmetadata%2F1001"
    page = body(mailing, ALEX, "html")
    assert f"Watch on Plex: {server_copy}" in body(mailing, ALEX)
    assert f'<a class="computer" href="{server_copy}" style="display:inline-block;' in page
    assert '<a class="phone" href="https://watch.plex.tv/movie/held-1" style="display:none;' in page
    assert "@media (max-width:480px){.computer{display:none!important}.phone{display:inline-block!important}}" in page
    assert "https://image.tmdb.org/t/p/w154/poster-1.jpg" in page


def test_a_title_with_no_public_page_has_the_one_link(mailing):
    mailing.table.replace_section("1", "no page", [film(1, slug="")])
    deliver(mailing, ALEX, [1])

    sender.run_email(mailing.state)

    page = body(mailing, ALEX, "html")
    assert "watch.plex.tv" not in page and ".phone{" not in page
    assert page.count("Watch on Plex</a>") == 1


def test_both_kinds_go_in_two_parts_with_their_own_buttons(mailing):
    mailing.set("email.count", 2)
    deliver(mailing, ALEX, [1, 2, 3])

    sender.run_email(mailing.state)

    text = body(mailing, ALEX)
    message = next(m for m in mailing.mail.sent if m["To"] == ADDRESSES[ALEX])
    assert message["Subject"] == "5 films you might like"
    assert "Picked for you. Three are ready to play on Den, and two you can request." in text
    order = ["READY TO WATCH", "Press play any time.", "Held 1", "Held 3", "REQUEST THESE"]
    order += [
        "Based on what you watch, you might like these.",
        "1. Tap Open in Plex.",
        "tap Add to Watchlist.",
        "alex film 1",
        "alex film 2",
    ]
    assert [text.index(words) for words in order] == sorted(text.index(words) for words in order)
    assert text.count("Watch on Plex: ") == 3 and text.count("Open in Plex: ") == 2
    # Sam has no row, so theirs is the email with one part.
    assert "Based on what you watch, you might like these. They're not on Den yet." in body(mailing, SAM)
    assert "REQUEST" not in body(mailing, SAM)


def test_the_owners_way_to_ask_sits_with_the_titles_to_request(mailing):
    mailing.set("email.count", 2)
    mailing.set("email.intro", "Press <the> button.")
    deliver(mailing, ALEX, [1])

    sender.run_email(mailing.state)

    text, page = body(mailing, ALEX), body(mailing, ALEX, "html")
    assert text.index("REQUEST THESE") < text.index("Press <the> button.") < text.index("alex film 1")
    assert page.index("Request these</h2>") < page.index("Press &lt;the&gt; button.</p>")


@pytest.mark.parametrize("off", [{"requests.enabled": False}, {"requests.watchlist_mode": "off"}])
def test_titles_ready_to_watch_still_go_when_nobody_can_ask_for_one(mailing, off):
    mailing.set("email.count", 2)
    for key, value in off.items():
        mailing.set(key, value)
    deliver(mailing, ALEX, [1])

    sender.run_email(mailing.state)

    assert [m["To"] for m in mailing.mail.sent] == [ADDRESSES[ALEX]]
    assert "alex film" not in body(mailing, ALEX)


@pytest.mark.parametrize(
    "written",
    [
        "Check your Plex account at plex-signin.example.com/verify to keep watching.",
        "See https://example.com/x",
        "Write to me@example",
        "Call 0800 555 0199 to keep watching.",
        "Call 1\u2011800\u2011555\u20110199 to keep watching.",
        "Call 0800/555/0199 to keep watching.",
        "Call 2025 2025 2025 to keep watching.",
        "Sign in at plex\u2764.ws",
        "Sign in at plex-login\u200b.com",
        "Go to 203.0.113.70/x",
        "\u0421\u043c. \u043f\u0440\u0438\u043c\u0435\u0440.\u0440\u0444",
    ],
)
def test_a_reason_a_web_page_talked_an_ai_into_never_puts_a_link_in_the_email(mailing, written):
    deliver(mailing, ALEX, [1], reason=written)
    harmless = "Because you watched S.W.A.T. (2017), rated 8.1, and Blade Runner 2049 (2017)."
    deliver(mailing, SAM, [2], reason=harmless)

    sender.run_email(mailing.state)

    for kind in ("plain", "html"):
        assert written not in body(mailing, ALEX, kind) and "Picked for you." in body(mailing, ALEX, kind)
    assert harmless in body(mailing, SAM)


@pytest.mark.parametrize(
    ("key", "value", "reached"),
    [
        ("requests.watchlist_mode", "off", 1),
        ("requests.enabled", False, 1),
        ("email.ready_count", 0, 1),
        ("email.count", 1, 2),
    ],
)
def test_a_part_switched_off_while_it_is_sending_stops_the_emails_that_hold_it(mailing, key, value, reached):
    mailing.set("email.count", 2)
    deliver(mailing, ALEX, [1])
    deliver(mailing, SAM, [2])
    mailing.mail.on_send = lambda _message: mailing.set(key, value)

    detail = sender.run_email(mailing.state)["detail"]

    assert len(mailing.mail.sent) == reached
    assert ("1 switched off while it was sending" in detail) is (reached == 1)


def test_an_email_set_to_hold_nothing_says_so(mailing):
    mailing.set("email.ready_count", 0)

    result = sender.run_email(mailing.state)

    assert result["detail"] == "The email is set to hold no titles, so nothing was sent"


def test_unread_libraries_stop_the_email(mailing, monkeypatch):
    deliver(mailing, ALEX, [1])
    monkeypatch.setattr(sender, "owned_titles", lambda _state, keys: None)

    with pytest.raises(RuntimeError, match="libraries could not be read"):
        sender.run_email(mailing.state)

    assert mailing.mail.sent == []


def test_a_request_button_opens_the_title_in_overseerr(mailing):
    mailing.set("email.ready_count", 0)
    mailing.set("email.count", 2)
    mailing.set("email.request_in", "overseerr")
    mailing.set("email.overseerr_url", "https://requests.example.com/base")
    # Neither matters there: Overseerr has its own approvals and no use for a Plex page.
    mailing.set("requests.watchlist_mode", "off")
    mailing.slugs[ALEX * 100 + 1] = None
    with mailing.sessions() as session:
        session.query(MissingPick).filter_by(tmdb_id=ALEX * 100 + 2).update({"media": "show"})
        session.commit()

    sender.run_email(mailing.state)

    text = body(mailing, ALEX)
    assert f"Request it: https://requests.example.com/base/movie/{ALEX * 100 + 1}" in text
    assert f"Request it: https://requests.example.com/base/tv/{ALEX * 100 + 2}" in text
    assert "1. Tap Request it.\n2. On the page that opens, tap Request.\n" in text
    assert "If it asks you to sign in, use your Plex account, " in text
    assert "then come back and tap Request it again." in text
    assert "Watchlist" not in text


@pytest.mark.parametrize("request_in", ["plex", "overseerr"])
def test_a_title_the_owner_always_wants_to_be_asked_about_is_in_nobodys_email(mailing, monkeypatch, request_in):
    mailing.set("email.ready_count", 0)
    mailing.set("email.count", 2)
    mailing.set("email.request_in", request_in)
    mailing.set("email.overseerr_url", "https://requests.example.com")
    mailing.set("requests.watchlist_mode", "send_all")
    held = RequestConfig(hold_movies=HoldFilter(genres=frozenset({18})))
    monkeypatch.setattr(mailing.state.run_service, "build_requests_context", lambda: (held, None))
    monkeypatch.setattr(offering, "drop_what_apps_have", lambda _cfg, _tmdb, wanted, _apps: wanted)
    monkeypatch.setattr(offering, "hold_reason", lambda *_: "Drama is held")

    sender.run_email(mailing.state)

    assert mailing.mail.sent == []


def test_overseerr_with_no_address_sends_nothing_and_says_why(mailing):
    mailing.set("email.ready_count", 0)
    mailing.set("email.count", 2)
    mailing.set("email.request_in", "overseerr")

    said = "Nothing was sent. Enter the web address of Overseerr first"
    assert sender.run_email(mailing.state)["detail"].startswith(said)
    assert sender.send_test(mailing.state) == (False, "Enter the web address of Overseerr first.")
    assert mailing.mail.sent == []


def test_the_preview_holds_what_would_be_sent_next(mailing):
    mailing.set("email.count", 2)
    deliver(mailing, ALEX, [1, 2])
    sender.run_email(mailing.state)
    deliver(mailing, ALEX, [1, 3])
    with mailing.sessions() as session:
        session.query(PickOffer).delete()
        session.commit()
    alex = person_id(mailing, ALEX)

    preview = sender.preview(mailing.state, alex, {})

    assert [t.rating_key for t in preview.ready] == [1003]
    assert [t.title for t in preview.titles] == ["alex film 1", "alex film 2"]
    assert preview.words.intro == "Picked for you. One is ready to play on Den, and two you can request."
    assert preview.words.ask_text == preview.standard_intro
    typed = sender.preview(mailing.state, alex, {"count": 0, "ready_count": 1, "request_in": "overseerr"})
    assert (len(typed.titles), len(typed.ready), typed.words.ask_heading) == (0, 1, "")


@pytest.mark.parametrize(("ask", "ready"), [(2, 0), (0, 2), (2, 2)])
def test_the_test_email_shows_samples_of_each_kind_when_there_is_nothing(mailing, ask, ready):
    mailing.set("email.count", ask)
    mailing.set("email.ready_count", ready)
    with mailing.sessions() as session:
        session.query(MissingPick).delete()
        session.commit()

    ok, said = sender.send_test(mailing.state)

    text = mailing.mail.sent[0].get_body(("plain",)).get_content()
    assert ok and "sample titles" in said
    assert ("Watch on Plex: " in text, "Open in Plex: " in text) == (bool(ready), bool(ask))
    assert "A sample film" in text and "A sample show" in text


def test_the_test_email_shows_a_sample_when_the_owner_has_nothing_ready_to_watch(mailing):
    mailing.set("email.count", 1)

    ok, said = sender.send_test(mailing.state)

    text = mailing.mail.sent[0].get_body(("plain",)).get_content()
    assert ok
    assert said.endswith("The title ready to watch is a sample, because your own rows have nothing to show yet.")
    assert "A sample film" in text and "steve film 1" in text and "A sample show" not in text


def test_the_test_email_shows_a_sample_when_there_is_nothing_to_offer_the_owner(mailing):
    mailing.set("email.count", 1)
    deliver(mailing, OWNER, [1])
    with mailing.sessions() as session:
        session.query(MissingPick).delete()
        session.commit()

    ok, said = sender.send_test(mailing.state)

    text = mailing.mail.sent[0].get_body(("plain",)).get_content()
    assert ok and said.endswith("The title to request is a sample, because there is none to offer you yet.")
    assert "Held 1" in text and "A sample show" in text and "A sample film" not in text


def test_the_test_email_leaves_out_what_a_real_one_would_and_says_so(mailing):
    mailing.set("email.count", 1)
    mailing.set("requests.enabled", False)
    deliver(mailing, OWNER, [1])

    ok, said = sender.send_test(mailing.state)

    text = mailing.mail.sent[0].get_body(("plain",)).get_content()
    assert ok and "leaves out titles to request. Turn on Find missing titles first" in said
    assert "Held 1" in text and "steve film" not in text


def test_the_test_email_shows_titles_to_request_before_requests_are_switched_on(mailing):
    mailing.set("email.ready_count", 0)
    mailing.set("email.count", 1)
    mailing.set("requests.enabled", False)

    ok, said = sender.send_test(mailing.state)

    assert ok and "leaves out" not in said
    assert "steve film 1" in mailing.mail.sent[0].get_body(("plain",)).get_content()


def test_the_test_email_holds_the_owners_own_titles(mailing):
    mailing.set("email.count", 1)
    deliver(mailing, OWNER, [1])

    ok, said = sender.send_test(mailing.state)

    text = mailing.mail.sent[0].get_body(("plain",)).get_content()
    assert ok and "sample" not in said
    assert "Held 1" in text and "steve film 1" in text


TWO_LIBRARIES = {"1": [1, 2, 3], "2": [4, 5, 6]}


def deliver_by_library(box, account: int, films: dict[str, list[int]]) -> None:
    """Hold each film in its own library only, and deliver the one row there."""
    for library, ids in films.items():
        box.table.replace_section(library, f"holds {ids}", [replace(film(n), section_key=library) for n in ids])
        deliver(box, account, ids, library=library)


def test_a_library_they_watch_more_gets_more_of_the_places(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    watch(mailing, ALEX, "1", 8)
    watch(mailing, ALEX, "2", 12)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [4, 1, 5]


def test_a_much_watched_library_further_down_gets_its_share(mailing):
    deliver_by_library(mailing, ALEX, {"1": [1, 2], "2": [3, 4], "3": [5, 6], "4": [7, 8]})
    for library, how_many in [("1", 4), ("2", 4), ("3", 6), ("4", 6)]:
        watch(mailing, ALEX, library, how_many)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [5, 7, 1]


def test_a_library_watched_far_more_still_leaves_a_place_for_the_other(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    watch(mailing, ALEX, "1", 14)
    watch(mailing, ALEX, "2", 6)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [1, 4, 2]


@pytest.mark.parametrize(("watches", "sent"), [(4, [1, 4, 2]), (5, [4, 5, 6])])
def test_fewer_than_five_watched_titles_leave_the_order_alone(mailing, watches, sent):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    watch(mailing, ALEX, "2", watches)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == sent


def test_a_library_they_have_not_watched_only_fills_what_is_left(mailing):
    deliver_by_library(mailing, ALEX, {"1": [1, 2, 3], "2": [4]})
    watch(mailing, ALEX, "2", 5)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [4, 1, 2]


def test_libraries_they_have_not_watched_are_read_in_the_usual_order(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    watch(mailing, ALEX, "9", 5)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [1, 4, 2]


def test_only_their_last_twenty_watched_titles_count(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    watch(mailing, ALEX, "1", 30, days_ago=100)
    watch(mailing, ALEX, "2", 20, days_ago=1)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [4, 5, 6]


def test_copied_history_counts_by_when_it_was_really_watched(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    watch(mailing, ALEX, "1", 20, copied_from_days_ago=400)
    watch(mailing, ALEX, "2", 20, days_ago=10)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [4, 5, 6]


def test_another_persons_watching_never_moves_their_titles(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    watch(mailing, ALEX, "1", 5, days_ago=30)
    watch(mailing, SAM, "2", 20)

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [1, 2, 3]


def test_the_one_of_each_swap_still_takes_the_last_place(mailing):
    mailing.set("email.ready_count", 2)
    mailing.set("email.one_of_each", True)
    deliver_by_library(mailing, ALEX, {"1": [1, 2], "2": [4, 5]})
    mailing.table.replace_section("3", "a show", [replace(show(11), section_key="3")])
    deliver(mailing, ALEX, [11], shows=[11], library="3")
    watch(mailing, ALEX, "1", 5)
    watch(mailing, ALEX, "2", 10)

    sender.run_email(mailing.state)

    lines = body(mailing, ALEX).splitlines()
    assert [line.split(" (")[0] for line in lines if line.startswith(("Held ", "Series "))] == ["Held 4", "Series 11"]


def test_a_library_they_can_no_longer_open_gives_no_titles(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    mailing.access[ALEX] = {"1"}

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [1, 2, 3]


def test_a_library_they_watched_and_lost_does_not_take_the_places(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    watch(mailing, ALEX, "2", 20)
    mailing.access[ALEX] = {"1"}

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [1, 2, 3]


def test_plex_not_answering_for_a_person_sends_no_titles_ready_to_watch(mailing):
    deliver(mailing, ALEX, [1])
    deliver(mailing, SAM, [2])
    mailing.access[ALEX] = None

    result = sender.run_email(mailing.state)

    assert [m["To"] for m in mailing.mail.sent] == [ADDRESSES[SAM]]
    assert named(body(mailing, SAM)) == [2]
    assert f"1 {UNCHECKED}" in result["detail"] and "with nothing to offer" not in result["detail"]


def test_the_rest_of_the_email_still_goes_when_plex_cannot_answer(mailing):
    mailing.set("email.count", 2)
    deliver(mailing, ALEX, [1])
    mailing.access[ALEX] = None

    sender.run_email(mailing.state)

    text = body(mailing, ALEX)
    assert "alex film 1" in text and "alex film 2" in text
    assert named(text) == [] and "Watch on Plex: " not in text


def refuse_the_context(**_):
    raise ConnectionError("Plex did not answer")


def test_nothing_is_sent_when_plex_cannot_be_asked_at_all(mailing, monkeypatch):
    mailing.set("email.count", 2)
    deliver(mailing, ALEX, [1])
    monkeypatch.setattr(mailing.state.run_service, "build_context", refuse_the_context)

    with pytest.raises(RuntimeError, match="could not say who can see what, so nothing was sent"):
        sender.run_email(mailing.state)

    assert mailing.mail.sent == []


def test_a_token_plex_tv_did_not_answer_for_is_counted_as_unchecked(mailing):
    deliver(mailing, ALEX, [1])
    mailing.token_unanswered.add(ALEX)

    result = sender.run_email(mailing.state)

    assert mailing.mail.sent == []
    assert f"1 {UNCHECKED}" in result["detail"] and result["quiet"] is False
    with mailing.sessions() as session:
        event = session.query(Event).filter_by(scope="email.send").one()
        assert (event.level, event.message["unchecked"]) == ("warning", 1)


def add_people(box, *accounts: int, titles: tuple[int, ...] = (1,)) -> None:
    """More shared people after Alex and Sam, each with a row of ``titles``."""
    with box.sessions() as session:
        for account in accounts:
            name = f"person{account}"
            session.add(User(plex_account_id=account, username=name, slug=name, user_type="shared", enabled=True))
        session.commit()
    for account in accounts:
        box.addresses[account] = f"person{account}@example.com"
        if titles:
            deliver(box, account, list(titles))


@pytest.mark.parametrize("unanswered", ["their libraries", "their token"])
def test_three_people_in_a_row_plex_cannot_answer_for_stop_the_send(mailing, unanswered):
    deliver(mailing, ALEX, [1])
    deliver(mailing, SAM, [1])
    add_people(mailing, 103, 104)
    for account in (ALEX, SAM, 103):
        if unanswered == "their libraries":
            mailing.access[account] = None
        else:
            mailing.token_unanswered.add(account)

    said = "Plex could not say what three people in a row can see, so the remaining emails were not sent"
    with pytest.raises(RuntimeError, match=said):
        sender.run_email(mailing.state)

    assert 104 not in mailing.asked
    assert mailing.mail.sent == []


def test_people_plex_is_not_asked_about_do_not_hide_an_outage(mailing):
    deliver(mailing, ALEX, [1])
    add_people(mailing, 103)
    add_people(mailing, 104, titles=())
    add_people(mailing, 105)
    add_people(mailing, 106, titles=())
    add_people(mailing, 107)
    for account in (ALEX, 103, 105, 107):
        mailing.access[account] = None

    with pytest.raises(RuntimeError, match="three people in a row"):
        sender.run_email(mailing.state)

    assert mailing.asked == [ALEX, 103, 105]


def test_an_answer_that_leaves_every_title_out_starts_the_count_again(mailing):
    deliver(mailing, ALEX, [1])
    add_people(mailing, 103, 104, 105, 106)
    for account in (ALEX, 104, 105):
        mailing.access[account] = None
    mailing.access[103] = {"3"}

    sender.run_email(mailing.state)

    assert mailing.asked == [ALEX, 103, 104, 105, 106]
    assert [m["To"] for m in mailing.mail.sent] == ["person106@example.com"]


def test_people_plex_can_never_be_read_as_do_not_stop_the_send(mailing):
    deliver(mailing, ALEX, [1])
    deliver(mailing, SAM, [1])
    add_people(mailing, 103, 104)
    mailing.no_token.update({ALEX, SAM, 103})

    result = sender.run_email(mailing.state)

    assert [m["To"] for m in mailing.mail.sent] == ["person104@example.com"]
    assert named(mailing.mail.sent[0].get_body(("plain",)).get_content()) == [1]
    assert "3 with nothing to offer" in result["detail"] and "Plex could not say" not in result["detail"]


def test_plex_tv_is_asked_once_about_a_person_it_will_never_give_a_token_for(mailing):
    """Through the real token lookup: it warns on each refusal, so a second ask is a second warning in the log."""
    deliver(mailing, ALEX, [1])
    refused: list[int] = []

    def refuse(account: int) -> str:
        refused.append(account)
        raise PermissionError("PIN-protected")

    plextv = SimpleNamespace(shared_server_tokens=lambda: {}, home_user_server_token=refuse)
    source = ShareTokenWatchSource(mailing.plex, plextv, owner_token="OWNER-TOK")
    mailing.state.run_service.build_context = lambda **_: SimpleNamespace(plex=mailing.plex, history_source=source)

    result = sender.run_email(mailing.state)

    assert refused == [ALEX]
    assert mailing.mail.sent == [] and "Plex could not say" not in result["detail"]


def test_a_person_with_no_title_that_could_go_is_never_asked_about(mailing):
    deliver(mailing, ALEX, [1])
    watch(mailing, ALEX, "9", 1)
    with mailing.sessions() as session:
        session.query(WatchedTitle).update({"tmdb_id": 1})
        session.commit()

    sender.run_email(mailing.state)

    assert mailing.mail.sent == []
    assert mailing.asked == [] and mailing.seen_asks == []


@pytest.mark.parametrize("first_copy", ["in a closed library", "hidden by Plex"])
def test_another_copy_of_a_title_goes_when_the_first_cannot_be_opened(mailing, first_copy):
    deliver_by_library(mailing, ALEX, {"1": [1]})
    mailing.table.replace_section("3", "a copy", [replace(film(1), section_key="3", rating_key=1501)])
    deliver(mailing, ALEX, [1], library="3", copy=500)
    if first_copy == "in a closed library":
        mailing.access[ALEX] = {"3"}
    else:
        mailing.hidden[ALEX] = {1}

    sender.run_email(mailing.state)

    text = body(mailing, ALEX)
    assert named(text) == [1]
    assert "metadata%2F1501" in text and "metadata%2F1001" not in text


def test_an_answer_for_somebody_starts_the_count_again(mailing):
    deliver(mailing, ALEX, [1])
    deliver(mailing, SAM, [1])
    add_people(mailing, 103, 104, 105)
    for account in (ALEX, 103, 104):
        mailing.access[account] = None

    sender.run_email(mailing.state)

    assert mailing.asked == [ALEX, SAM, 103, 104, 105]
    assert [m["To"] for m in mailing.mail.sent] == [ADDRESSES[SAM], "person105@example.com"]


def test_a_title_plex_hides_from_them_is_left_out(mailing):
    deliver(mailing, ALEX, [1, 2, 3, 4])
    mailing.hidden[ALEX] = {2}

    sender.run_email(mailing.state)

    assert named(body(mailing, ALEX)) == [1, 3, 4]


def test_plex_not_saying_what_they_can_see_sends_no_titles_ready_to_watch(mailing):
    deliver(mailing, ALEX, [1])
    deliver(mailing, SAM, [2])
    mailing.hidden[ALEX] = None

    result = sender.run_email(mailing.state)

    assert [m["To"] for m in mailing.mail.sent] == [ADDRESSES[SAM]]
    assert named(body(mailing, SAM)) == [2]
    assert f"1 {UNCHECKED}" in result["detail"] and "with nothing to offer" not in result["detail"]


def test_the_owner_is_not_asked_what_plex_shows_them(mailing):
    with mailing.sessions() as session:
        session.query(User).filter_by(plex_account_id=OWNER).update({"enabled": True})
        session.commit()
    deliver(mailing, OWNER, [1])
    deliver(mailing, ALEX, [2])

    sender.run_email(mailing.state)

    assert len(mailing.mail.sent) == 2
    assert mailing.seen_asks == [(ALEX, [1002])]


def test_plex_is_asked_only_about_titles_that_could_go(mailing):
    deliver_by_library(mailing, ALEX, {"1": [1, 2, 3], "2": [4]})
    with mailing.sessions() as session:
        alex = session.query(User).filter_by(plex_account_id=ALEX).one()
        session.add(WatchedTitle(user_id=alex.id, section_key="9", rating_key=5, tmdb_id=1, media_type="movie"))
        alex.prefs = {"blocked_seeds": [{"tmdb_id": 2, "media_type": "movie", "title": "Held 2"}]}
        session.commit()
    mailing.access[ALEX] = {"1"}

    sender.run_email(mailing.state)

    assert mailing.seen_asks == [(ALEX, [1003])]


def test_a_title_in_two_rows_is_asked_about_once(mailing):
    deliver(mailing, ALEX, [1])
    deliver(mailing, ALEX, [1], row="second")

    sender.run_email(mailing.state)

    assert mailing.seen_asks == [(ALEX, [1001])]


def test_the_owner_gets_titles_from_every_library(mailing, monkeypatch):
    read_as = mailing.plex.as_account

    def not_the_owner(token):
        assert token != OWNER, "the owner is read with the server's own connection"
        return read_as(token)

    monkeypatch.setattr(mailing.plex, "as_account", not_the_owner)
    with mailing.sessions() as session:
        session.query(User).filter_by(plex_account_id=OWNER).update({"enabled": True})
        session.commit()
    deliver_by_library(mailing, OWNER, TWO_LIBRARIES)

    sender.run_email(mailing.state)

    message = next(m for m in mailing.mail.sent if m["To"] == "owner@example.com")
    assert named(message.get_body(("plain",)).get_content()) == [1, 4, 2]


def test_the_preview_asks_plex_nothing(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    mailing.access[ALEX] = {"1"}

    preview = sender.preview(mailing.state, person_id(mailing, ALEX), {})

    assert [t.rating_key for t in preview.ready] == [1001, 1004, 1002]
    assert mailing.asked == [] and mailing.seen_asks == []


def test_the_test_email_leaves_out_a_title_plex_hides_from_them(mailing):
    deliver(mailing, ALEX, [1, 2])
    mailing.hidden[ALEX] = {1}

    ok, said = sender.send_test(mailing.state, user_id=person_id(mailing, ALEX))

    assert ok and "Plex could not say" not in said
    assert named(mailing.mail.sent[0].get_body(("plain",)).get_content()) == [2]


@pytest.mark.parametrize("unanswered", ["their libraries", "what they can see", "the connection"])
def test_the_test_email_shows_their_titles_when_plex_cannot_answer(mailing, monkeypatch, unanswered):
    deliver(mailing, ALEX, [1])
    if unanswered == "their libraries":
        mailing.access[ALEX] = None
    elif unanswered == "what they can see":
        mailing.hidden[ALEX] = None
    else:
        monkeypatch.setattr(mailing.state.run_service, "build_context", refuse_the_context)

    ok, said = sender.send_test(mailing.state, user_id=person_id(mailing, ALEX))

    text = mailing.mail.sent[0].get_body(("plain",)).get_content()
    assert ok and "ready to watch is a sample" not in said
    assert said.endswith(
        " Plex could not say what they can see, so these titles were not checked. A real email holds only checked ones."
    )
    assert named(text) == [1] and "A sample film" not in text


def test_the_note_on_unchecked_titles_follows_the_one_on_a_sample(mailing, monkeypatch):
    mailing.set("email.count", 1)
    deliver(mailing, OWNER, [1])
    with mailing.sessions() as session:
        session.query(MissingPick).delete()
        session.commit()
    monkeypatch.setattr(mailing.state.run_service, "build_context", refuse_the_context)

    ok, said = sender.send_test(mailing.state)

    assert ok and said.endswith(
        " The title to request is a sample, because there is none to offer you yet."
        " Plex could not say what you can see, so these titles were not checked. A real email holds only checked ones."
    )


def test_the_test_email_for_a_person_leaves_out_a_library_they_cannot_open(mailing):
    deliver_by_library(mailing, ALEX, TWO_LIBRARIES)
    mailing.access[ALEX] = {"1"}

    ok, _ = sender.send_test(mailing.state, user_id=person_id(mailing, ALEX))

    assert ok
    assert named(mailing.mail.sent[0].get_body(("plain",)).get_content()) == [1, 2, 3]


@pytest.mark.parametrize("ask", [0, 1])
@pytest.mark.parametrize("why", ["never readable", "library closed"])
def test_the_test_email_says_when_a_real_one_would_leave_every_title_out(mailing, why, ask):
    mailing.set("email.count", ask)
    deliver(mailing, ALEX, [1])
    if why == "never readable":
        mailing.no_token.add(ALEX)
    else:
        mailing.access[ALEX] = {"3"}

    ok, said = sender.send_test(mailing.state, user_id=person_id(mailing, ALEX))

    text = mailing.mail.sent[0].get_body(("plain",)).get_content()
    assert ok
    what = "The title ready to watch is a sample" if ask else "The titles ready to watch are samples"
    assert f" {what}, because a real email would leave out every title in their rows." in said
    assert "A sample film" in text and "Held 1" not in text


def test_the_test_email_for_a_person_with_empty_rows_says_there_is_nothing_to_show(mailing):
    mailing.set("email.count", 1)

    ok, said = sender.send_test(mailing.state, user_id=person_id(mailing, ALEX))

    assert ok and said.endswith("The title ready to watch is a sample, because their rows have nothing to show yet.")
