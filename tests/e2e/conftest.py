"""E2E harness: the real app (FastAPI + built SPA) against tests/fakes/fake_plex.py.

No real Plex server, no network. The app runs with a temp /config, its Plex settings point at
the fake, and Playwright drives a browser against it. Run with `pytest -m e2e`
(needs `playwright install chromium` once, and a built SPA: `pnpm -C web build`).

Two boundaries are faked so the suite never touches the network:
- PMS + plex.tv          -> tests/fakes/fake_plex.py (real HTTP on loopback)
- TMDB                   -> tests/fakes/fake_tmdb.py (real HTTP on loopback)
The Plex sign-in runs for real against the fake plex.tv. Only the popup the human would use is
blocked in the browser (`block_plex_popup`).
"""

from __future__ import annotations

import contextlib
import re
import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, fields
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

pytest.importorskip("playwright.sync_api", reason="playwright is not installed")

from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

from shortlist.engine.privacy import is_group_label
from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
from shortlist.server.main import create_app
from shortlist.server.settings_store import SettingsStore
from tests.e2e.capture import SHOTS_DIR
from tests.fakes.fake_plex import (
    FakeHistoryEntry,
    FakePlexState,
    make_fake_plex,
    make_fake_plextv,
    redirect_plextv,
    seed_state,
)
from tests.fakes.fake_tmdb import make_fake_tmdb
from tests.seeded_install import OWNER_ACCOUNT_ID, seed_install
from tests.uvicorn_thread import UvicornThread

#: The built SPA these tests drive, and the sources it is built from.
_REPO = Path(__file__).resolve().parents[2]
_WEB = _REPO / "web"
_DIST = _WEB / "dist"
#: What `pnpm -C web build` reads besides `web/src`. `vite.config.ts` reaches nothing outside `web/`.
SPA_BUILD_CONFIG = (
    "index.html",
    "vite.config.ts",
    "tailwind.config.ts",
    "postcss.config.js",
    "package.json",
    "pnpm-lock.yaml",
)


def newest_build_input(web: Path) -> Path:
    """The most recently changed file the SPA build reads. Vitest files are left out: the build never sees them."""
    src = web / "src"
    sources = (
        f for f in src.rglob("*") if f.is_file() and ".test." not in f.name and not f.is_relative_to(src / "test")
    )
    return max([*sources, *(web / name for name in SPA_BUILD_CONFIG)], key=lambda f: f.stat().st_mtime)


@pytest.fixture(scope="session", autouse=True)
def _refuse_a_stale_spa() -> None:
    """Fail loudly if `web/dist` is older than anything it is built from.

    This suite drives the BUILT bundle and does not build it, so an unbuilt change is invisible: the
    tests pass, against the previous UI. That is not hypothetical — a dashboard redesign that broke
    six assertions in `test_watch_outcomes_e2e.py` reported a fully green e2e run, because `dist` was
    a day old and none of the new markup was in it. CI builds fresh and would have caught it; the
    local run said everything was fine.

    Compared by mtime rather than content: a hash would have to be stored somewhere, and "the build
    is older than the source" is the whole failure mode.

    A session fixture, not a module-level call: this conftest is COLLECTED by a plain `pytest` run
    even though the marker deselects everything in it, so checking at import time turned every
    ordinary test run into ten collection errors about a build it was never going to use.
    """
    if not _DIST.exists():
        pytest.fail("web/dist is missing — build the SPA first: pnpm -C web build", pytrace=False)
    newest_input = newest_build_input(_WEB)
    newest_dist = max((f.stat().st_mtime for f in _DIST.rglob("*") if f.is_file()), default=0)
    if newest_input.stat().st_mtime > newest_dist:
        pytest.fail(
            f"web/dist is older than {newest_input.relative_to(_REPO)} — these tests would run against the "
            "PREVIOUS UI and pass. Rebuild first: pnpm -C web build",
            pytrace=False,
        )


