"""Shared fixtures. All external I/O (Plex, plex.tv, Tautulli, TMDB, LLMs) is mocked — no test touches the network."""

from __future__ import annotations

import errno
import os
import shutil
import socket
import sqlite3
import ssl
from datetime import UTC, datetime, timedelta, tzinfo
from functools import partial
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import event
from sqlalchemy.engine import Engine

from shortlist.engine.clients.plex_pms import PlexClient
from shortlist.engine.clients.plextv import PlexTvUser
from shortlist.engine.models import (
    Candidate,
    EngineConfig,
    FilterSnapshot,
    MediaType,
    Seed,
    UserProfile,
    UserType,
    WatchedItem,
)
from shortlist.server.settings_store import ENV_SEEDS

# The developer's shell must not configure the app under test: startup seeds ENV_SEEDS into each test's
# database (copying real credentials into it), and SHORTLIST_DRY_RUN turns every run into a dry run.
# Removed once, before any app is built; a test that needs one sets it with monkeypatch.
for _name in [*ENV_SEEDS, "APP_BASE_PATH", *(n for n in os.environ if n.startswith("SHORTLIST_"))]:
    os.environ.pop(_name, None)

pytest_plugins = ["tests.scratch", "tests.resources"]


@event.listens_for(Engine, "connect")
def _skip_fsync_in_tests(dbapi_conn, _record) -> None:
    """Test databases are throwaway, so don't wait for the disk on every commit.

    Measured on a shared dev host (encrypted SATA SSD under load): an SQLite commit cost 18 ms on
    disk against 0.1 ms in RAM, and test_api_collections.py ran in 59s instead of 92-98s with this
    on. The scratch stays disk-backed (tests/scratch.py); only the per-commit fsync is skipped.
    """
    if isinstance(dbapi_conn, sqlite3.Connection):
        cursor = dbapi_conn.cursor()
        cursor.execute("PRAGMA synchronous=OFF")
        cursor.close()


NOW = datetime(2026, 7, 12, tzinfo=UTC)


def make_watched(title: str, days_ago: int = 1, media_type: MediaType = MediaType.MOVIE, **kw) -> WatchedItem:
    return WatchedItem(title=title, media_type=media_type, watched_at=NOW - timedelta(days=days_ago), **kw)


def make_seed(tmdb_id: int, weight: float) -> Seed:
    return Seed(tmdb_id=tmdb_id, title=f"seed{tmdb_id}", media_type=MediaType.MOVIE, weight=weight)


def make_candidate(
    tmdb_id: int,
    title: str,
    *,
    rating: float = 7.0,
    seeds: list[Seed] | None = None,
    media_type: MediaType = MediaType.MOVIE,
    **kw,
) -> Candidate:
    # `is None`, not `or`: seeds=[] must produce a genuinely SEEDLESS candidate. `or` quietly handed
    # one back, so no test could express what tmdb_discover/llm_web actually produce —
    # which is why nothing caught the seedless sources being ranked at zero and dropped.
    default_seed = [Seed(tmdb_id=1, title="Seed Movie", media_type=media_type, weight=1.0)]
    return Candidate(
        tmdb_id=tmdb_id,
        title=title,
        media_type=media_type,
        rating=rating,
        seeds=default_seed if seeds is None else list(seeds),
        **kw,
    )


def make_profile(
    username: str = "sarah", user_type: UserType = UserType.SHARED, account_id: int = 100, **kw
) -> UserProfile:
    return UserProfile(username=username, plex_account_id=account_id, user_type=user_type, **kw)


