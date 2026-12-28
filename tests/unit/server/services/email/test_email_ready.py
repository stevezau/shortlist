"""Titles that are ready to watch in the email: whose they are, what is left out, and how each one opens."""

from __future__ import annotations

import smtplib
from datetime import UTC, datetime, timedelta

import pytest

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import TRAILER_SOURCE, HoldFilter, MediaType, RequestConfig, UserRunReport
from shortlist.server.db.models import Collection, MissingPick, PickOffer, PickRow, Run, Server, User, WatchedTitle
from shortlist.server.services.email import sender, transport
from shortlist.server.services.requests import offering
from shortlist.server.services.requests.offering import OFFER_AGAIN_AFTER
from shortlist.server.services.runs.persistence import _persist_shared_row_report, _persist_user_report
from shortlist.server.settings_store import SettingsStore
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, FRIDAY, OWNER, SAM, world

MACHINE = "0123456789abcdef"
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


def film(n: int, **changed) -> TitleRow:
    fields = {"slug": f"held-{n}", "genres": "Crime\nDrama", "year": 1999, "summary": "s", **changed}
    return TitleRow("1", 1000 + n, n, MediaType.MOVIE, f"Held {n}", **fields)


def hold(table: LibraryTable, ids) -> None:
    table.replace_section("1", f"holds {list(ids)}", [film(n) for n in ids])


def deliver(
    box, account: int, titles, *, row: str = "picked", sources=(), shared: bool = False, reason: str = "Because of {}."
) -> None:
    """Record a row as delivered, the way a run does."""
    with box.sessions() as session:
        user = session.query(User).filter_by(plex_account_id=account).one()
        run = Run(trigger="manual", status="ok", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        report = UserRunReport(username=user.username, slug=f"shared_{row}" if shared else user.slug, status="ok")
        report.breakdown = [
            {
                "row_slug": row,
                "library_key": "1",
                "library_title": "Films",
                "rating_key": 9000 + account + len(row),
                "audience": None,
                "picks": [
                    {
                        "tmdb_id": n,
                        "rating_key": 1000 + n,
                        "media_type": "movie",
                        "rank": rank,
                        "title": f"Held {n}",
                        "reason": reason.format(n),
                        "sources": list(sources),
                    }
                    for rank, n in enumerate(titles, 1)
                ],
            }
        ]
        if shared:
            _persist_shared_row_report(session, run.id, report, False)
        else:
            _persist_user_report(session, run.id, user, report, False)
        session.commit()


def person_id(box, account: int) -> int:
    with box.sessions() as session:
        return session.query(User).filter_by(plex_account_id=account).one().id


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
    assert sender.preview(mailing.state, person_id(mailing, SAM)).ready == []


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
    assert "watch.plex.tv" not in page and "@media" not in page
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
    order += ["Tap Open in Plex, then Add to Watchlist.", "alex film 1", "alex film 2"]
    assert [text.index(words) for words in order] == sorted(text.index(words) for words in order)
    assert text.count("Watch on Plex: ") == 3 and text.count("Open in Plex: ") == 2
    assert "not on Den yet" not in text
    # Sam has no row, so theirs is the email with one part.
    assert "Picked for you, and not on Den yet." in body(mailing, SAM)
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
    assert "Tap Request it, then Request on the page that opens. If it asks you to sign in, use your Plex" in text
    assert "then come back and tap Request it again." in text
    assert "Watchlist" not in text


@pytest.mark.parametrize(("request_in", "offered"), [("plex", False), ("overseerr", True)])
def test_what_shortlist_would_hold_can_still_be_asked_for_in_overseerr(mailing, monkeypatch, request_in, offered):
    mailing.set("email.ready_count", 0)
    mailing.set("email.count", 2)
    mailing.set("email.request_in", request_in)
    mailing.set("email.overseerr_url", "https://requests.example.com")
    mailing.set("requests.watchlist_mode", "send_all")
    held = RequestConfig(hold_movies=HoldFilter(genres=frozenset({18})))
    monkeypatch.setattr(mailing.state.run_service, "build_requests_context", lambda: (held, None))
    monkeypatch.setattr(offering, "drop_what_apps_have", lambda _cfg, _tmdb, wanted: wanted)
    monkeypatch.setattr(offering, "hold_reason", lambda *_: "Drama is held")

    sender.run_email(mailing.state)

    assert bool(mailing.mail.sent) is offered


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

    preview = sender.preview(mailing.state, alex)

    assert [t.rating_key for t in preview.ready] == [1003]
    assert [t.title for t in preview.titles] == ["alex film 1", "alex film 2"]
    assert preview.words.intro == "Picked for you. One is ready to play on Den, and two you can request."
    assert preview.words.ask_text == preview.standard_intro
    typed = sender.preview(mailing.state, alex, count=0, ready_count=1, request_in="overseerr")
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