# seed_state() gives sarah/mike 8 watches each — below EngineConfig.min_history (10), which would
# push every user down the cold-start path and never exercise seeds -> TMDB -> curator. Top both
# up to 12 distinct titles so the real recommendation path runs (and reasons say "Because you
# watched …"); jess keeps an empty history, which is exactly the cold-start case.
#
# Sarah watches movies AND TV, mike watches only TV: a suite where everyone watches movies can
# never catch a show being delivered into the movie library, which is the one leak that reached
# a live server. Rating keys 1xx are movies, 3xx are shows.
SARAH_WATCHED = [*range(101, 109), *range(301, 305)]
MIKE_WATCHED = [*range(305, 317)]
# The owner watches too — filed by PMS under its LOCAL account id, never their plex.tv one. Seeding
# this under `owner_account_id` would make the owner look like a cold-start user forever.
OWNER_WATCHED = [*range(109, 117), *range(313, 317)]


@dataclass
class ShortlistApp:
    url: str
    session_secret: str
    config_dir: Path
    pms_url: str = ""

    def plex_hubs_as(self, plex_account_id: int) -> list[dict]:
        """The Home hubs a given user actually sees — Plex's answer, not Shortlist's.

        The only way to prove a row is private is to look through the other user's eyes: the
        share filters can be perfectly correct while the row is still visible to everyone.
        """
        r = httpx.get(
            f"{self.pms_url}/hubs",
            headers={"X-Plex-Token": f"server-{plex_account_id}", "Accept": "application/json"},
            timeout=30,
        )
        r.raise_for_status()
        return r.json()["MediaContainer"]["Hub"]

    def session_cookie(self) -> dict:
        """The owner's session cookie, signed now, in the shape `add_cookies` takes."""
        value = session_serializer(self.session_secret).dumps({"account_id": OWNER_ACCOUNT_ID, "username": "owner"})
        return {"name": SESSION_COOKIE, "value": value, "url": self.url}

    def owner_context(self, browser: Browser, **options) -> BrowserContext:
        """A browser context already signed in as the owner. `options` are `new_context`'s."""
        context = browser.new_context(base_url=self.url, **options)
        context.add_cookies([self.session_cookie()])
        return context

    def api(self, method: str, path: str, **kwargs) -> httpx.Response:
        """Call the real API as the owner, the way the SPA does (session cookie + CSRF header).

        The response is returned whatever its status. A call that only sets a test up goes through
        `api_ok`, so a refused write fails there and not later on a missing control.
        """
        headers = {CSRF_HEADER: "1", **kwargs.pop("headers", {})}
        return httpx.request(
            method,
            f"{self.url}{path}",
            cookies={SESSION_COOKIE: self.session_cookie()["value"]},
            headers=headers,
            timeout=kwargs.pop("timeout", 120),
            **kwargs,
        )

    def api_ok(self, method: str, path: str, **kwargs) -> httpx.Response:
        """`api`, failing on any answer that is not a 2xx."""
        response = self.api(method, path, **kwargs)
        assert response.is_success, f"{method} {path} answered {response.status_code}: {response.text}"
        return response

    def put_settings(self, values: dict) -> dict:
        """Save settings, failing if the API refuses any of them; returns the response body."""
        return self.api_ok("PUT", "/api/settings", json={"values": values}).json()

    def users_by_name(self) -> dict[str, dict]:
        return {user["username"]: user for user in self.api_ok("GET", "/api/users").json()}

    def row(self, slug: str) -> dict:
        """The row (a "collection" in the API) with this slug."""
        return next(row for row in self.api_ok("GET", "/api/collections").json() if row["slug"] == slug)

    def collection_hubs_as(self, plex_account_id: int) -> dict[int, dict]:
        """The collection shelves on this account's Home, by the collection's ratingKey, in hub order."""
        return {
            int(match.group(1)): hub
            for hub in self.plex_hubs_as(plex_account_id)
            if (match := re.search(r"/library/collections/(\d+)", str(hub.get("key") or "")))
        }

    def wait_for_setting(self, key: str, expected: object, timeout_s: float = 10) -> None:
        """Block until ``/api/settings`` reports ``key == expected``.

        The SPA autosaves, so a UI change is not in the database yet when the click returns. Wait on the
        stored value itself, not a fixed pause: a pause is too long on a quiet host and too short on a busy one.
        """
        self._wait_until(
            lambda: self.api("GET", "/api/settings").json().get(key), expected, f"setting {key}", timeout_s
        )

    def wait_for_row_field(self, slug: str, field: str, expected: object, timeout_s: float = 10) -> dict:
        """Block until the row ``slug`` reports ``field == expected``; returns that row."""

        def current() -> object:
            rows = {c["slug"]: c for c in self.api("GET", "/api/collections").json()}
            return rows.get(slug, {}).get(field)

        self._wait_until(current, expected, f"row {slug!r} field {field}", timeout_s)
        return {c["slug"]: c for c in self.api("GET", "/api/collections").json()}[slug]

    def _wait_until(self, read: Callable[[], object], expected: object, what: str, timeout_s: float) -> None:
        last: list[object] = []

        def reached() -> bool:
            last[:] = [read()]
            return last[0] == expected

        self.wait_for(reached, lambda: f"{what} never became {expected!r} (last read {last[0]!r})", timeout_s)

    @staticmethod
    def wait_for(condition: Callable[[], bool], message: str | Callable[[], str], timeout_s: float = 10) -> None:
        """Poll until `condition` is true; fail with `message` after `timeout_s`."""
        deadline = time.monotonic() + timeout_s
        while not condition():
            assert time.monotonic() < deadline, message() if callable(message) else message
            time.sleep(0.1)

    def wait_for_job(self, job_id: int, timeout_s: float = 60) -> dict:
        """Block until a background job finishes ("done" or "failed"); returns the job."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            jobs = self.api("GET", "/api/system/jobs", params={"limit": 200}).json()
            job = next((j for j in jobs if j["id"] == job_id), None)
            if job and job["status"] in ("done", "failed"):
                return job
            time.sleep(0.1)
        raise AssertionError(f"job {job_id} never finished")

    def wait_for_run(self, run_id: int, timeout_s: float = 120) -> dict:
        """Block until a run reaches a terminal state (runs execute as background tasks)."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            run = self.api("GET", f"/api/runs/{run_id}").json()
            if run["status"] in ("ok", "error", "aborted"):
                return run
            time.sleep(0.2)
        raise AssertionError(f"run {run_id} never reached a terminal state")


