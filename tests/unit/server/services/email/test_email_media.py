"""Films, shows or both in the email, and one of each in a part that would otherwise hold one kind."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.server.db.models import Collection, MissingPick, PickOffer, Server, User, WatchedTitle
from shortlist.server.services.email import mix, sender
from shortlist.server.services.email.message import STYLES, Design, MailTitle, build_message, contrast, words_for
from shortlist.server.settings_store import EMAIL_STATE_KEY, SettingsStore
from tests.unit.server.services.email.email_support import ADDRESSES, ALEX, FRIDAY, world
from tests.unit.server.services.email.ready_support import deliver, film, person_id

FILM, SHOW = "movie", "show"


def top(ranked: str, count: int, *, mixed: bool = True, unusable: str = "") -> str:
    """``ranked`` is one letter per title, best first: F a film, S a show, lower case for one that cannot be sent."""
    chosen = mix.top(
        list(enumerate(ranked)),
        count,
        kind=lambda title: title[1].upper(),
        usable=lambda title: None if title[1].islower() else title,
        mix=mixed,
    )
    return "".join(f"{kind}{at}" for at, kind in chosen)


class TestOneOfEach:
    @pytest.mark.parametrize(
        ("ranked", "count", "chosen"),
        [
            # Only films, or only shows: the ranking decides.
            ("FFFF", 1, "F0"),
            ("FFFF", 2, "F0F1"),
            ("FFFF", 3, "F0F1F2"),
            ("SSSS", 1, "S0"),
            ("SSSS", 2, "S0S1"),
            ("SSSS", 3, "S0S1S2"),
            # The other kind is ranked last: it takes the last place of a part of two or more.
            ("FFFFS", 1, "F0"),
            ("FFFFS", 2, "F0S4"),
            ("FFFFS", 3, "F0F1S4"),
            ("SSSSF", 1, "S0"),
            ("SSSSF", 2, "S0F4"),
            ("SSSSF", 3, "S0S1F4"),
            # Already mixed: nothing moves.
            ("FSFF", 2, "F0S1"),
            ("FFSF", 3, "F0F1S2"),
            ("SFSS", 3, "S0F1S2"),
            # The best of the other kind, not the last of it.
            ("FFFSFS", 3, "F0F1S3"),
            # Fewer than the part holds: every one of them, in order.
            ("FF", 3, "F0F1"),
            ("", 3, ""),
        ],
    )
    def test_a_part_of_two_or_more_gives_its_last_place_to_the_best_of_the_other_kind(self, ranked, count, chosen):
        assert top(ranked, count) == chosen

    @pytest.mark.parametrize(("ranked", "count"), [("FFFFS", 2), ("SSSSF", 3), ("FSFF", 2)])
    def test_without_the_rule_the_ranking_alone_decides(self, ranked, count):
        assert top(ranked, count, mixed=False) == "".join(f"{kind}{at}" for at, kind in enumerate(ranked[:count]))

    def test_a_title_that_cannot_be_sent_is_never_chosen_or_swapped_in(self):
        assert top("FfFFsS", 3) == "F0F2S5"
        assert top("FFFs", 2) == "F0F1"

    def test_no_more_titles_are_checked_than_it_takes(self):
        checked: list[int] = []

        def usable(title):
            checked.append(title[0])
            return title

        mix.top(list(enumerate("FFFFSFFS")), 2, kind=lambda title: title[1], usable=usable, mix=True)

        assert checked == [0, 1, 4]


def add_shows(box, account: int, count: int, *, score: float = 0.5) -> None:
    """Shows in a person's pool, ranked under every film `world` gave them unless ``score`` says otherwise."""
    with box.sessions() as session:
        user = session.query(User).filter_by(plex_account_id=account).one()
        for n in range(1, count + 1):
            session.add(
                MissingPick(
                    user_id=user.id,
                    tmdb_id=account * 100 + 50 + n,
                    media=SHOW,
                    title=f"{user.username} show {n}",
                    year=2023,
                    votes=900,
                    score=score - n / 100,
                    seed_title="Dark",
                )
            )
        session.commit()


def asked(box, account: int = ALEX) -> list[str]:
    """The titles to request in the email one person was sent, in order."""
    message = next(m for m in box.mail.sent if m["To"] == ADDRESSES[account])
    text = message.get_body(("plain",)).get_content()
    return [line.split(" (")[0] for line in text.splitlines() if line.startswith(("alex ", "sam "))]


def offered(box, account: int = ALEX) -> list[tuple[str, str]]:
    with box.sessions() as session:
        rows = session.query(PickOffer).join(User).filter(User.plex_account_id == account).order_by(PickOffer.id)
        return [(row.media, row.title) for row in rows]


