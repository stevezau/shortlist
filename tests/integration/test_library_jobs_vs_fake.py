"""`library.index` and `library.update` through the job queue, against the fake PMS."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from plexapi.library import LibrarySection

from shortlist.engine.library.embedder import EmbedderError
from shortlist.engine.library.table import LibraryTable
from shortlist.engine.models import EngineConfig
from shortlist.server.db.models import Job, User, WatchlistTitle
from shortlist.server.db.session import make_engine, make_session_factory, run_migrations
from shortlist.server.services import jobs
from shortlist.server.services.library import index, live
from shortlist.server.services.requests import title_state
from shortlist.server.settings_store import SettingsStore
from tests.db_helpers import disposing_engine
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import clients
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


class FakeEmbedder:
    def __init__(self) -> None:
        self.why: str | None = None
        self.error: Exception | None = None
        self.most: int | None = None  # texts per pass, as a time limit would

    def why_not(self) -> str | None:
        return self.why

    def embed(self, texts, *, query=False, on_batch=None, stop_after_s=None) -> list[bytes]:
        if self.error:
            raise self.error
        vectors = [hashlib.sha256(text.encode()).digest() * 16 for text in texts[: self.most]]
        if on_batch:
            on_batch(vectors)
        return vectors


@pytest.fixture
def sessions(tmp_path):
    run_migrations(tmp_path)
    with disposing_engine(make_engine(tmp_path)) as engine:
        yield make_session_factory(engine)


@pytest.fixture
def server(fakes, sessions, tmp_path):
    state, pms_url, _ = fakes
    plex = clients(state, pms_url)[0]
    table = LibraryTable(tmp_path / "library.db")
    embedder = FakeEmbedder()

    def build_context(**_kwargs):
        return SimpleNamespace(plex=plex, library_table=table, config=EngineConfig())

    service = SimpleNamespace(build_context=build_context, embedder=embedder, library_table=table)
    app_state = SimpleNamespace(sessions=sessions, run_service=service)
    return SimpleNamespace(state=state, plex=plex, table=table, embedder=embedder, app=app_state)


def run(server, kind: str, payload: dict | None = None) -> Job:
    job_id = jobs.enqueue(server.app.sessions, kind, payload)
    asyncio.run(jobs.run_pending(server.app))
    with server.app.sessions() as session:
        return session.get(Job, job_id)


def waiting(server) -> int:
    with server.app.sessions() as session:
        return session.query(Job).filter_by(kind="library.index", status="queued").count()


def held(server) -> int:
    return len(server.state.movies) + len(server.state.shows)


def set_similarity(server, on: bool) -> None:
    with server.app.sessions() as session:
        SettingsStore(session).set("library.similarity", on)


def test_an_index_lists_every_library_and_reads_every_title(server):
    job = run(server, "library.index")

    assert job.status == "done", job.error
    assert job.detail == f"{held(server)} titles in 2 libraries"
    assert server.table.counts().ready == server.table.counts().titles == held(server)
    assert waiting(server) == 0
    assert (
        index.status(server.app).items()
        >= {
            "enabled": True,
            "titles": held(server),
            "ready": held(server),
            "problem": None,
        }.items()
    )


def test_a_title_swapped_for_another_while_nobody_listened_is_found_by_the_next_index(server, fakes):
    run(server, "library.index")
    section = next(s for s in server.state.sections.values() if s.type == "movie")
    film = next(iter(server.state.movies.values()))
    film.title = "Arrived While The Connection Was Down"

    run(server, "library.index")
    assert not server.table.by_name(film.title)  # nothing Plex reports has moved

    section.content_changed_at = 7
    # Every job connects anew; this harness shares one client, which remembers its first answer.
    fresh = SimpleNamespace(plex=clients(*fakes[:2])[0], library_table=server.table, config=EngineConfig())
    server.app.run_service.build_context = lambda **_kwargs: fresh
    run(server, "library.index")
    assert [row.title for row in server.table.by_name(film.title)] == [film.title]


def test_a_read_that_runs_out_of_time_queues_itself_until_it_is_done(server):
    server.embedder.most = held(server) - 10

    job = run(server, "library.index")

    assert job.detail == f"{held(server)} titles in 2 libraries; 10 still to read"
    assert waiting(server) == 1

    asyncio.run(jobs.run_pending(server.app))

    assert server.table.counts().ready == held(server)
    assert waiting(server) == 0


def test_a_read_that_gets_nowhere_does_not_queue_itself(server):
    server.embedder.most = 0

    run(server, "library.index")

    assert waiting(server) == 0


@pytest.mark.parametrize(
    ("why", "error", "problem"),
    [
        ("The model files are missing.", None, "The model files are missing."),
        (None, EmbedderError("worker died"), index.VECTORS_FAILED),
    ],
)
def test_the_libraries_are_still_listed_when_vectors_cannot_be_made(server, why, error, problem):
    server.embedder.why, server.embedder.error = why, error

    job = run(server, "library.index")

    assert job.status == "done", job.error
    assert job.detail.endswith(f". {problem}")
    assert server.table.counts().titles == held(server)
    assert index.status(server.app)["problem"] == problem


def test_a_later_good_read_clears_the_problem(server):
    server.embedder.error = EmbedderError("worker died")
    run(server, "library.index")
    server.embedder.error = None

    run(server, "library.index")

    assert index.status(server.app)["problem"] is None


def test_a_failed_library_job_shows_in_the_status(server):
    with server.app.sessions() as session:
        session.add(Job(kind="library.update", payload={}, status="failed"))
        session.commit()

    assert index.status(server.app)["problem"] == index.READ_FAILED


def test_a_read_that_will_be_tried_again_says_so_until_it_works(server):
    with server.app.sessions() as session:
        session.add(Job(kind="library.index", payload={}, status="queued", attempts=1, error="HTTP 503"))
        session.commit()

    assert index.status(server.app)["problem"] == index.RETRYING

    with server.app.sessions() as session:
        session.query(Job).update({"status": "done", "error": None})
        session.commit()
    assert index.status(server.app)["problem"] is None


def test_switched_off_lists_the_libraries_and_makes_no_vectors(server):
    set_similarity(server, False)
    server.embedder.why = "The model files are missing."

    job = run(server, "library.index")

    assert job.detail == f"{held(server)} titles in 2 libraries"
    status = index.status(server.app)
    assert (status["enabled"], status["titles"], status["ready"], status["problem"]) == (False, held(server), 0, None)


def test_an_update_removes_a_title_plex_no_longer_has_and_reads_a_changed_one(server):
    run(server, "library.index")
    server.state.movies.pop(101)
    server.state.movies[102].title = "A Different Name"
    before = server.table.counts().titles

    job = run(server, "library.update", {"sections": {"1": [101, 102], "99": [5]}})

    assert job.status == "done", job.error
    assert job.detail == "Updated 2 titles"
    assert server.table.counts().titles == before - 1
    assert server.table.counts().ready == before - 1
    assert server.table.search("Different")[0].rating_key == 102
    assert 101 not in {row.rating_key for row in server.table.search(limit=100)}


def test_an_update_tells_whoever_waited_for_a_title_that_it_arrived(server):
    server.state.movies[102].file = "/media/films/Awaited/Awaited.mkv"
    run(server, "library.index")
    tmdb_id = server.table.search(server.state.movies[102].title)[0].tmdb_id
    with server.app.sessions() as session:
        session.add(User(id=1, plex_account_id=1, username="alex", slug="alex"))
        session.add(WatchlistTitle(user_id=1, tmdb_id=tmdb_id, media="movie", title="Awaited", arrival="awaited"))
        session.commit()

    run(server, "library.update", {"sections": {"1": [102]}})

    with server.app.sessions() as session:
        assert session.query(WatchlistTitle).one().arrival == "arrived"
        assert session.query(Job).filter_by(kind="email.requests").count() == 1


def test_an_index_told_a_library_changed_lists_it_though_plex_reports_no_change(server):
    run(server, "library.index")
    server.state.movies[102].title = "A Different Name"
    run(server, "library.index")
    assert server.table.search("Different") == []

    run(server, "library.index", {"relist": ["1"]})

    assert server.table.search("Different")[0].rating_key == 102


def test_an_update_of_libraries_the_table_does_not_hold_reads_nothing(server):
    job = run(server, "library.update", {"sections": {"99": [5]}})

    assert job.detail == "Nothing to update"


def test_a_title_in_a_library_made_since_queues_a_read_of_every_library(server):
    run(server, "library.index")
    server.table.drop_sections({"1"})  # library 2 is now one the table has never seen

    job = run(server, "library.update", {"sections": {"2": [201]}})
    asyncio.run(jobs.run_pending(server.app))

    assert job.detail == "Reading 1 new library"
    assert server.table.section_keys() == {"1", "2"}
    assert waiting(server) == 0


def test_an_update_interrupted_by_a_restart_runs_again(server):
    run(server, "library.index")
    server.state.movies.pop(101)
    live.queue_update(server.app.sessions, {"1": [101]})
    with server.app.sessions() as session:
        session.query(Job).filter_by(kind="library.update").one().status = "running"
        session.commit()

    jobs.recover_stale(server.app.sessions, boot=True)
    asyncio.run(jobs.run_pending(server.app))

    assert server.table.counts().titles == held(server)


def test_the_fake_answers_id_like_plex_does(server):
    films = next(section for section in server.plex.sections() if section.type == "movie")

    found = server.plex.library_items(films, [102, 101, 301, 99999])

    assert sorted(int(item._data.get("ratingKey")) for item in found) == [101, 102]


def test_index_reads_ratings_and_queues_again_only_while_progressing(server, monkeypatch):
    film = next(iter(server.state.movies.values()))
    film.ratings = [("imdb://image.rating", 8.3, "audience")]
    read = index.reader.read_ratings
    monkeypatch.setattr(
        index.reader, "read_ratings", lambda *args, **kwargs: read(*args, **kwargs, limit=held(server) - 10)
    )

    run(server, "library.index")

    assert server.table.by_name(film.title)[0].imdb == 8.3
    assert waiting(server) == 1
    asyncio.run(jobs.run_pending(server.app))
    assert server.table.unrated(0) == []
    assert waiting(server) == 0

    def fail(_keys):
        raise RuntimeError("HTTP 500")

    server.table.path.unlink()
    monkeypatch.setattr(server.plex, "title_ratings", fail)
    job = run(server, "library.index")

    assert job.status == "done", job.error
    assert job.detail.endswith(f". {index.RATINGS_FAILED}")
    assert "problem" not in job.result or job.result["problem"] is None
    assert waiting(server) == 0


def test_a_genre_the_listing_leaves_out_can_be_filtered_by(server):
    server.state.movies[102].genres = ["Action", "Adventure", "Horror"]
    server.state.movies[102].countries = ["France", "Spain", "Malta"]

    run(server, "library.index")

    assert [row.rating_key for row in server.table.search(genres=["Horror"])] == [102]
    assert [row.rating_key for row in server.table.search(countries=["Malta"])] == [102]

    server.state.movies[102].genres = ["Action", "Adventure", "Family"]
    run(server, "library.update", {"sections": {"1": [102]}})

    assert [row.rating_key for row in server.table.search(genres=["Family"])] == [102]
    assert server.table.search(genres=["Horror"]) == []


def test_update_reads_a_new_titles_ratings(server):
    run(server, "library.index")
    server.state.movies[102].ratings = [("imdb://image.rating", 6.4, "audience")]

    run(server, "library.update", {"sections": {"1": [102]}})

    assert server.table.get([102])[0].imdb == 6.4


def connect(server) -> None:
    """A live connection that has just come up and loses nothing."""
    server.app.watch_stream = SimpleNamespace(library_followed_since=datetime.now(UTC))


def add_job(server, kind: str, status: str) -> int:
    ended = datetime.now(UTC) if status in ("done", "failed") else None
    with server.app.sessions() as session:
        job = Job(kind=kind, payload={}, status=status, finished_at=ended)
        session.add(job)
        session.commit()
        return job.id


class TestFollowingPlex:
    def test_a_check_since_the_connection_came_up_is_needed(self, server):
        assert not index.is_followed(server.app)  # no listener at all
        run(server, "library.index")
        connect(server)
        assert not index.is_followed(server.app)  # what changed before it came up was never reported

        run(server, "library.index")

        assert index.is_followed(server.app)
        server.app.watch_stream.library_followed_since = None
        assert not index.is_followed(server.app)

    @pytest.mark.parametrize("kind", ["library.index", "library.update"])
    @pytest.mark.parametrize(
        ("status", "followed"), [("queued", False), ("running", False), ("failed", False), ("done", True)]
    )
    def test_a_later_library_job_must_have_finished_well(self, server, kind, status, followed):
        connect(server)
        run(server, "library.index")
        add_job(server, kind, status)

        assert index.is_followed(server.app) is followed

    def test_a_good_check_makes_up_for_an_update_that_failed_before_it(self, server):
        connect(server)
        add_job(server, "library.update", "failed")
        run(server, "library.index")

        assert index.is_followed(server.app)

    def test_an_update_that_waited_behind_the_check_and_then_failed_counts(self, server):
        """Changes Plex reported during the check were added to it."""
        connect(server)
        update = add_job(server, "library.update", "queued")
        run(server, "library.index")
        asyncio.run(jobs.run_pending(server.app))  # the two take turns
        assert index.is_followed(server.app)
        with server.app.sessions() as session:
            job = session.get(Job, update)
            job.status, job.finished_at = "failed", datetime.now(UTC)
            session.commit()

        assert not index.is_followed(server.app)

    def test_what_plex_reported_is_answered_without_listing_a_library(self, server, fakes, monkeypatch):
        connect(server)
        run(server, "library.index")
        gone, kept = (("movie", server.state.movies[key].tmdb_id) for key in (101, 102))
        server.state.movies.pop(101)
        run(server, "library.update", {"sections": {"1": [101]}})
        # A new client, as every job has: it sees the library is not as it was when it was listed.
        fresh = SimpleNamespace(plex=clients(*fakes[:2])[0], library_table=server.table, config=EngineConfig())
        server.app.run_service.build_context = lambda **_kwargs: fresh
        listed, read = [], LibrarySection.all
        monkeypatch.setattr(LibrarySection, "all", lambda section: listed.append(section.key) or read(section))

        assert index.is_followed(server.app)
        assert title_state.owned_titles(server.app, [gone, kept], followed=True) == {kept}
        assert listed == []

        assert title_state.owned_titles(server.app, [gone, kept]) == {kept}
        assert listed == [1]