def freeze_clock(monkeypatch: pytest.MonkeyPatch, module: ModuleType, at: datetime) -> None:
    """Make every `datetime.now()` inside `module` return `at`.

    For code that reads the wall clock and takes no `now`. A test that pins its data to a fixed date
    while the code under test reads the real clock passes only until the calendar walks out of the
    code's window: twelve report tests pinned to 2026-08-23 went red on 2026-09-23, when their data
    fell out of the 30-day window.

    Args:
        monkeypatch: The test's monkeypatch, so the real clock comes back after the test.
        module: The module whose `datetime` name is replaced — it must do `from datetime import datetime`.
        at: The instant `now()` returns, converted to whatever tz the caller asks for.
    """

    class _Frozen(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:
            return at.astimezone(tz) if tz is not None else at.astimezone().replace(tzinfo=None)

    monkeypatch.setattr(module, "datetime", _Frozen)


class MemorySnapshotStore:
    def __init__(self):
        self.saved: dict[int, FilterSnapshot] = {}

    def get(self, plex_account_id: int) -> FilterSnapshot | None:
        return self.saved.get(plex_account_id)

    def save(self, snapshot: FilterSnapshot) -> None:
        self.saved[snapshot.plex_account_id] = snapshot


# This module's docstring has always claimed no test touches the network. It was not true, and the
# cost was measurable: e2e resolved `llama.local` 8 times at a 5.0s mDNS timeout each (40s of an
# 88s run), and the version checker called the real api.github.com 10 times. Both now fail fast.
#
# Loopback stays open — e2e genuinely serves uvicorn and fake_plex over 127.0.0.1. A name lookup for
# anything else raises the same gaierror a nonexistent host already raised, just without the wait.
# A connection is refused too, because asyncio looks up no name for an IP address. Other socket
# families (AF_UNIX) stay on this machine and are left alone.
_ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0", "", None})
_real_getaddrinfo = socket.getaddrinfo
_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


def _is_local(host) -> bool:
    return host in _ALLOWED_HOSTS or str(host).removeprefix("::ffff:").startswith("127.")


def _no_external_dns(host, port, *args, **kwargs):
    if not _is_local(host):
        raise socket.gaierror(socket.EAI_NONAME, f"blocked by tests/conftest.py: {host!r}")
    return _real_getaddrinfo(host, port, *args, **kwargs)


def _leaves_this_machine(sock: socket.socket, address) -> bool:
    return sock.family in (socket.AF_INET, socket.AF_INET6) and not _is_local(address[0])


def _no_external_connect(sock: socket.socket, address):
    if _leaves_this_machine(sock, address):
        raise ConnectionRefusedError(errno.ECONNREFUSED, f"blocked by tests/conftest.py: {address[0]!r}")
    return _real_connect(sock, address)


def _no_external_connect_ex(sock: socket.socket, address) -> int:
    if _leaves_this_machine(sock, address):
        return errno.ECONNREFUSED
    return _real_connect_ex(sock, address)


socket.getaddrinfo = _no_external_dns
socket.socket.connect = _no_external_connect
socket.socket.connect_ex = _no_external_connect_ex


# Every httpx/requests client construction builds an SSLContext and re-parses the system CA bundle
# off disk: measured 12.9s across 4232 calls, 3.04ms each, and it was the second-largest single
# entry in a CPU profile of the suite. None of it can matter — the network block above means no test
# reaches a TLS host, so these certificate stores are built and then never used to verify anything.
_real_load_verify_locations = ssl.SSLContext.load_verify_locations


def _skip_ca_bundle(self, cafile=None, capath=None, cadata=None):
    return None


ssl.SSLContext.load_verify_locations = _skip_ca_bundle


# A module named like this tests the migrations themselves. It must build a schema the real way: in a
# database already at head, "upgrade to the revision before mine" runs nothing and the test cannot fail.
# `test_migration_0098/99/100` did exactly that while only some of these files were listed by name.
_MIGRATION_TEST_PREFIX = "test_migration"


@pytest.fixture(scope="session")
def _schema_template(tmp_path_factory) -> Path:
    """One migrated SQLite database per xdist worker, built once and copied from thereafter."""
    from shortlist.server.db.session import run_migrations

    d = tmp_path_factory.mktemp("schema-template")
    run_migrations(d)
    return d / "shortlist.db"


@pytest.fixture(autouse=True)
def _preseed_schema(request: pytest.FixtureRequest) -> None:
    """Hand each test a database already at head, so `run_migrations` has nothing to do.

    Over a thousand fixtures per run call `run_migrations(tmp_path)`, and each rebuilt every revision
    from scratch: 80.8ms measured, ~60% of the suite's wall-clock once xdist contention on the
    resulting disk I/O is counted. Copying a template instead takes run_migrations to 7.3ms — the
    real function still runs, still opens the database, still checks; it just finds head already
    stamped and returns.

    Nothing is patched, so a test that builds its schema some other way is unaffected, and the
    migration chain is still executed for real once per worker (a broken revision fails here).
    Files named `test_migration*.py` are opted out. Elsewhere, opt out with
    `@pytest.mark.real_migrations` when a test needs an empty config dir.
    """
    if request.node.get_closest_marker("real_migrations"):
        return
    if request.node.path.name.startswith(_MIGRATION_TEST_PREFIX):
        return
    # Autouse dependencies forced a 600 KiB database copy even for pure engine tests.
    # Resolve lazily so only tests already requesting a directory pay for an isolated copy.
    if "tmp_path" not in request.fixturenames:
        return
    tmp_path: Path = request.getfixturevalue("tmp_path")
    template: Path = request.getfixturevalue("_schema_template")
    shutil.copyfile(template, tmp_path / "shortlist.db")


@pytest.fixture(autouse=True)
def _background_services(request: pytest.FixtureRequest):
    """Test apps start without the scheduler and playback listener unless the test is marked
    `background_services`: they cost startup time and race with the test's own queries."""
    from tests import shared_app

    shared_app.background_services = request.node.get_closest_marker("background_services") is not None
    yield
    shared_app.background_services = False


@pytest.fixture(autouse=True)
def _reset_shared_apps():
    """Hand the worker's shared app (`tests.shared_app`) to the next test as `create_app` left it."""
    yield
    from tests.shared_app import reset_shared_apps

    reset_shared_apps()


@pytest.fixture(autouse=True)
def _forget_scanned_libraries():
    """Library scans are memoised in the process; one test's library must not answer another's."""
    from shortlist.server.services.themes import library_index

    def forget() -> None:
        with library_index._memo_lock:
            library_index._memo.clear()

    forget()
    yield
    forget()


@pytest.fixture(autouse=True)
def _fresh_report_cache():
    """The dashboard report is cached per process; every test starts (and ends) with it empty."""
    from shortlist.server.services.report_cache import invalidate_report_cache

    invalidate_report_cache()
    yield
    invalidate_report_cache()


@pytest.fixture(autouse=True)
def _no_retry_backoff_waits(monkeypatch):
    """Keep every retry ATTEMPT, drop the wall-clock WAIT between them.

    The clients retry unreachable hosts on a real clock: ``plex_pms``'s urllib3 adapter waits
    0s+3s+6s per exhausted request, and ``http_retry`` waits ~1s+2s. Tests point at hostnames that
    do not resolve (``http://pms:32400`` and friends), so any test reaching a client pays the full
    backoff for nothing — measured at 22% of total suite wall-clock, and it lands hardest under
    xdist, where a sleeping worker is a worker not running tests.

    Only the sleeps go. Attempt counts, ordering and every assertion about retry behaviour are
    unchanged, and ``time.sleep`` is still called (with 0), so the tests that COUNT backoffs still
    see them. A test that needs real waits overrides this with its own ``monkeypatch``, which is
    applied after this fixture and therefore wins.

    ``_backoff`` is patched rather than ``BASE_BACKOFF_S``: ``_send`` binds that constant as a
    default argument at import time, so rebinding the module attribute would silently do nothing.
    A server-sent ``Retry-After`` is deliberately left alone — it is asserted by value in
    ``test_http_retry.py``, which stubs its own sleep anyway.
    """
    from urllib3.util.retry import Retry

    from shortlist.engine.clients import http_retry

    monkeypatch.setattr(Retry, "sleep", lambda self, response=None: None, raising=False)
    monkeypatch.setattr(Retry, "sleep_for_retry", lambda self, response=None: False, raising=False)
    monkeypatch.setattr(http_retry, "_backoff", lambda attempt, base, cap: 0.0)


@pytest.fixture
def engine_config() -> EngineConfig:
    # No share-filter waits: the engine defaults are the real server's 30 s flush gap and 45 s apply wait.
    return EngineConfig(
        row_size=5, min_history=3, candidates_pre_rank=10, max_seeds=10, filter_flush_gap_s=0.0, filter_apply_wait_s=0.0
    )


@pytest.fixture
def snapshot_store() -> MemorySnapshotStore:
    return MemorySnapshotStore()


@pytest.fixture
def mock_plextv():
    """plex.tv client mock; tests configure .users (list[PlexTvUser]) and inspect .update_user_filters calls."""
    client = MagicMock()
    client.users = []
    client.list_users.side_effect = lambda: client.users
    client.get_user.side_effect = lambda account_id: next(u for u in client.users if u.id == account_id)

    def current_user(account_id):
        # Loud, not None: None means "has left the share", which writes nothing, so a test that forgot to put
        # its account in `.users` would pass every "was not removed" assertion without reaching the code.
        found = next((u for u in client.users if u.id == account_id), None)
        assert found is not None, f"account {account_id} is not in mock_plextv.users"
        return found

    client.current_user.side_effect = current_user
    # Default: the Home roster was read AND covered this account. Tests that model an outage or a
    # partial roster override it — a bare MagicMock would answer truthy and hide both cases.
    client.home_profile_known.return_value = True
    return client


@pytest.fixture
def mock_plex():
    """A real PlexClient whose PlexServer connection (``._server``) is a MagicMock."""
    with patch("shortlist.engine.clients.plex_pms.PlexServer"):
        return PlexClient("http://pms:32400", "token")


@pytest.fixture
def mock_tmdb():
    client = MagicMock()
    client.suggestions.return_value = []
    client.genre_names.return_value = {18: "Drama", 35: "Comedy"}
    return client


@pytest.fixture
def mock_curator():
    curator = MagicMock()
    curator.name = "mock"
    curator.last_tokens = 0
    return curator


def plextv_user(account_id: int, username: str, *, filters: dict | None = None, home: bool = False) -> PlexTvUser:
    base = {"filterAll": "", "filterMovies": "", "filterTelevision": "", "filterMusic": "", "filterPhotos": ""}
    return PlexTvUser(
        id=account_id,
        username=username,
        user_type=UserType.SHARED,
        home=home,
        restricted=False,
        protected=False,
        filters={**base, **(filters or {})},
    )


def fake_media_item(rating_key: int, title: str, tmdb_id: int | None = None, year: int | None = None):
    guids = [SimpleNamespace(id=f"tmdb://{tmdb_id}")] if tmdb_id else []
    return SimpleNamespace(ratingKey=rating_key, title=title, guids=guids, year=year)


@pytest.fixture
def no_share_filter_waits(monkeypatch) -> None:
    """Runs the server starts skip the 30 s flush gap and 45 s apply wait: the fake PMS applies a filter write at once.

    The server builds its run's EngineConfig with the real waits, so every run would take 35-113 s and race the
    jobs a test does not wait for. Autouse in tests/integration and tests/e2e.
    """
    monkeypatch.setattr(
        "shortlist.server.services.runs.context_builder.EngineConfig",
        partial(EngineConfig, filter_flush_gap_s=0.0, filter_apply_wait_s=0.0),
    )