class TestTitlesToRequest:
    @pytest.fixture
    def mailing(self, sessions, secrets, monkeypatch):
        box = world(sessions, secrets, monkeypatch, pool=4)
        add_shows(box, ALEX, 2)
        box.set("email.one_of_each", True)
        return box

    @pytest.mark.parametrize(
        ("media", "count", "sent"),
        [
            ("both", 1, ["alex film 1"]),
            ("both", 2, ["alex film 1", "alex show 1"]),
            ("both", 3, ["alex film 1", "alex film 2", "alex show 1"]),
            ("movie", 1, ["alex film 1"]),
            ("movie", 3, ["alex film 1", "alex film 2", "alex film 3"]),
            ("show", 1, ["alex show 1"]),
            ("show", 2, ["alex show 1", "alex show 2"]),
            # Two shows are all they have: the email is not filled up with films.
            ("show", 3, ["alex show 1", "alex show 2"]),
        ],
    )
    def test_the_email_holds_the_kinds_chosen_and_only_what_is_sent_is_recorded(self, mailing, media, count, sent):
        mailing.set("email.media", media)
        mailing.set("email.count", count)

        sender.run_email(mailing.state)

        assert asked(mailing) == sent
        assert [title for _, title in offered(mailing)] == sent
        assert {kind for kind, _ in offered(mailing)} <= ({FILM, SHOW} if media == "both" else {media})

    @pytest.mark.parametrize(("count", "sent"), [(1, ["sam film 1"]), (3, ["sam film 1", "sam film 2", "sam film 3"])])
    def test_someone_with_only_films_gets_the_top_of_them(self, mailing, count, sent):
        mailing.set("email.count", count)

        sender.run_email(mailing.state)

        assert asked(mailing, account=102) == sent

    def test_without_one_of_each_the_ranking_alone_decides(self, mailing):
        mailing.set("email.one_of_each", False)
        mailing.set("email.count", 2)

        sender.run_email(mailing.state)

        assert asked(mailing) == ["alex film 1", "alex film 2"]

    def test_someone_with_none_of_the_kind_chosen_gets_no_email(self, mailing):
        mailing.set("email.media", "show")

        result = sender.run_email(mailing.state)

        assert result["detail"] == "Sent 1 email, 1 with nothing to offer"
        assert [m["To"] for m in mailing.mail.sent] == [ADDRESSES[ALEX]]
        assert offered(mailing, account=102) == []

    def test_a_show_ranked_first_stays_first_and_a_film_takes_the_last_place(self, mailing):
        add_shows(mailing, 102, 3, score=99)
        mailing.set("email.count", 3)

        sender.run_email(mailing.state)

        assert asked(mailing, account=102) == ["sam show 1", "sam show 2", "sam film 1"]

    def test_a_title_with_no_plex_page_is_never_the_one_swapped_in(self, mailing):
        mailing.slugs[ALEX * 100 + 51] = None
        mailing.set("email.count", 2)

        sender.run_email(mailing.state)

        assert asked(mailing) == ["alex film 1", "alex show 2"]
        assert ("show", "alex show 1") not in offered(mailing)

    def test_a_show_emailed_lately_is_never_swapped_back_in(self, mailing):
        mailing.set("email.count", 2)
        with mailing.sessions() as session:
            alex = session.query(User).filter_by(plex_account_id=ALEX).one()
            for n in (1, 2):
                session.add(
                    PickOffer(user_id=alex.id, tmdb_id=ALEX * 100 + 50 + n, media=SHOW, title="x", channel="email")
                )
            session.commit()

        sender.run_email(mailing.state)

        assert asked(mailing) == ["alex film 1", "alex film 2"]


class _Ai:
    """An AI that picks the films it was shown, best first, and words them."""

    can_complete = True

    def __init__(self):
        self.asked: list[dict] = []

    def complete(self, system, user, *, max_tokens=None):
        asked = json.loads(user)
        self.asked.append(asked)
        films = [t["id"] for t in asked["titles"] if t["id"].startswith("movie:")]
        return json.dumps([{"id": identity, "reason": "The AI liked this one."} for identity in films[: asked["pick"]]])