# --------------------------------------------------------------------------------------
# Fakes
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def fake_plex() -> Iterator[tuple[str, str, FakePlexState]]:
    """Fake PMS + fake plex.tv, booted once for the session."""
    state = seed_state()
    pms_app = make_fake_plex(state)
    pms = None
    # Plex's own port while capturing, so the wizard screenshot shows an address a reader recognises, not an
    # ephemeral one no Plex install ever used. Ordinary runs stay ephemeral: parallel workers would otherwise
    # all want 32400. A port that is already taken (a Plex on this box) falls back to a free one.
    if SHOTS_DIR:
        with contextlib.suppress(OSError):
            pms = UvicornThread(pms_app, 32400)
    pms = pms or UvicornThread(pms_app)
    plextv = UvicornThread(make_fake_plextv(state))
    pms.start()
    plextv.start()
    pms.wait_until_up("/identity")
    plextv.wait_until_up("/api/users")
    # The server picker asks plex.tv what addresses a server advertises, so the fake plex.tv
    # has to know where the fake PMS ended up listening.
    state.pms_url = pms.url
    yield pms.url, plextv.url, state
    pms.stop()
    plextv.stop()


@pytest.fixture(scope="session")
def fake_tmdb(fake_plex) -> Iterator[str]:
    _, _, state = fake_plex
    server = UvicornThread(make_fake_tmdb(state))
    server.start()
    server.wait_until_up("/configuration")
    yield server.url
    server.stop()


