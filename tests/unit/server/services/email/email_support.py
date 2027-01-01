"""A fake mail server, plex.tv and library for the missing picks email."""

from __future__ import annotations

import smtplib
import tempfile
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

from shortlist.engine.clients.plextv import MailContact
from shortlist.server.db.models import MissingPick, User
from shortlist.server.services.email import recipients, sender, transport
from shortlist.server.settings_store import SettingsStore

#: A Friday, which the default `email.day` is.
FRIDAY = datetime(2026, 12, 25, 10, 0)
ALEX, SAM, OWNER = 101, 102, 1
#: A config folder that is never made, for a test that keeps nothing in one.
NO_CONFIG = Path(tempfile.gettempdir()) / "shortlist-tests-no-config-folder"
ADDRESSES = {ALEX: "alex.address@example.com", SAM: "sam.address@example.com"}
#: What anybody can open unless a test says otherwise.
EVERY_LIBRARY = frozenset(str(n) for n in range(1, 10))


class Mail:
    """What the fake server received, and how it should misbehave."""

    def __init__(self):
        self.sent: list[EmailMessage] = []
        self.password = "right"
        self.unreachable = False
        self.on_send = lambda message: None
        self.logins: list[tuple[str, str]] = []


def fake_smtp(mail: Mail):
    class _Smtp:
        def __init__(self, host, port, timeout=None, **kwargs):
            if mail.unreachable:
                raise ConnectionRefusedError("refused")

        def starttls(self, context=None):
            pass

        def auth(self, mechanism, authobject):
            raise AssertionError("only an access token signs in this way")

        def login(self, username, password):
            mail.logins.append((username, password))
            if password != mail.password:
                raise smtplib.SMTPAuthenticationError(535, b"bad credentials for user@example.com")

        def noop(self):
            return (250, b"ok")

        def send_message(self, message):
            mail.on_send(message)
            mail.sent.append(message)

        def quit(self):
            pass

        close = quit

    return _Smtp