class TestTitlesToRequestWithAnAi:
    @pytest.fixture
    def mailing(self, sessions, secrets, monkeypatch):
        box = world(sessions, secrets, monkeypatch, pool=8)
        add_shows(box, ALEX, 2)
        box.ai = _Ai()
        box.set("email.one_of_each", True)
        monkeypatch.setattr(sender, "_curator", lambda state: box.ai)
        return box

    def reasons(self, box) -> list[str]:
        text = next(m for m in box.mail.sent if m["To"] == ADDRESSES[ALEX]).get_body(("plain",)).get_content()
        return [line for line in text.splitlines() if line.startswith(("The AI", "Because", "Picked from"))]

    @pytest.mark.parametrize(
        ("count", "sent"),
        [
            (1, ["alex film 1"]),
            (2, ["alex film 1", "alex show 1"]),
            (3, ["alex film 1", "alex film 2", "alex show 1"]),
        ],
    )
    def test_its_choice_gives_its_last_place_to_a_show_it_was_shown_without_being_asked_again(
        self, mailing, count, sent
    ):
        mailing.set("email.count", count)

        sender.run_email(mailing.state)

        assert asked(mailing) == sent
        assert [title for _, title in offered(mailing)] == sent
        mine = [a for a in mailing.ai.asked if any(t["title"].startswith("alex") for t in a["titles"])]
        assert len(mine) == 1
        # It words as many as before: the email's count and the spares for a missing Plex page.
        assert mine[0]["pick"] == count + sender._SPARE
        swapped = ["Because you watched Dark"] if count > 1 else []
        assert self.reasons(mailing) == ["The AI liked this one."] * (count - len(swapped)) + swapped

    @pytest.mark.parametrize(
        ("media", "kinds"), [("movie", {"movie"}), ("show", {"show"}), ("both", {"movie", "show"})]
    )
    def test_it_is_told_only_of_the_kinds_the_email_holds(self, mailing, media, kinds):
        mailing.set("email.media", media)

        sender.run_email(mailing.state)

        mine = next(a for a in mailing.ai.asked if any(t["title"].startswith("alex") for t in a["titles"]))
        assert {t["id"].split(":")[0] for t in mine["titles"]} == kinds


def show(n: int) -> TitleRow:
    return TitleRow("2", 2000 + n, n, MediaType.SHOW, f"Series {n}", slug=f"series-{n}", genres="Drama", year=2020)