@pytest.fixture(autouse=True)
def _no_share_filter_waits(no_share_filter_waits) -> None:
    """Every e2e run skips the share-filter waits (see tests/conftest.py)."""


#: What the harness itself sets on the shared state (the fake PMS's address), so a reset keeps it.
_HARNESS_OWNED = frozenset({"pms_url"})


def restore_fake_plex(state: FakePlexState) -> None:
    """Put the shared fake Plex back to a freshly seeded server, with this suite's longer watch history.

    Every field is replaced, so one added to `FakePlexState` cannot carry over from one test to the next.
    The object itself stays: the fake servers hold it and read it at request time.
    """
    fresh = seed_state()
    for field in fields(state):
        if field.name not in _HARNESS_OWNED:
            setattr(state, field.name, getattr(fresh, field.name))
    state.history.clear()
    for account_id, keys in (
        (201, SARAH_WATCHED),
        (202, MIKE_WATCHED),
        (state.owner_pms_account_id, OWNER_WATCHED),
    ):
        for offset, rating_key in enumerate(keys):
            state.history.append(
                FakeHistoryEntry(account_id=account_id, rating_key=rating_key, viewed_at=1_752_000_000 + offset)
            )


@pytest.fixture(autouse=True)
def reset_fake_plex(fake_plex) -> FakePlexState:
    """Re-seed the (session-scoped, mutable) fake Plex state before every test.

    Runs create collections and rewrite share filters on the fake; without this, one test's
    writes would decide the next test's starting point.
    """
    _, _, state = fake_plex
    restore_fake_plex(state)
    return state


@pytest.fixture
def _outside_services(fake_plex, fake_tmdb, monkeypatch) -> None:
    """Point every address Shortlist calls out to at the fakes."""
    _, plextv_url, _ = fake_plex
    redirect_plextv(monkeypatch, plextv_url)
    monkeypatch.setattr("shortlist.engine.clients.tmdb.API", fake_tmdb)


@contextlib.contextmanager
def _serving(config_dir: Path, state: FakePlexState) -> Iterator[tuple[FastAPI, ShortlistApp]]:
    """The real app over `config_dir`, served on a free loopback port for as long as the block runs."""
    fastapi_app = create_app(config_dir=config_dir)
    server = UvicornThread(fastapi_app)
    server.start()
    server.wait_until_up("/api/system/health")
    try:
        yield (
            fastapi_app,
            ShortlistApp(
                url=server.url,
                session_secret=fastapi_app.state.session_secret,
                config_dir=config_dir,
                pms_url=state.pms_url,
            ),
        )
    finally:
        server.stop()


@pytest.fixture
def app(reset_fake_plex: FakePlexState, _outside_services, tmp_path: Path) -> Iterator[ShortlistApp]:
    """The real Shortlist app pointed at the fakes, with setup already completed."""
    with _serving(tmp_path, reset_fake_plex) as (fastapi_app, shortlist_app):
        _complete_setup(fastapi_app, reset_fake_plex)
        yield shortlist_app


@pytest.fixture
def fresh_app(reset_fake_plex: FakePlexState, _outside_services, tmp_path: Path) -> Iterator[ShortlistApp]:
    """A never-configured Shortlist: no server linked, no users, setup NOT completed.

    This is what a first boot looks like, so `/` bounces to `/setup` and the wizard is the
    only thing the owner can reach.
    """
    with _serving(tmp_path, reset_fake_plex) as (_, shortlist_app):
        yield shortlist_app