def world(sessions, secrets, monkeypatch, *, pool: int = 3, config_dir: Path = NO_CONFIG):
    """Alex and Sam, each with ``pool`` missing titles, the email switched on for everyone."""
    monkeypatch.delenv("SHORTLIST_DRY_RUN", raising=False)
    with sessions() as session:
        for account, name, kind in ((OWNER, "steve", "owner"), (ALEX, "alex", "shared"), (SAM, "sam", "shared")):
            user = User(plex_account_id=account, username=name, slug=name, user_type=kind, enabled=kind != "owner")
            session.add(user)
            session.flush()
            for n in range(1, pool + 1):
                session.add(
                    MissingPick(
                        user_id=user.id,
                        tmdb_id=account * 100 + n,
                        media="movie",
                        title=f"{name} film {n}",
                        year=2022,
                        votes=900,
                        score=float(10 - n),
                        seed_title="Heat",
                        poster_path="/poster.jpg",
                    )
                )
        session.commit()
        store = SettingsStore(session, secrets)
        for key, value in {
            "plex.token": "token",
            "requests.enabled": True,
            "requests.watchlist_mode": "wait",
            "email.enabled": True,
            "email.server": "127.0.0.1",
            "email.username": "mailer",
            "email.password": "right",
            "email.from_address": "films@example.org",
            "email.from_name": "Movies at our place",
            "email.audience": "everyone",
        }.items():
            store.set(key, value)

    mail = Mail()
    slugs: dict[int, str | None] = {}
    addresses = dict(ADDRESSES)
    rated: set[int] = set()

    class _PlexTv:
        def __init__(self, token, machine_id, **_):
            pass

        def mail_contacts(self, **_):
            return {account: MailContact(to, account in rated) for account, to in addresses.items()}

        def discover_slug(self, tmdb_id, media_type):
            return slugs.get(tmdb_id, f"film-{tmdb_id}")

    imdb: dict[int, str | Exception] = {}

    imdb_asked: list[int] = []

    def imdb_id(tmdb_id, media_type):
        imdb_asked.append(tmdb_id)
        found = imdb.get(tmdb_id)
        if isinstance(found, Exception):
            raise found
        return found

    tmdb = SimpleNamespace(imdb_id=imdb_id)
    #: The library keys each account can open, None when Plex does not answer for them.
    access: dict[int, set[str] | None] = {}
    #: The account of each time Plex was asked what somebody can open.
    asked: list[int] = []
    #: (account, item keys) each time Plex was asked which of those items somebody can see.
    seen_asks: list[tuple[int, list[int]]] = []
    #: The films (by TMDB id, held under key 1000 + id) the owner hides from an account, None when Plex does not answer.
    hidden: dict[int, set[int] | None] = {}
    #: Accounts no server token will ever be had for.
    no_token: set[int] = set()
    #: Accounts plex.tv is not answering about, so there is no token for them this time.
    token_unanswered: set[int] = set()

    class _Reader:
        """The server read as one account."""

        def __init__(self, who: int) -> None:
            self.who = who

        def sections(self):
            asked.append(self.who)
            keys = box.access.get(self.who, EVERY_LIBRARY)
            if keys is None:
                raise ConnectionError("Plex did not answer")
            return [SimpleNamespace(key=int(key)) for key in sorted(keys)]

        def close(self) -> None:
            pass

    def visible_to(token: int, keys: list[int]) -> set[int]:
        box.seen_asks.append((token, sorted(keys)))
        hides = box.hidden.get(token, set())
        if hides is None:
            raise ConnectionError("Plex did not answer")
        return set(keys) - {1000 + n for n in hides}

    # Each person's token is their account id, so the reads above know whose they are.
    plex = SimpleNamespace(
        server_name="Den", sections=_Reader(OWNER).sections, as_account=_Reader, visible_to=visible_to
    )

    def lookup_token(profile) -> tuple[int | None, bool]:
        """(the token, whether there is none only because plex.tv did not answer), as `ShareTokenWatchSource` does."""
        who = profile.plex_account_id
        if who in box.no_token:
            return None, False
        return (None, True) if who in box.token_unanswered else (who, False)

    history = SimpleNamespace(
        server_token_for=lambda profile: lookup_token(profile)[0],
        unreadable_for_good=lambda profile: lookup_token(profile) == (None, False),
    )

    state = SimpleNamespace(
        sessions=sessions,
        secrets=secrets,
        client_id="shortlist",
        session_secret="a-signing-secret",
        config_dir=config_dir,
        base_path="",
        run_service=SimpleNamespace(
            build_requests_context=lambda: (None, tmdb),
            build_tmdb_only=lambda: tmdb,
            build_mdblist_only=lambda: None,
            build_context=lambda **kwargs: SimpleNamespace(plex=plex, history_source=history),
            build_plex_reader=lambda: SimpleNamespace(server_name="Den"),
            library_table=SimpleNamespace(by_tmdb=lambda media, ids: [], get=lambda keys: []),
        ),
    )
    monkeypatch.setattr(transport.smtplib, "SMTP", fake_smtp(mail))
    monkeypatch.setattr(sender, "PlexTvClient", _PlexTv)
    monkeypatch.setattr(recipients, "PlexTvClient", _PlexTv)
    monkeypatch.setattr(recipients, "plextv_account", lambda token, client_id, **_: {"email": "owner@example.com"})
    monkeypatch.setattr(sender, "owned_titles", lambda _state, keys: set())
    monkeypatch.setattr(sender, "local_now", lambda: FRIDAY)

    def set_setting(key, value):
        with sessions() as session:
            SettingsStore(session, secrets).set(key, value)

    box = SimpleNamespace(
        access=access,
        asked=asked,
        seen_asks=seen_asks,
        hidden=hidden,
        no_token=no_token,
        token_unanswered=token_unanswered,
        plex=plex,
        state=state,
        mail=mail,
        slugs=slugs,
        imdb=imdb,
        imdb_asked=imdb_asked,
        addresses=addresses,
        rated=rated,
        set=set_setting,
        sessions=sessions,
    )
    return box