class TestTitlesReadyToWatch:
    FILMS, SHOWS = range(1, 6), range(11, 14)

    @pytest.fixture
    def mailing(self, sessions, secrets, monkeypatch, tmp_path):
        box = world(sessions, secrets, monkeypatch, pool=0)
        table = LibraryTable(tmp_path / "library.db")
        table.replace_section("1", "films", [film(n) for n in self.FILMS])
        table.replace_section("2", "shows", [show(n) for n in self.SHOWS])
        box.state.run_service.library_table = table
        box.state.run_service.build_tmdb_only().poster_path = lambda tmdb_id, media: ""
        with sessions() as session:
            session.add(Server(machine_id="0123456789abcdef", url="http://plex.example"))
            session.add(Collection(slug="picked", name="Picked", enabled=True, sort_order=0))
            session.commit()
        box.set("email.count", 0)
        box.set("email.one_of_each", True)
        return box

    def ready(self, box) -> list[str]:
        text = next(m for m in box.mail.sent if m["To"] == ADDRESSES[ALEX]).get_body(("plain",)).get_content()
        return [line.split(" (")[0] for line in text.splitlines() if line.startswith(("Held ", "Series "))]

    def kept(self, box) -> set[str]:
        """What is on record as sent to Alex, so that it is not sent again soon."""
        with box.sessions() as session:
            people = SettingsStore(session, box.state.secrets).get(EMAIL_STATE_KEY)["people"]
        return set(people[str(person_id(box, ALEX))]["ready"])

    @pytest.mark.parametrize(
        ("row", "media", "count", "sent"),
        [
            # Only films in their rows.
            ([1, 2, 3, 4], "both", 1, ["Held 1"]),
            ([1, 2, 3, 4], "both", 2, ["Held 1", "Held 2"]),
            ([1, 2, 3, 4], "both", 3, ["Held 1", "Held 2", "Held 3"]),
            # Only shows.
            ([11, 12, 13], "both", 1, ["Series 11"]),
            ([11, 12, 13], "both", 2, ["Series 11", "Series 12"]),
            ([11, 12, 13], "both", 3, ["Series 11", "Series 12", "Series 13"]),
            # Films, and a show ranked last.
            ([1, 2, 3, 4, 11], "both", 1, ["Held 1"]),
            ([1, 2, 3, 4, 11], "both", 2, ["Held 1", "Series 11"]),
            ([1, 2, 3, 4, 11], "both", 3, ["Held 1", "Held 2", "Series 11"]),
            # Shows, and a film ranked last.
            ([11, 12, 13, 1], "both", 2, ["Series 11", "Held 1"]),
            ([11, 12, 13, 1], "both", 3, ["Series 11", "Series 12", "Held 1"]),
            # One kind only: filled up from further down, never from the other kind.
            ([1, 11, 2, 12, 3], "movie", 3, ["Held 1", "Held 2", "Held 3"]),
            ([1, 11, 2, 12, 3], "show", 3, ["Series 11", "Series 12"]),
            ([1, 11, 2, 12, 3], "show", 1, ["Series 11"]),
        ],
    )
    def test_the_email_holds_the_kinds_chosen_and_one_of_each_when_they_have_both(
        self, mailing, row, media, count, sent
    ):
        deliver(mailing, ALEX, row, shows=self.SHOWS)
        mailing.set("email.media", media)
        mailing.set("email.ready_count", count)

        sender.run_email(mailing.state)

        assert self.ready(mailing) == sent
        assert len(self.kept(mailing)) == len(sent)

    def test_without_one_of_each_the_top_of_their_rows_is_sent(self, mailing):
        deliver(mailing, ALEX, [1, 2, 3, 11], shows=self.SHOWS)
        mailing.set("email.one_of_each", False)
        mailing.set("email.ready_count", 2)

        sender.run_email(mailing.state)

        assert self.ready(mailing) == ["Held 1", "Held 2"]

    def test_a_show_they_watched_is_never_the_one_swapped_in(self, mailing):
        deliver(mailing, ALEX, [1, 2, 3, 11, 12], shows=self.SHOWS)
        mailing.set("email.ready_count", 2)
        with mailing.sessions() as session:
            watched = {"media_type": SHOW, "tmdb_id": 11, "title": "Series 11", "section_key": "2", "rating_key": 2011}
            session.add(WatchedTitle(user_id=person_id(mailing, ALEX), **watched))
            session.commit()

        sender.run_email(mailing.state)

        assert self.ready(mailing) == ["Held 1", "Series 12"]

    def test_a_show_emailed_lately_is_not_swapped_in_again(self, mailing, monkeypatch):
        deliver(mailing, ALEX, [1, 2, 3, 11], shows=self.SHOWS)
        mailing.set("email.ready_count", 2)
        sender.run_email(mailing.state)
        assert self.ready(mailing) == ["Held 1", "Series 11"]
        mailing.mail.sent.clear()
        monkeypatch.setattr(sender, "local_now", lambda: FRIDAY + timedelta(days=7))

        sender.run_email(mailing.state)

        assert self.ready(mailing) == ["Held 2", "Held 3"]

    @pytest.mark.parametrize(
        ("media", "ready", "titles"),
        [
            ("both", ["Held 1", "Series 11"], ["alex film 1", "alex show 1"]),
            ("movie", ["Held 1", "Held 2"], ["alex film 1", "alex film 2"]),
            ("show", ["Series 11"], ["alex show 1"]),
        ],
    )
    def test_the_preview_and_the_test_email_follow_the_same_rule(self, mailing, media, ready, titles):
        with mailing.sessions() as session:
            owner = session.query(User).filter_by(user_type="owner").one()
            owner.email_address, account = "owner@example.com", owner.plex_account_id
            for person in (owner, session.query(User).filter_by(plex_account_id=ALEX).one()):
                for n in (1, 2, 3):
                    kind, name = (SHOW, "show 1") if n == 3 else (FILM, f"film {n}")
                    session.add(
                        MissingPick(
                            user_id=person.id,
                            tmdb_id=900 + n,
                            media=kind,
                            title=f"alex {name}",
                            votes=900,
                            score=float(10 - n),
                        )
                    )
            session.commit()
        for who in (ALEX, account):
            deliver(mailing, who, [1, 2, 3, 11], shows=self.SHOWS)
        mailing.set("email.count", 2)
        mailing.set("email.ready_count", 2)

        preview = sender.preview(mailing.state, person_id(mailing, ALEX), {"media": media, "one_of_each": True})
        mailing.set("email.media", media)
        ok, _ = sender.send_test(mailing.state)

        assert ([t.title for t in preview.ready], [t.title for t in preview.titles]) == (ready, titles)
        text = mailing.mail.sent[0].get_body(("plain",)).get_content()
        assert (
            ok and [line.split(" (")[0] for line in text.splitlines() if line.startswith(("Held", "Series"))] == ready
        )
        assert [line for line in text.splitlines() if line.startswith("alex ")] == titles
        assert offered(mailing, account) == []


