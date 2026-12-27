"""A reinstalled Plex, end to end through the real app and the fake servers (#323).

Rows are built, Plex is reinstalled (a new machine id at a new address, items numbered differently inside the same
library keys, no collections, no watch state, no share filters), the owner connects the replacement and runs again.
"""

from __future__ import annotations

import dataclasses
import time
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from shortlist.engine.picking.taste import _merge_titles
from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
from shortlist.server.db.models import PickRow, Run, Server, User, WatchedTitle
from shortlist.server.services import jobs
from shortlist.server.services.watching.cache import WatchCache
from shortlist.server.settings_store import SettingsStore
from tests.fakes.fake_plex import FakePlexState, make_fake_plex, make_fake_plextv, redirect_plextv, seed_state
from tests.fakes.fake_tmdb import make_fake_tmdb
from tests.seeded_install import OWNER_ACCOUNT_ID, seed_install
from tests.shared_app import app_for
from tests.uvicorn_thread import UvicornThread

NEW_ID = "fake-machine-2"
#: The accounts Plex accepts a label filter for; "kid" has a parental preset and sees every collection.
FILTERED = (201, 202, 203)


class Install:
    """The app, linked to a fake Plex that can be reinstalled under it."""

    def __init__(self, client: TestClient, state: FakePlexState, pms: UvicornThread) -> None:
        self.client = client
        self.state = state
        self.pms = pms
        self.servers: list[UvicornThread] = [pms]

    def query(self, *columns):
        with self.client.app.state.sessions() as session:
            return session.query(*columns).all()

    def run(self) -> None:
        started = self.client.post("/api/runs", json={"dry_run": False})
        assert started.status_code < 300, started.text
        url = f"/api/runs/{started.json()['run_id']}"
        _wait(lambda: self.client.get(url).json()["status"] in ("ok", "error", "aborted"), "run")
        _wait(lambda: not jobs._drain_lifecycle(self.client.app.state).tasks, "drains")
        assert self.client.get(url).json()["status"] == "ok", self.client.get(url).text

    def move_plex(self) -> str:
        """The server now answers at a new address, under a new machine id; the old address is dead."""
        new = UvicornThread(make_fake_plex(self.state)).start()
        self.servers.append(new)
        self.state.machine_id = NEW_ID
        self.state.pms_url = new.url
        self.pms.stop()
        return new.url

    def replace(self, url: str, *, dry_run: bool) -> dict:
        body = {"plex_url": url, "machine_id": NEW_ID, "owner_account_id": OWNER_ACCOUNT_ID, "dry_run": dry_run}
        answer = self.client.post("/api/setup/replace", json=body)
        assert answer.status_code == 200, answer.text
        return answer.json()


def _wait(condition, what: str, timeout_s: float = 90) -> None:
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(0.1)


@pytest.fixture
def install(tmp_path, monkeypatch, no_share_filter_waits) -> Iterator[Install]:
    state = seed_state()
    pms = UvicornThread(make_fake_plex(state)).start()
    others = [UvicornThread(make_fake_plextv(state)).start(), UvicornThread(make_fake_tmdb(state)).start()]
    state.pms_url = pms.url
    redirect_plextv(monkeypatch, others[0].url)
    monkeypatch.setattr("shortlist.engine.clients.tmdb.API", others[1].url)
    app = app_for(tmp_path)
    with TestClient(app) as client:
        with app.state.sessions() as session:
            store = SettingsStore(session, app.state.secrets)
            seed_install(session, store, state, plex_token=state.owner_token, tmdb_key="test-key")
            session.commit()
        cookie = session_serializer(app.state.session_secret).dumps({"account_id": OWNER_ACCOUNT_ID, "username": "o"})
        client.cookies.set(SESSION_COOKIE, cookie)
        client.headers[CSRF_HEADER] = "1"
        install = Install(client, state, pms)
        yield install
    for server in (*install.servers, *others):
        server.stop()


def _reinstall(state: FakePlexState) -> None:
    """A fresh Plex database over the same files: every library key kept, every item numbered differently."""
    for section in state.sections.values():
        keys = sorted(section.items)
        items = [section.items[key] for key in reversed(keys)]
        section.items.clear()
        section.items.update({k: dataclasses.replace(i, rating_key=k) for k, i in zip(keys, items, strict=True)})
    state.collections.clear()
    state.hub_order.clear()
    state.history.clear()
    state.leaf_state.clear()
    state.leaf_watched_at.clear()
    state.next_rating_key = 5000
    for user in state.users.values():
        user.filters = dict.fromkeys(user.filters, "")


def _row_labels(collection) -> set[str]:
    return {label.lower() for label in collection.labels if label.lower().startswith("shortlist_")}


def _assert_everyone_sees_only_their_own_rows(state: FakePlexState) -> None:
    for account in FILTERED:
        user = state.users[account]
        own = f"shortlist_{user.username}"
        mine = [c for c in state.collections.values() if own in _row_labels(c)]
        assert mine, f"{user.username} has no row"
        seen = {label for c in state.collections.values() if state.sees(user, c) for label in _row_labels(c)}
        assert seen == {own}, user.username


def _watched(install: Install) -> set[tuple]:
    return set(install.query(WatchedTitle.user_id, WatchedTitle.media_type, WatchedTitle.tmdb_id))


