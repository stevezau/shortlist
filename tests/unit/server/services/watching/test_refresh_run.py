"""One refresh after a watch, from the finished playback to the row on the fake server."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from shortlist.server.db.models import Collection, RowRefresh, Run, User
from shortlist.server.services.runs.service import RunService
from shortlist.server.services.settings.secrets import SecretBox
from shortlist.server.services.sse import EventBus
from shortlist.server.services.watching import refresh
from tests.integration.engine.contents_only_support import CODES, ROWS, BuiltServer
from tests.integration.engine.engine_vs_fake_support import _fake_servers as _fake_servers
from tests.integration.engine.engine_vs_fake_support import clients, engine_ctx
from tests.integration.engine.engine_vs_fake_support import fakes as fakes


def test_a_finished_film_leaves_the_persons_row_and_is_recorded(fakes, threaded_sessions, tmp_path, monkeypatch):
    server = BuiltServer(fakes, [ROWS["hand_sorted"]])
    [row_before] = [c for c in server.rows("shortlist_sarah") if c.section_id == 1]
    finished = server.state.members(row_before)[0]
    movie = server.state.movies[finished]
    with threaded_sessions() as session:
        session.add(User(plex_account_id=201, username="sarah", slug="sarah", user_type="shared", enabled=True))
        session.add(
            Collection(
                slug="picked",
                name="picked",
                enabled=True,
                triggers=[{"event": "finished_film", "genres": [], "libraries": []}],
            )
        )
        session.commit()
    service = RunService(threaded_sessions, EventBus(), SecretBox(tmp_path))

    def build_context(*, dry_run, plex_only=False, **_):
        plex, plextv = clients(server.state, server.pms_url)
        ctx = engine_ctx(server.state, plex, plextv, server.config)
        ctx.group_codes = dict(CODES)
        return ctx

    monkeypatch.setattr(service, "build_context", build_context)
    facts = {"section_key": "1", "tmdb_id": movie.tmdb_id, "title": movie.title, "year": movie.year, "genres": ""}
    monkeypatch.setattr(
        RunService, "library_table", SimpleNamespace(get=lambda keys: [SimpleNamespace(**facts)]), raising=False
    )
    state = SimpleNamespace(sessions=threaded_sessions, run_service=service, secrets=None, scheduler=None)

    async def go() -> None:
        refresh.decide(
            state,
            {
                "account_id": 201,
                "rating_key": finished,
                "show_rating_key": None,
                "media_type": "movie",
                "at": (datetime.now(UTC) - timedelta(minutes=2)).isoformat(),
            },
        )
        await refresh.tick(state)
        await asyncio.gather(*service._tasks)

    asyncio.run(go())

    with threaded_sessions() as session:
        run = session.query(Run).one()
        entry = session.query(RowRefresh).one()
        assert (run.trigger, run.status) == ("watch", "ok"), run.stats
        assert (entry.status, entry.removed >= 1) == ("done", True), entry.cause
    server.assert_only_contents_written()
    assert finished not in server.state.members(server.state.collections[row_before.rating_key])