class TestSampleTitles:
    @pytest.mark.parametrize(
        ("media", "kinds"), [("both", {"movie", "show"}), ("movie", {"movie"}), ("show", {"show"})]
    )
    @pytest.mark.parametrize(("asks", "ready"), [(2, 0), (0, 2), (2, 2)])
    def test_a_sample_is_never_of_a_kind_the_email_does_not_hold(self, media, kinds, asks, ready):
        titles, held = sender._samples(asks, ready, media)

        assert {title.media for title in [*titles, *held]} == kinds
        assert (bool(titles), bool(held)) == (bool(asks), bool(ready))
        assert len({title.title for title in [*titles, *held]}) == 2

    def test_a_preview_with_nothing_to_offer_shows_samples_of_the_kind_chosen(self, sessions, secrets, monkeypatch):
        box = world(sessions, secrets, monkeypatch, pool=0)
        box.state.run_service.library_table = SimpleNamespace(by_tmdb=lambda media, ids: [], get=lambda keys: [])

        html = sender.preview(box.state, person_id(box, ALEX), {"media": "movie"}).html

        assert "A sample film" in html and "Another sample film" in html and "sample show" not in html


class TestLabelsForMoviesAndShows:
    FILM = MailTitle("Heat", 1995, "movie", "Why.", url="https://example.com/1", genres=("Crime", "Drama"))
    SHOW = MailTitle("Dark", 2017, "show", "Why.", url="https://example.com/2")

    def message(self, titles, ready=(), design=None, **own):
        words = words_for("Alex", "Den", "wait", titles, ready=ready, **own)
        return build_message(
            words, titles, ready=ready, to="a@example.com", from_name="Den", from_address="f@example.org", design=design
        )

    @pytest.mark.parametrize("style", STYLES)
    @pytest.mark.parametrize("split", [1, 2, 0])
    def test_an_email_with_both_kinds_labels_every_title_even_one_with_no_genres(self, style, split):
        """``split`` is how many of the two titles are to request: the labels sit on the card and on the panel."""
        c = STYLES[style]
        both = [self.FILM, self.SHOW]
        message = self.message(both[:split], both[split:], Design(style), kind_labels=True)

        page, text = message.get_body(("html",)).get_content(), message.get_body(("plain",)).get_content()
        look = "border-radius:5px;margin-right:8px;vertical-align:1px;background:"
        # Only in an email of two parts is a title to request on the panel, where the label has the panel's shade.
        film = c.panel_chip if split == 1 else c.chip
        assert f'{look}{film};color:{c.chip_text}">Movie</span>Crime, Drama</div>' in page
        assert f'{look}{c.chip};color:{c.chip_text}">Show</span></div>' in page
        assert "font-size:11px;line-height:16px;font-weight:600;" in page
        assert "Heat (1995)\nMovie, Crime, Drama\nWhy." in text and "Dark (2017)\nShow\nWhy." in text
        assert min(contrast(c.chip_text, c.chip), contrast(c.chip_text, c.panel_chip)) >= 4.5
        assert min(contrast(c.chip, c.card), contrast(c.panel_chip, c.panel)) > 1.1
        assert min(contrast(c.rule, c.card), contrast(c.panel_rule, c.panel)) > 1.1

    @pytest.mark.parametrize(("titles", "labels"), [([FILM, FILM], True), ([SHOW], True), ([FILM, SHOW], False)])
    def test_an_email_of_one_kind_or_with_the_switch_off_is_as_it_was(self, titles, labels):
        assert words_for("Alex", "Den", "wait", titles, kind_labels=labels).kind_labels is False
        labelled, plain = self.message(titles, kind_labels=labels), self.message(titles)
        for kind in ("html", "plain"):
            assert labelled.get_body((kind,)).get_content() == plain.get_body((kind,)).get_content()

    def test_the_saved_switch_labels_what_is_sent_and_the_preview_takes_it_unsaved(
        self, sessions, secrets, monkeypatch
    ):
        box = world(sessions, secrets, monkeypatch, pool=2)
        add_shows(box, ALEX, 1)
        alex = person_id(box, ALEX)

        assert ">Movie</span>" not in sender.preview(box.state, alex, {}).html
        labelled = sender.preview(box.state, alex, {"kind_labels": True}).html
        assert labelled.count(">Movie</span>") + labelled.count(">Show</span>") == 3
        box.set("email.kind_labels", True)
        sender.run_email(box.state)

        pages = {m["To"]: m.get_body(("html",)).get_content() for m in box.mail.sent}
        assert pages[ADDRESSES[ALEX]].count(">Movie</span>") == 2 and pages[ADDRESSES[ALEX]].count(">Show</span>") == 1
        assert "</span>" not in pages[ADDRESSES[102]]