def _totals(client: TestClient) -> dict:
    """The dashboard's figures, without the times that move with the clock."""
    report = client.get("/api/report").json()
    for key in ("cohort_from", "cohort_to"):
        report["overall"]["landing"].pop(key)
    return {key: value for key, value in report.items() if key not in ("since", "last_watch_sync")}


def _history(install: Install) -> set[tuple]:
    """What the engine makes of each person's watches: one entry per title, its plays added up."""
    with install.client.app.state.sessions() as session:
        return {
            (user_id, item.tmdb_id, item.media_type, item.watch_count, item.user_rating)
            for (user_id,) in session.query(User.id)
            for item in _merge_titles(WatchCache().watched_set(session, user_id))
        }


def _verified(install: Install) -> list:
    return [code for (code,) in install.query(User.group_verified_code)]


def test_a_reinstalled_server_gets_the_rows_back_privately(install: Install):
    state = install.state
    install.run()
    _assert_everyone_sees_only_their_own_rows(state)
    assert any(code is not None for code in _verified(install))
    with install.client.app.state.sessions() as session:
        sarah = session.query(User.id).filter(User.username == "sarah").scalar()
        old_picks = session.query(PickRow).filter_by(user_id=sarah).order_by(PickRow.id).all()
    watched_before = _watched(install)
    totals_before = _totals(install.client)

    _reinstall(state)
    url = install.move_plex()
    preview = install.replace(url, dry_run=True)
    assert preview["libraries_missing"] == [] and preview["rows_switched_off"] == []
    assert [m for (m,) in install.query(Server.machine_id)] == ["fake-machine-1"]
    install.replace(url, dry_run=False)

    assert [m for (m,) in install.query(Server.machine_id)] == [NEW_ID]
    assert set(_verified(install)) == {None}
    assert _totals(install.client) == totals_before

    writes_before = len(state.writes)
    install.run()

    _assert_everyone_sees_only_their_own_rows(state)
    writes = state.writes[writes_before:]
    filter_writes = [i for i, (server, _m, _p, query) in enumerate(writes) if "filterMovies" in query]
    promotions = [i for i, (*_, query) in enumerate(writes) if query.get("promotedToSharedHome") == "1"]
    assert filter_writes and promotions
    assert max(filter_writes) < min(promotions)
    assert _watched(install) == watched_before

    last_run = max(run_id for (run_id,) in install.query(Run.id))
    with install.client.app.state.sessions() as session:
        watched = {(w.user_id, w.media_type, w.tmdb_id) for w in session.query(WatchedTitle)}
        new_picks = session.query(PickRow).filter_by(run_id=last_run).all()
        assert new_picks
        assert not [p.title for p in new_picks if (p.user_id, p.media_type, p.tmdb_id) in watched]
        recommended = {p.tmdb_id for p in new_picks if p.user_id == sarah}
        anyones = {p.tmdb_id for p in new_picks}

    # A key that named a pick then and another title now: she is recommended the first again, never the second.
    # Playing the second must not credit the first.
    with install.client.app.state.sessions() as session:
        old_keys = {pick.tmdb_id: abs(session.get(PickRow, pick.id).rating_key) for pick in old_picks}
    collided, colliding_title = next(
        (key, state.item(key).tmdb_id)
        for tmdb_id, key in old_keys.items()
        # Nobody is recommended the title the key names now, so no new pick teaches what it is.
        if tmdb_id in recommended and state.item(key).tmdb_id not in anyones
    )
    # The control: one of tonight's picks, played, IS credited. Without it an empty result proves nothing.
    mine = [p for p in new_picks if p.user_id == sarah and p.media_type == "movie"]
    control = next(p for p in mine if p.rating_key not in old_keys.values())
    time.sleep(1.1)  # Plex dates a play to the second, and one dated before the delivery is not the row's
    state.play(201, collided)
    state.play(201, control.rating_key)
    # The daily watch sync reads Plex's play log and credits from it.
    install.client.portal.call(install.client.app.state.run_service.sync_watched)

    assert (sarah, "movie", colliding_title) in _watched(install)
    with install.client.app.state.sessions() as session:
        credited = session.query(PickRow).filter(PickRow.user_id == sarah, PickRow.watched_at.is_not(None)).all()
        assert {p.tmdb_id for p in credited} == {control.tmdb_id}


def test_a_new_identity_over_the_same_database_makes_no_second_row(install: Install):
    """Only Plex's `Preferences.xml` is lost: a new machine id, with every collection, key and filter still there."""
    state = install.state
    rated = next(entry.rating_key for entry in state.history if entry.account_id == 201)
    state.rate(201, rated, 8.0)
    install.run()
    before = sorted((c.section_id, tuple(sorted(_row_labels(c)))) for c in state.collections.values())
    history_before = _history(install)
    assert any(rating == 8.0 for *_, rating in history_before)

    install.replace(install.move_plex(), dry_run=False)
    install.run()

    after = sorted((c.section_id, tuple(sorted(_row_labels(c)))) for c in state.collections.values())
    assert after == before
    assert len(set(after)) == len(after)
    _assert_everyone_sees_only_their_own_rows(state)
    assert _history(install) == history_before
