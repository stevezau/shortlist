"""People with titles on their Watchlists, for the tests of the two emails about them."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from shortlist.engine.library.table import LibraryTable
from shortlist.server.db.models import RequestCandidate, Server, User, WatchlistTitle
from shortlist.server.services.requests import arrivals
from tests.unit.server.services.email.email_support import ALEX, SAM, world
from tests.unit.server.services.email.ready_support import film

MACHINE = "0123456789abcdef"
LATELY = timedelta(minutes=5)


def news_world(sessions, secrets, monkeypatch, tmp_path):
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