def _complete_setup(fastapi_app: FastAPI, state: FakePlexState) -> None:
    """What the wizard would have stored: the linked server and the people on it."""
    with fastapi_app.state.sessions() as session:
        store = SettingsStore(session, fastapi_app.state.secrets)
        seed_install(session, store, state, plex_token="owner-token", tmdb_key="fake")
        session.commit()


# --------------------------------------------------------------------------------------
# Browser
# --------------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        chromium = playwright.chromium.launch()
        yield chromium
        chromium.close()


def _owner_page(browser: Browser, app: ShortlistApp) -> Page:
    page = app.owner_context(browser).new_page()
    # GH Actions runners are slow; the default 30s intermittently fires on cold-boot paths.
    page.set_default_timeout(60_000)
    return page


@pytest.fixture
def page(browser: Browser, app: ShortlistApp) -> Iterator[Page]:
    """A page carrying a valid owner session (the PIN popup flow is tested separately).

    Deliberately does NOT inject the CSRF header at the context level: the SPA must send it
    itself, and injecting it here would mask exactly the bug this layer exists to catch.
    """
    page = _owner_page(browser, app)
    yield page
    page.context.close()


@pytest.fixture
def fresh_page(browser: Browser, fresh_app: ShortlistApp) -> Iterator[Page]:
    """A brand-new install, opened by someone with NO session — the real first-boot experience.

    Injecting an owner session here would skip the only part of the wizard a new owner cannot
    avoid: connecting their Plex account. That connection is not a gate in front of setup, it is
    step 1 OF setup, and it is what claims the instance — so the wizard test has to walk it.
    """
    context = browser.new_context(base_url=fresh_app.url)
    page = context.new_page()
    yield page
    context.close()


def group_code_of(app: ShortlistApp, username: str) -> int | None:
    """The group code the server claimed for this person, read from the users table."""
    with closing(sqlite3.connect(app.config_dir / "shortlist.db")) as con:
        row = con.execute("SELECT group_code FROM users WHERE username = ?", (username,)).fetchone()
    return row[0]


def split_exclude_filter(raw: str) -> tuple[list[str], set[str]]:
    """A share filter that is one `label!=` clause: its person labels (as written, sorted) and its group
    labels (casefolded). Order within the clause means nothing to Plex, so neither is returned in order."""
    clause, _, values = raw.partition("!=")
    assert clause == "label" and "&" not in values and "|" not in values, raw
    entries = values.split(",")
    persons = sorted(v for v in entries if not is_group_label(v))
    groups = {v.casefold() for v in entries if is_group_label(v)}
    assert len(entries) == len(persons) + len(groups), f"a repeated label in {raw!r}"
    return persons, groups


def build_real_rows(app: ShortlistApp) -> dict:
    """Get an app that has actually written rows to Plex: run for real.

    Uses the API rather than the UI on purpose — tests that assert on Runs/Users/uninstall need
    rows to EXIST, and driving the wizard again to get them would test the wizard twice.
    """
    created = app.api("POST", "/api/runs", json={"dry_run": False}).json()
    run = app.wait_for_run(created["run_id"])
    assert run["status"] == "ok", run
    return run


def block_plex_popup(page: Page) -> None:
    """Block only the plex.tv POPUP — the human's trip to plex.tv/link.

    Shortlist's own PIN endpoints are NOT stubbed: they run for real against the fake plex.tv, which
    serves `/api/v2/pins` and `/api/v2/user`. That matters because those endpoints are what mint
    the session cookie and keep the owner's Plex token server-side. An earlier version of this
    fixture forged the cookie itself, which meant every e2e would still pass if `poll_pin` stopped
    setting one — the sign-in being tested was the fixture's, not the product's.
    """
    # Routed on the CONTEXT, not the page: the wizard opens a plex.tv popup, which is a separate
    # page — a page-scoped route would let it hit the real network.
    page.context.route("https://app.plex.tv/**", lambda route: route.fulfill(body="ok", content_type="text/html"))
