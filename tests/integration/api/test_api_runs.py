"""API contract tests: triggering and reading engine runs."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from shortlist.server.db.models import User
from tests.integration.api.api_runs_support import add_run, pick_row, wait_for_run

# The exact key set each response carries, spelled out. Every response model allows extra keys
# (server/schema_base.py), so these prove that each required key is present and that no undeclared one was
# added. A model default fills a key the handler forgot, so the tests that care assert the value too.
RUN_SUMMARY_KEYS = {
    "id",
    "trigger",
    "started_at",
    # When the engine actually began, as opposed to when the row was created. None for a run that
    # never left the queue — which is how "waited 9 minutes then cancelled" is told apart from
    # "worked for 9 minutes".
    "began_at",
    "finished_at",
    "status",
    "dry_run",
    "stats",
    "error",
    "promotion_blockers",
    # What the run measured about who can see whose rows. None when it did not measure.
    "privacy",
}
RUN_DETAIL_KEYS = RUN_SUMMARY_KEYS | {"users", "shared_rows", "web_share"}
RUN_USER_KEYS = {
    "username",
    "display_name",
    "slug",
    "status",
    "error",
    "shareable_error",
    "reason",
    "duration_ms",
    "llm_tokens",
    "llm_tokens_by_step",
    "exa_searches",
    "diff",
    "picks",
    "breakdown",
    "has_trace",
    "rows_considered",
    "cost",
    "exclusions_skipped",
    "empty_reasons",
}
#: A shared row's entry. Same field set as a user's minus the three user fields, plus the row's own
#: slug and its title as rendered at run time. `cost` is per-person only — a shared row belongs to
#: nobody, so there is no "this person" to attribute it to.
RUN_SHARED_ROW_KEYS = (
    RUN_USER_KEYS
    - {"username", "display_name", "slug", "rows_considered", "cost", "exclusions_skipped", "empty_reasons"}
) | {
    "collection_slug",
    "row_title",
}
PICK_KEYS = {
    "rank",
    "title",
    "reason",
    "rating_key",
    "seed_title",
    "sources",
    "affinity",
    "year",
    "rating",
    # The score the row was sorted on and its source, so a "Highest rated" row reads in order.
    "rating_source",
    "order_rating",
    "order_rating_source",
}
TRACE_KEYS = {"username", "display_name", "status", "error", "reason", "trace", "breakdown", "requests"}
TRACE_REQUEST_KEYS = {"status", "detail", "arr_slug", "excluded"}
RUN_LOG_KEYS = {"seq", "ts", "run_id", "user", "stage", "counts", "reason", "level"}
RUNS_SUMMARY_KEYS = {"total", "ok", "error", "last_finished", "last_status", "warned", "newest_warned", "unresolved"}


class TestRunsApi:
    def test_empty_list_then_trigger(self, client: TestClient):
        assert client.get("/api/runs").json() == []
        r = client.post("/api/runs", json={"dry_run": True})
        assert r.status_code == 202
        assert set(r.json()) == {"run_id"}
        run_id = r.json()["run_id"]
        # The run fails fast (Plex unconfigured), but must exist and finish.
        wait_for_run(client, run_id)
        runs = client.get("/api/runs").json()
        assert runs[0]["id"] == run_id
        assert runs[0]["status"] == "error"  # no plex configured in this app instance
        assert set(runs[0]) == RUN_SUMMARY_KEYS
        detail = client.get(f"/api/runs/{run_id}")
        assert detail.status_code == 200
        assert set(detail.json()) == RUN_DETAIL_KEYS

    def test_a_skipped_users_reason_reaches_the_run_detail_without_looking_like_a_failure(self, client: TestClient):
        """The whole point of `reason` (issue #3): "skipped" has to explain itself in the UI. It is
        carried SEPARATELY from `error` because the run page counts every non-null error as a failed
        user — so a skip must arrive with a reason and a null error."""
        from shortlist.server.db.models import RunUser

        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
            run = add_run(session)
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user_id,
                    status="skipped",
                    reason="There are no per-person rows to build.",
                )
            )
            session.commit()
            run_id = run.id

        result = client.get(f"/api/runs/{run_id}").json()["users"][0]

        assert result["status"] == "skipped"
        assert result["reason"] == "There are no per-person rows to build."
        assert result["error"] is None

    def test_a_failure_also_comes_with_its_addresses_masked_for_a_public_report(self, client: TestClient):
        """The run page copies an error into a public GitHub issue; Plex errors carry the request URL."""
        from shortlist.server.db.models import RunSharedRow, RunUser

        error = (
            "BadRequest: (400) http://192.168.1.50:32400/library/sections?X-Plex-Token=abc123def "
            "HTTPConnectionPool(host='pms.example.lan', port=32400) "
            "https://192-168-1-50.0123456789abcdef0123456789abcdef.plex.direct:32400"
        )
        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
            run = add_run(session)
            session.add(RunUser(run_id=run.id, user_id=user_id, status="error", error=error))
            session.add(RunSharedRow(run_id=run.id, collection_slug="popular", status="error", error=error))
            session.commit()
            run_id = run.id

        body = client.get(f"/api/runs/{run_id}").json()

        for result in (body["users"][0], body["shared_rows"][0]):
            assert result["error"] == error, "the owner's own screen keeps the whole message"
            masked = result["shareable_error"]
            for private in ("192.168.1.50", "192-168-1-50", "pms.example.lan", "0123456789abcdef", "abc123def"):
                assert private not in masked
            assert masked.startswith("BadRequest: (400) ")

    def _run_with_a_shared_row(self, client: TestClient, **overrides) -> int:
        """A finished run whose only work was a shared row — the exact shape of live run #37."""
        from shortlist.server.db.models import RunSharedRow

        with client.app.state.sessions() as session:
            run = add_run(session)
            session.add(
                RunSharedRow(
                    run_id=run.id,
                    collection_slug="popular",
                    **{
                        "row_title": "👥 Popular Movies on Home Server",
                        "status": "ok",
                        "diff": {"added": ["Dune"], "removed": []},
                        "picks": [{"rank": 1, "title": "Dune", "reason": "3 people watched it"}],
                        "trace": {"gathers": [{"source": "popular"}]},
                        "breakdown": [{"row_slug": "popular", "library_key": "1"}],
                        **overrides,
                    },
                )
            )
            session.commit()
            return run.id

    def test_a_shared_row_appears_in_the_run_detail_with_every_key(self, client: TestClient):
        """A shared row belongs to no user, so it never appears in `users` — and before it had a
        record of its own, a run whose only work was a shared row rendered as a wall of skipped
        people with its actual output nowhere on screen."""
        run_id = self._run_with_a_shared_row(client)

        body = client.get(f"/api/runs/{run_id}").json()

        assert body["users"] == [], "a shared row is nobody's — it must not be faked into the people list"
        assert len(body["shared_rows"]) == 1
        row = body["shared_rows"][0]
        assert set(row) == RUN_SHARED_ROW_KEYS
        assert row["collection_slug"] == "popular"
        assert row["row_title"] == "👥 Popular Movies on Home Server"
        assert [p["title"] for p in row["picks"]] == ["Dune"]
        assert set(row["picks"][0]) == PICK_KEYS, (
            "picks come from a JSON column nothing validates — a partial one must be filled in on "
            "read, not fail response validation and 500 the whole run page"
        )
        assert row["has_trace"] is True, "the trace flag is what puts a Trace link on the row"

    def test_a_shared_rows_trace_is_served_like_a_users(self, client: TestClient):
        """Same response model as the per-user trace so one view renders both: a shared row runs the
        same pipeline minus the per-person history stage. Its TITLE stands in for the person."""
        run_id = self._run_with_a_shared_row(client)

        body = client.get(f"/api/runs/{run_id}/rows/popular/trace").json()

        assert set(body) == TRACE_KEYS, "the trace view reads one shape — a fork here would need a second view"
        assert body["display_name"] == "👥 Popular Movies on Home Server"
        assert body["trace"] == {"gathers": [{"source": "popular"}]}
        assert client.get(f"/api/runs/{run_id}/rows/nope/trace").status_code == 404

    def test_a_shared_rows_trace_lists_picks_by_rank_whatever_order_they_went_to_plex(self, client: TestClient):
        shuffled = [{"rank": rank, "title": f"Title {rank}"} for rank in (3, 1, 2)]
        run_id = self._run_with_a_shared_row(
            client, breakdown=[{"row_slug": "popular", "library_key": "1", "picks": shuffled}]
        )

        body = client.get(f"/api/runs/{run_id}/rows/popular/trace").json()

        assert [pick["rank"] for pick in body["breakdown"][0]["picks"]] == [1, 2, 3]

    def test_a_legacy_run_reports_no_shared_rows_rather_than_failing(self, client: TestClient):
        """Nothing is backfilled: a run recorded before this existed keeps exactly what it had. The
        key must still be present and empty, so the UI can say "not recorded for this run" instead of
        the page losing a field it renders around."""
        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            run = Run(trigger="manual", status="ok")
            session.add(run)
            session.commit()
            run_id = run.id

        assert client.get(f"/api/runs/{run_id}").json()["shared_rows"] == []

    def test_clearing_run_history_takes_the_shared_rows_with_it(self, client: TestClient):
        """`run_shared_rows.run_id` is a real FK and `PRAGMA foreign_keys` is ON, so a bulk delete
        that forgot this table would either strand the rows or fail the whole clear. A bulk ORM
        delete does not cascade in Python — the same reason the log lines are deleted explicitly."""
        from shortlist.server.db.models import Run, RunSharedRow

        run_id = self._run_with_a_shared_row(client)

        assert client.delete("/api/runs").status_code == 200
        with client.app.state.sessions() as session:
            assert session.query(Run).count() == 0
            assert session.query(RunSharedRow).filter_by(run_id=run_id).count() == 0

    def test_run_detail_carries_every_key_for_a_finished_and_a_still_pending_user(self, client: TestClient):
        """Both branches of the users list — the people the run has finished, and the ones it hasn't
        started yet (synthesised from `stats.expected_users` so the page can pre-populate mid-run) —
        must carry the SAME keys, and every one of them: a key missing from one branch only is the
        hardest version of this bug to see."""
        from shortlist.server.db.models import Run, RunUser

        with client.app.state.sessions() as session:
            done = session.query(User).filter_by(slug="sarah").first()
            run = Run(
                trigger="manual",
                status="running",
                # mike has not been reached yet; sarah has.
                stats={"expected_users": [{"username": "mike", "display_name": "Mike", "slug": "mike"}]},
            )
            session.add(run)
            session.flush()
            session.add(RunUser(run_id=run.id, user_id=done.id, status="ok", duration_ms=1200, llm_tokens=42))
            session.add(
                pick_row(
                    run,
                    done.id,
                    1,
                    title="Dune",
                    rating_key=501,
                    reason="because you watched Arrival",
                    seed_title="Arrival",
                    sources="tmdb_similar",
                    affinity=0.5,
                    year=2021,
                    rating=8.4,
                )
            )
            session.commit()
            run_id = run.id

        body = client.get(f"/api/runs/{run_id}").json()

        assert set(body) == RUN_DETAIL_KEYS
        by_slug = {u["slug"]: u for u in body["users"]}
        assert set(by_slug) == {"sarah", "mike"}
        assert set(by_slug["sarah"]) == RUN_USER_KEYS
        assert set(by_slug["mike"]) == RUN_USER_KEYS, "a pending user is the same shape, not a subset"
        assert by_slug["mike"]["status"] == "pending"
        pick = by_slug["sarah"]["picks"][0]
        assert set(pick) == PICK_KEYS
        assert (pick["rating_key"], pick["year"], pick["rating"]) == (501, 2021, 8.4)

    def test_run_detail_carries_per_row_cost(self, client: TestClient):
        """`RunUser.cost` (Task 5/6) is a nullable JSON blob — this proves it survives serialization
        untouched: exact row durations, and which rows shared a pool."""
        from shortlist.server.db.models import RunUser

        with client.app.state.sessions() as session:
            user = session.query(User).filter_by(slug="sarah").first()
            run = add_run(session)
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user.id,
                    status="ok",
                    duration_ms=1200,
                    llm_tokens=42,
                    cost={
                        "setup_ms": 300,
                        "rows": {"picked-for-you": {"duration_ms": 12040, "blocked_ms": 40}},
                        "pools": [
                            {
                                "label": "similar-titles",
                                "tokens": 500,
                                "exa_searches": 2,
                                "duration_ms": 900,
                                "rows": ["picked-for-you"],
                            }
                        ],
                    },
                )
            )
            session.commit()
            run_id = run.id

        body = client.get(f"/api/runs/{run_id}").json()
        user_out = body["users"][0]
        assert user_out["cost"]["rows"]["picked-for-you"]["duration_ms"] == 12040
        assert user_out["cost"]["pools"][0]["rows"] == ["picked-for-you"]

    def test_run_detail_reports_null_cost_for_a_legacy_run(self, client: TestClient):
        """A run recorded before 0069 must say "not recorded", never zero — a `RunUser` row simply
        left with `cost=None`, the same as every row written before the column existed."""
        from shortlist.server.db.models import RunUser

        with client.app.state.sessions() as session:
            user = session.query(User).filter_by(slug="sarah").first()
            run = add_run(session)
            session.add(RunUser(run_id=run.id, user_id=user.id, status="ok", duration_ms=1200, llm_tokens=42))
            session.commit()
            run_id = run.id

        body = client.get(f"/api/runs/{run_id}").json()
        assert body["users"][0]["cost"] is None

    def test_pending_users_report_null_cost(self, client: TestClient):
        """A synthesised pending user must report `cost: null` too, so the payload shape does not
        change mid-run — the same reasoning as every other field on the pending branch."""
        from shortlist.server.db.models import Run, RunUser

        with client.app.state.sessions() as session:
            done = session.query(User).filter_by(slug="sarah").first()
            run = Run(
                trigger="manual",
                status="running",
                # mike has not been reached yet; sarah has.
                stats={"expected_users": [{"username": "mike", "display_name": "Mike", "slug": "mike"}]},
            )
            session.add(run)
            session.flush()
            session.add(RunUser(run_id=run.id, user_id=done.id, status="ok", duration_ms=1200, llm_tokens=42))
            session.commit()
            run_id = run.id

        body = client.get(f"/api/runs/{run_id}").json()
        pending = [u for u in body["users"] if u["status"] == "pending"]
        assert pending and all(u["cost"] is None for u in pending)

    def test_run_detail_shows_the_display_name_not_the_bare_username(self, client: TestClient):
        """The runs view must read a person the same way the Users page does — nickname → Tautulli
        friendly name → username (User.display_name). The bug: it only emitted `username`, so a
        Tautulli friendly name populated after the run still showed the raw Plex login (a large production server)."""
        from shortlist.server.db.models import RunUser

        with client.app.state.sessions() as session:
            user = session.query(User).first()
            user.nickname = ""  # no owner override — the Tautulli name should win
            user.friendly_name = "Joe - Sam's Mate"
            run = add_run(session)
            session.add(RunUser(run_id=run.id, user_id=user.id, status="ok"))
            session.commit()
            run_id, raw_username = run.id, user.username

        result = client.get(f"/api/runs/{run_id}").json()["users"][0]

        assert result["username"] == raw_username  # still carried, for search + avatar
        assert result["display_name"] == "Joe - Sam's Mate"

    def test_the_run_page_gets_provenance_on_the_breakdown_it_actually_renders(self, client: TestClient):
        """The run page renders the stored `breakdown` blob, NOT the picks list — so provenance
        added to the picks table alone was invisible on the one screen built to answer "why was
        this picked?". Backfilled from the picks rows so existing runs explain themselves too,
        instead of staying blank until they are rebuilt."""
        from shortlist.server.db.models import RunUser

        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
            run = add_run(session)
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user_id,
                    status="ok",
                    # A blob written before provenance existed: picks without sources/affinity.
                    breakdown=[
                        {
                            "row_slug": "picked",
                            "row_title": "Picked",
                            "library_key": "1",
                            "picks": [{"rank": 1, "title": "Torchwood", "tmdb_id": 55, "media_type": "show"}],
                        }
                    ],
                )
            )
            session.add(
                pick_row(
                    run,
                    user_id,
                    55,
                    media_type="show",
                    rating_key=1,
                    title="Torchwood",
                    sources="tmdb_similar",
                    affinity=0.28,
                )
            )
            session.commit()
            run_id = run.id

        entry = client.get(f"/api/runs/{run_id}").json()["users"][0]["breakdown"][0]["picks"][0]

        assert entry["sources"] == ["tmdb_similar"]
        assert entry["affinity"] == 0.28
        # The artwork key travels with it. Without this every pick on the run page drew a
        # placeholder tile, on every install — the breakdown blob simply never carried the field,
        # and a missing poster reads as a title with no artwork rather than as a bug.
        assert entry["rating_key"] == 1

    def test_a_breakdown_pick_with_no_matching_row_is_left_alone(self, client: TestClient):
        """Never invent provenance: a pick the picks table doesn't know about stays blank, which the
        UI renders as nothing rather than as a confident claim."""
        from shortlist.server.db.models import RunUser

        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
            run = add_run(session)
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user_id,
                    status="ok",
                    breakdown=[
                        {
                            "row_slug": "picked",
                            "library_key": "1",
                            "picks": [{"rank": 1, "title": "Unknown", "tmdb_id": 999, "media_type": "movie"}],
                        }
                    ],
                )
            )
            session.commit()
            run_id = run.id

        entry = client.get(f"/api/runs/{run_id}").json()["users"][0]["breakdown"][0]["picks"][0]

        assert "sources" not in entry or entry["sources"] == []

    def test_the_trace_endpoint_carries_the_error_and_the_delivered_ending(self, client: TestClient):
        """The trace page must be able to explain a FAILED person and show what each library's row
        ended up with — so the trace endpoint returns `error`/`reason` and the per-library breakdown
        (the delivered ending of the flow), not just the partial stage trace."""
        from shortlist.server.db.models import RunUser

        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
            run = add_run(session)
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user_id,
                    status="error",
                    error="RuntimeError: every candidate source failed",
                    trace={"history": {"total": 3, "recent": [], "watched_movies": 3, "watched_shows": 0}},
                    breakdown=[
                        {
                            "row_slug": "picked",
                            "row_title": "Picked",
                            "library_key": "1",
                            "library_title": "Movies",
                            "picks": [{"rank": 1, "title": "Dune", "tmdb_id": 55, "media_type": "movie"}],
                        }
                    ],
                )
            )
            session.add(pick_row(run, user_id, 55, rating_key=1, title="Dune", sources="tmdb_similar", affinity=0.9))
            session.commit()
            run_id = run.id

        payload = client.get(f"/api/runs/{run_id}/users/{user_id}/trace").json()

        assert set(payload) == TRACE_KEYS
        assert payload["status"] == "error"
        assert "every candidate source failed" in payload["error"]
        # The delivered ending is present and provenance-enriched from the picks table.
        assert payload["breakdown"][0]["library_title"] == "Movies"
        assert payload["breakdown"][0]["picks"][0]["sources"] == ["tmdb_similar"]

    def test_the_trace_lists_picks_by_rank_whatever_order_they_went_to_plex(self, client: TestClient):
        from shortlist.server.db.models import RunUser

        shuffled = [{"rank": rank, "title": f"Title {rank}"} for rank in (3, 1, 2)]
        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
            run = add_run(session)
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user_id,
                    status="ok",
                    breakdown=[{"row_slug": "picked", "library_key": "1", "picks": shuffled}],
                )
            )
            session.commit()
            run_id = run.id

        body = client.get(f"/api/runs/{run_id}/users/{user_id}/trace").json()

        assert [pick["rank"] for pick in body["breakdown"][0]["picks"]] == [1, 2, 3]

    def test_the_trace_only_carries_request_outcomes_for_titles_it_mentions(self, client: TestClient):
        """The overlay used to be built from `SELECT * FROM request_candidates` — the WHOLE inbox,
        for one person's page, on a table that only grows (every night adds the titles no library
        held). Everything the overlay never looked up was then thrown away.

        Scoped to the tmdb ids this trace actually mentions, so the page still gets every outcome it
        can render and nothing else.
        """
        from shortlist.server.db.models import RequestCandidate, RunUser

        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
            run = add_run(session)
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user_id,
                    status="ok",
                    # Nested two levels deep, which is where the real trace keeps its candidate
                    # returns — the id walk must not depend on a hand-listed set of stage names.
                    trace={"candidates": {"tmdb_similar": {"returns": [{"tmdb_id": 77, "title": "Wanted"}]}}},
                )
            )
            for tmdb_id, title in ((77, "Wanted"), (88, "Somebody else's"), (99, "Nobody's")):
                session.add(
                    RequestCandidate(
                        tmdb_id=tmdb_id, media_type="movie", title=title, status="sent", detail="sent to Radarr"
                    )
                )
            session.commit()
            run_id = run.id

        payload = client.get(f"/api/runs/{run_id}/users/{user_id}/trace").json()

        assert list(payload["requests"]) == ["77:movie"]
        assert set(payload["requests"]["77:movie"]) == TRACE_REQUEST_KEYS
        assert payload["requests"]["77:movie"]["status"] == "sent"

    def test_a_failed_run_exposes_why_not_just_that_it_failed(self, client: TestClient):
        """The reason lived only inside `stats`, which no client read — so a run that failed for a
        run-level reason (a share filter Plex refused) surfaced as a bare "Failed" and the operator
        had to go read container logs (issue #1)."""
        from shortlist.server.db.models import Run

        blocker = "GuestPlex1234 (plex account 12345): plex.tv rejected the share-filter update: HTTP 400"
        with client.app.state.sessions() as session:
            run = Run(
                trigger="manual",
                status="error",
                stats={
                    "users_ok": 1,
                    "users_error": 0,
                    "error": "privacy sync failed",
                    "promotion_blockers": [blocker],
                },
            )
            session.add(run)
            session.commit()
            run_id = run.id

        detail = client.get(f"/api/runs/{run_id}").json()
        listed = next(r for r in client.get("/api/runs").json() if r["id"] == run_id)

        assert detail["error"] == "privacy sync failed"
        assert detail["promotion_blockers"] == [blocker]
        assert listed["error"] == "privacy sync failed"  # the list carries it too

    def test_cancel_a_run_that_isnt_running_returns_409(self, client: TestClient):
        # A run that already finished (or never existed) can't be cancelled — the endpoint says so
        # rather than pretending it stopped something.
        assert client.post("/api/runs/999999/cancel").status_code == 409

    def test_cancelling_a_live_run_answers_that_it_is_stopping(self, client: TestClient, monkeypatch):
        cancelled: list[int] = []

        async def cancel(run_id: int) -> bool:
            cancelled.append(run_id)
            return True

        monkeypatch.setattr(client.app.state.run_service, "cancel_run_off_loop", cancel)

        r = client.post("/api/runs/7/cancel")

        assert r.status_code == 200
        assert r.json() == {"cancelling": True}
        assert cancelled == [7]

    def test_runs_can_be_filtered_to_one_row(self, client: TestClient):
        """?collection=<slug> narrows the list to runs that actually built that row (their picks carry
        its slug), so the Rows page can link a row to its own run history."""
        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            uid = session.query(User).first().id
            built, other = Run(trigger="manual", status="ok"), Run(trigger="manual", status="ok")
            session.add_all([built, other])
            session.flush()
            # Only `built` produced a pick in the "hidden_gems" row.
            session.add(pick_row(built, uid, 1, collection_slug="hidden_gems", title="Dune"))
            session.commit()
            built_id, other_id = built.id, other.id

        filtered = client.get("/api/runs?collection=hidden_gems").json()
        assert [r["id"] for r in filtered] == [built_id]  # only the run that built it
        all_ids = {r["id"] for r in client.get("/api/runs").json()}
        assert {built_id, other_id} <= all_ids  # unfiltered still shows both
        assert client.get("/api/runs?collection=nonexistent").json() == []

    def test_runs_summary_reports_counts(self, client: TestClient):
        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            session.add_all(
                [
                    Run(trigger="manual", status="ok"),
                    # "schedule", not "scheduled" — the scheduler writes the former, and `trigger` is
                    # now a Literal, so a made-up value here would 500 any endpoint that lists it.
                    Run(trigger="schedule", status="ok"),
                    Run(trigger="manual", status="error"),
                ]
            )
            session.commit()

        summary = client.get("/api/runs/summary").json()
        assert set(summary) == RUNS_SUMMARY_KEYS
        assert summary["total"] == 3
        assert summary["ok"] == 2
        assert summary["error"] == 1
        assert summary["last_status"] == "error"  # the newest run
        assert summary["warned"] == 0
        assert summary["newest_warned"] is None

    def test_runs_summary_names_a_failed_run_until_a_later_one_makes_it_good(self, client: TestClient):
        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            session.add(Run(id=1, trigger="schedule", status="error", stats={"error": "503"}))
            session.commit()

        unresolved = client.get("/api/runs/summary").json()["unresolved"]
        assert (unresolved["id"], unresolved["failed"]) == (1, "")
        assert unresolved["alert_id"] in {n["id"] for n in client.get("/api/notifications").json()["notifications"]}

        with client.app.state.sessions() as session:
            session.add(Run(id=2, trigger="manual", status="ok", stats={"users_ok": 3}))
            session.commit()

        summary = client.get("/api/runs/summary").json()
        assert summary["unresolved"] is None
        assert summary["error"] == 1

    def test_runs_summary_says_who_failed_when_the_rest_of_the_run_finished(self, client: TestClient):
        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            session.add(Run(id=1, trigger="schedule", status="error", stats={"users_ok": 3, "users_error": 2}))
            session.commit()

        unresolved = client.get("/api/runs/summary").json()["unresolved"]

        assert (unresolved["failed"], unresolved["alert_id"]) == ("2 people failed", "run-partial-1")

    def test_runs_summary_counts_every_run_that_finished_with_a_privacy_warning(self, client: TestClient):
        from shortlist.server.db.models import Run

        flagged = {"unhideable_rows": {"kid": [5]}}
        with client.app.state.sessions() as session:
            session.add_all(
                [
                    Run(id=1, trigger="manual", status="ok", stats=flagged),
                    Run(
                        id=2,
                        trigger="manual",
                        status="ok",
                        stats={"unhideable_rows": {}, "privacy_write_failed": ["mo"]},
                    ),
                    Run(
                        id=3, trigger="manual", status="ok", stats={"unhideable_rows": {}, "privacy_left_alone": ["al"]}
                    ),
                    Run(id=4, trigger="manual", status="ok", dry_run=True, stats=flagged),
                    Run(id=5, trigger="manual", status="error", stats=flagged),
                ]
            )
            session.commit()

        summary = client.get("/api/runs/summary").json()

        assert summary["warned"] == 2
        assert summary["newest_warned"]["id"] == 2
        assert summary["newest_warned"]["privacy"]["write_failed"] == ["mo"]

    def test_a_dry_runs_picks_are_served_from_the_trace_and_never_stored_as_picks(self, client: TestClient):
        """ "Try it" on an AI row is a dry run, which writes no PickRow (carry-forward reads those) and so
        had nothing to show. Its picks ride on the person's trace, and only a dry run reads them there."""
        from shortlist.engine.models import MediaType, Pick, UserRunReport
        from shortlist.server.db.models import PickRow
        from shortlist.server.services.runs.persistence import _persist_user_report

        report = UserRunReport(
            username="sarah",
            slug="sarah",
            status="ok",
            picks=[
                Pick(
                    tmdb_id=7,
                    rating_key=70,
                    title="Se7en",
                    rank=1,
                    reason="Fits Twist endings",
                    media_type=MediaType.MOVIE,
                    sources=["theme"],
                    year=1995,
                )
            ],
        )
        run_ids = {}
        with client.app.state.sessions() as session:
            user = session.query(User).filter_by(slug="sarah").first()
            for dry_run in (True, False):
                run = add_run(session, status="success", dry_run=dry_run, stats={})
                _persist_user_report(session, run.id, user, report, dry_run)
                run_ids[dry_run] = run.id
            session.commit()
            stored = session.query(PickRow).filter_by(run_id=run_ids[True]).count()

        dry = client.get(f"/api/runs/{run_ids[True]}").json()["users"][0]["picks"]
        real = client.get(f"/api/runs/{run_ids[False]}").json()["users"][0]["picks"]

        assert stored == 0
        assert [(p["title"], p["reason"], p["sources"], p["year"]) for p in dry] == [
            ("Se7en", "Fits Twist endings", ["theme"], 1995)
        ]
        assert [p["title"] for p in real] == ["Se7en"]

    def test_clear_runs_deletes_history_but_keeps_picks_for_the_dashboard(self, client: TestClient):
        from shortlist.server.db.models import PickRow, RunUser

        with client.app.state.sessions() as session:
            uid = session.query(User).first().id
            run = add_run(session)
            session.add(RunUser(run_id=run.id, user_id=uid, status="ok"))
            session.add(pick_row(run, uid, 1, title="Dune"))
            session.commit()

        assert client.delete("/api/runs").json() == {"deleted": 1}
        assert client.get("/api/runs").json() == []
        with client.app.state.sessions() as session:
            assert session.query(PickRow).count() == 1  # picks survive (dashboard metrics preserved)
            pick = session.query(PickRow).first()
            assert pick.run_id is None  # detached from the deleted run
            assert session.query(RunUser).count() == 0  # per-user detail is gone

    def test_a_run_that_starts_while_history_is_cleared_keeps_its_record(self, client: TestClient, monkeypatch):
        from shortlist.server.db.models import Run
        from shortlist.server.services import retention

        with client.app.state.sessions() as session:
            uid = session.query(User).first().id
            for tmdb_id in (1, 2):
                session.add(pick_row(add_run(session), uid, tmdb_id, title="Dune"))
            session.commit()

        detach = retention._detach_picks

        def detach_then_start(session, run_ids):
            detach(session, run_ids)
            session.add(Run(trigger="manual", status="running"))
            session.commit()

        monkeypatch.setattr(retention, "_detach_picks", detach_then_start)

        assert client.delete("/api/runs").json() == {"deleted": 2}
        assert [run["status"] for run in client.get("/api/runs").json()] == ["running"]

    def test_runs_list_pages_backwards_with_a_cursor(self, client: TestClient):
        """Cursor, not offset: runs are inserted while you read, so an offset would skip or repeat
        rows as the list shifts under you."""
        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            session.add_all([Run(trigger="manual", status="ok") for _ in range(5)])
            session.commit()

        first = client.get("/api/runs?limit=2").json()
        assert len(first) == 2
        second = client.get(f"/api/runs?limit=2&before_id={first[-1]['id']}").json()
        assert len(second) == 2
        # No overlap and strictly older — the two properties an offset loses under concurrent writes.
        assert {r["id"] for r in first}.isdisjoint({r["id"] for r in second})
        assert max(r["id"] for r in second) < min(r["id"] for r in first)

    def test_trigger_forwards_row_and_person_scope_to_the_run(self, client: TestClient, monkeypatch):
        """A manual run can target specific rows and people. Dropping `collection_ids` would build every row
        and dropping `user_ids` would rebuild everyone."""
        captured: dict = {}

        async def fake_start_run(*, trigger, dry_run, user_ids, collection_ids):
            captured.update(trigger=trigger, dry_run=dry_run, user_ids=user_ids, collection_ids=collection_ids)
            return 123

        monkeypatch.setattr(client.app.state.run_service, "start_run", fake_start_run)
        r = client.post("/api/runs", json={"collection_ids": [4, 7], "user_ids": [1], "dry_run": True})
        assert r.status_code == 202 and r.json()["run_id"] == 123
        assert captured == {"trigger": "manual", "dry_run": True, "user_ids": [1], "collection_ids": [4, 7]}

    @pytest.mark.parametrize(("body", "status"), [({"collection_ids": [4]}, 409), ({"user_ids": [1]}, 409), ({}, 202)])
    def test_while_everyone_is_paused_a_named_row_or_person_is_refused(
        self, client: TestClient, monkeypatch, body, status
    ):
        """A run that names nothing still checks privacy: the Privacy page starts one."""
        start = AsyncMock(return_value=5)
        monkeypatch.setattr(client.app.state.run_service, "start_run", start)
        assert client.put("/api/settings", json={"values": {"paused_all": True}}).status_code == 200

        answer = client.post("/api/runs", json=body)

        assert answer.status_code == status
        assert start.await_count == (1 if status == 202 else 0)
        if status == 409:
            assert "Everyone is paused" in answer.json()["detail"]

    def test_unknown_run_404(self, client: TestClient):
        assert client.get("/api/runs/424242").status_code == 404

    def test_run_log_endpoint_returns_a_list(self, client: TestClient):
        # A run whose process never buffered a log returns an empty list, not a 404 — the page seeds
        # its activity feed from this and tops it up over SSE.
        r = client.get("/api/runs/424242/log")
        assert r.status_code == 200 and r.json() == []

    def test_run_log_pages_from_a_seq_and_downloads_as_text(self, client: TestClient):
        from shortlist.server.db.models import Run

        service = client.app.state.run_service
        with client.app.state.sessions() as session:
            run = Run(trigger="manual", status="ok")
            session.add(run)
            session.commit()
            run_id = run.id

        sink = service._new_run_log(run_id)
        sink({"stage": "history", "user": "sarah", "counts": {"titles": 113}})
        sink({"stage": "skipped", "user": "mike", "counts": {}, "reason": "no watch history yet"})
        sink({"stage": "finished", "user": "Shortlist", "counts": {"ok": 1}})

        full = client.get(f"/api/runs/{run_id}/log").json()
        assert [e["stage"] for e in full] == ["history", "skipped", "finished"]
        # `reason` is the one key the writer omits when there's nothing to say — both branches come
        # back with the same keys, so a client never has to guess whether a line is truncated.
        assert set(full[0]) == RUN_LOG_KEYS and full[0]["reason"] is None
        assert set(full[1]) == RUN_LOG_KEYS and full[1]["reason"] == "no watch history yet"

        # Topping up: only what the client hasn't already got.
        tail = client.get(f"/api/runs/{run_id}/log?after_seq=0").json()
        assert [e["stage"] for e in tail] == ["skipped", "finished"]

        text = client.get(f"/api/runs/{run_id}/log?format=text")
        assert text.headers["content-type"].startswith("text/plain")
        assert "sarah" in text.text and "titles=113" in text.text

    def test_run_log_read_back_from_the_durable_rows_carries_the_same_keys(self, client: TestClient):
        """The other half of the log endpoint: a run this process never buffered is served from
        `run_log_lines` instead of the in-memory tail. Same shape, so a page reload after a restart
        renders identically."""
        from shortlist.server.db.models import RunLogLine

        with client.app.state.sessions() as session:
            run = add_run(session)
            session.add(RunLogLine(run_id=run.id, seq=0, stage="history", user_slug="sarah", counts={"titles": 7}))
            session.add(
                RunLogLine(run_id=run.id, seq=1, stage="skipped", user_slug="mike", reason="paused", level="warning")
            )
            session.commit()
            run_id = run.id

        lines = client.get(f"/api/runs/{run_id}/log").json()

        assert [set(line) for line in lines] == [RUN_LOG_KEYS, RUN_LOG_KEYS]
        assert lines[0]["counts"] == {"titles": 7} and lines[0]["ts"] is not None
        assert lines[0]["reason"] is None and lines[1]["reason"] == "paused"
        assert [line["level"] for line in lines] == ["info", "warning"]
        assert [(line["user"], line["stage"]) for line in lines] == [("sarah", "history"), ("mike", "skipped")]


def _finished_run(client: TestClient, stats: dict, *, dry_run: bool = False) -> int:
    """Insert a finished `ok` run carrying `stats`, as the engine would have persisted it."""
    from shortlist.server.db.models import Run

    with client.app.state.sessions() as session:
        run = Run(trigger="manual", status="ok", finished_at=datetime.now(UTC), stats=stats, dry_run=dry_run)
        session.add(run)
        session.commit()
        return run.id


def _list_and_detail(client: TestClient, run_id: int) -> tuple[dict, dict]:
    listed = next(r for r in client.get("/api/runs").json() if r["id"] == run_id)
    return listed, client.get(f"/api/runs/{run_id}").json()


#: The three "could not vouch for" lists, as a run recorded before they existed reports them.
NOT_RECORDED = {"unchecked": None, "write_failed": None, "left_alone": None}


class TestRunPrivacy:
    """`privacy` reports the facts a run persisted about who can see whose rows. Reporting only.

    A run never gains a new status for a privacy finding: every reader that filters on
    `status in ("ok", "error")` would silently drop a run with a new value. The UI
    derives "OK with warnings" from `status == "ok"` plus a finding here instead.
    """

    def test_an_account_that_can_see_other_rows_is_reported_on_list_and_detail(self, client: TestClient):
        """`filters_not_enforced` has its own measured flag: absent means not checked, never an empty list."""
        run_id = _finished_run(
            client, {"users_ok": 2, "unhideable_rows": {"kid": [1, 2, 3], "zed": []}, "unreadable_filters": {}}
        )

        listed, detail = _list_and_detail(client, run_id)

        # `zed` sees nothing of anyone else's, so an empty list is not a finding. No
        # `filters_not_enforced` key: that check did not measure, so it is None, not [].
        expected = {"can_see_others": ["kid"], "unreadable_filters": [], "filters_not_enforced": None, **NOT_RECORDED}
        assert listed["privacy"] == expected
        assert detail["privacy"] == expected
        assert listed["status"] == detail["status"] == "ok"

    def test_a_run_that_did_not_measure_privacy_reports_none_not_an_empty_finding(self, client: TestClient):
        """An older run, a dry run, or one that died before the privacy phase has no `unhideable_rows`
        key. That must read as "not measured", never as "measured and everyone is private"."""
        run_id = _finished_run(client, {"users_ok": 2})

        listed, detail = _list_and_detail(client, run_id)

        assert listed["privacy"] is None
        assert detail["privacy"] is None
        assert listed["status"] == detail["status"] == "ok"

    def test_filters_not_enforced_is_empty_when_measured_and_clean(self, client: TestClient):
        """Measured and clean is []. The three "could not vouch for" lists are absent from this run, and absent
        means not recorded, never "every account vouched for"."""
        run_id = _finished_run(client, {"unhideable_rows": {}, "unreadable_filters": {}, "filters_not_enforced": {}})

        listed, detail = _list_and_detail(client, run_id)

        expected = {"can_see_others": [], "unreadable_filters": [], "filters_not_enforced": [], **NOT_RECORDED}
        assert listed["privacy"] == expected
        assert detail["privacy"] == expected

    def test_unreadable_filters_is_none_on_a_run_recorded_before_that_key_existed(self, client: TestClient):
        run_id = _finished_run(client, {"unhideable_rows": {}, "filters_not_enforced": {}})

        listed, detail = _list_and_detail(client, run_id)

        expected = {"can_see_others": [], "unreadable_filters": None, "filters_not_enforced": [], **NOT_RECORDED}
        assert listed["privacy"] == expected
        assert detail["privacy"] == expected

    def test_a_dry_run_reports_none_even_when_it_recorded_privacy_keys(self, client: TestClient):
        """A dry run reaches the privacy loop (so `unhideable_rows` is written) but builds no rows, so
        its empty finding is not an all-clear."""
        run_id = _finished_run(
            client,
            {"unhideable_rows": {}, "unreadable_filters": {}, "filters_not_enforced": {}},
            dry_run=True,
        )

        listed, detail = _list_and_detail(client, run_id)

        assert listed["privacy"] is None
        assert detail["privacy"] is None

    def test_a_filter_plex_is_not_applying_is_reported(self, client: TestClient):
        run_id = _finished_run(
            client, {"unhideable_rows": {}, "unreadable_filters": {}, "filters_not_enforced": {"mike": [5]}}
        )

        listed, detail = _list_and_detail(client, run_id)

        expected = {"can_see_others": [], "unreadable_filters": [], "filters_not_enforced": ["mike"], **NOT_RECORDED}
        assert listed["privacy"] == expected
        assert detail["privacy"] == expected
        assert listed["status"] == detail["status"] == "ok"

    def test_a_finding_never_changes_the_run_status(self, client: TestClient):
        run_id = _finished_run(
            client,
            {
                "unhideable_rows": {"kid": [1]},
                "unreadable_filters": {"lisa": "label contains &"},
                "filters_not_enforced": {"mike": [5]},
            },
        )

        listed, detail = _list_and_detail(client, run_id)

        assert listed["status"] == "ok"
        assert detail["status"] == "ok"
        assert detail["privacy"] == {
            "can_see_others": ["kid"],
            "unreadable_filters": ["lisa"],
            "filters_not_enforced": ["mike"],
            **NOT_RECORDED,
        }

    def test_every_privacy_list_is_sorted_case_insensitively(self, client: TestClient):
        names = {"bob": [1], "Alice": [2], "carol": [3]}
        run_id = _finished_run(
            client, {"unhideable_rows": names, "unreadable_filters": names, "filters_not_enforced": names}
        )

        _, detail = _list_and_detail(client, run_id)

        ordered = ["Alice", "bob", "carol"]
        assert detail["privacy"] == {
            "can_see_others": ordered,
            "unreadable_filters": ordered,
            "filters_not_enforced": ordered,
            **NOT_RECORDED,
        }

    def test_accounts_the_run_could_not_vouch_for_are_reported(self, client: TestClient):
        """The run page counts every account it is not told about as hiding every row. These three
        never are: one nobody could look through, one whose filter write failed, one left alone."""
        run_id = _finished_run(
            client,
            {
                "unhideable_rows": {},
                "unreadable_filters": {},
                "filters_not_enforced": {},
                "privacy_unchecked": ["kid"],
                "privacy_write_failed": ["mike"],
                "privacy_left_alone": ["tom", "Ann"],
            },
        )

        listed, detail = _list_and_detail(client, run_id)

        expected = {
            "can_see_others": [],
            "unreadable_filters": [],
            "filters_not_enforced": [],
            "unchecked": ["kid"],
            "write_failed": ["mike"],
            "left_alone": ["Ann", "tom"],
        }
        assert listed["privacy"] == expected
        assert detail["privacy"] == expected
        assert listed["status"] == detail["status"] == "ok"

    def test_a_run_that_looked_and_found_every_account_vouched_for_reports_empty_lists(self, client: TestClient):
        run_id = _finished_run(
            client,
            {
                "unhideable_rows": {},
                "unreadable_filters": {},
                "filters_not_enforced": {},
                "privacy_unchecked": [],
                "privacy_write_failed": [],
                "privacy_left_alone": [],
            },
        )

        _, detail = _list_and_detail(client, run_id)

        assert detail["privacy"]["unchecked"] == []
        assert detail["privacy"]["write_failed"] == []
        assert detail["privacy"]["left_alone"] == []


class TestClosedSetFieldsMatchWhatTheCodeWrites:
    """Every value the producing code can write must survive its response model.

    `trigger`, `window` and a trace request's `status` are now `Literal[...]` rather than `str`, so
    the OpenAPI schema carries the enum and the SPA stops re-declaring it by hand. That is only safe
    while the set is a superset of what the writers emit: a Literal is validated on the way OUT, and
    a value outside it does not degrade — it raises, and the endpoint 500s with real data in the
    database. So each of these drives the value through the real handler rather than asserting the
    annotation.
    """

    @pytest.mark.parametrize("trigger", ["schedule", "manual", "resume", "assistant", "request_landed"])
    def test_every_trigger_a_producer_writes_survives_the_runs_endpoints(self, client: TestClient, trigger: str):
        """One word per producer: the cron job (`schedule`), `POST /api/runs` (`manual`), the restart in
        `main.py` (`resume`), the assistant's run queue (`assistant`) and a landed request (`request_landed`).
        Listed here rather than read off the model, so dropping a word from the Literal fails."""
        with client.app.state.sessions() as session:
            run_id = add_run(session, trigger=trigger).id
            session.commit()

        listed, detail = _list_and_detail(client, run_id)

        assert listed["trigger"] == detail["trigger"] == trigger

    def test_the_scheduler_writes_the_schedule_trigger(self, client: TestClient, monkeypatch):
        import asyncio

        from shortlist.server.scheduler import _make_job

        start_run = AsyncMock(return_value=1)
        monkeypatch.setattr(client.app.state.run_service, "start_run", start_run)
        # The job body, called directly: waiting for a cron to fire is not a test.
        asyncio.run(_make_job(client.app, "30 3 * * *", [])())

        assert start_run.await_args.kwargs["trigger"] == "schedule"

    def test_started_at_is_always_a_timestamp_never_null(self, client: TestClient):
        """`runs.started_at` is NOT NULL with an ORM-side default, so the model declares `str`, not
        `str | None` — it only ever read optional because `iso_utc` is typed that way. A row inserted
        WITHOUT naming the column is the case that proves the default fires."""
        from shortlist.server.db.models import Run

        with client.app.state.sessions() as session:
            run = Run(trigger="manual", status="ok")  # no started_at: the default must supply one
            session.add(run)
            session.commit()
            run_id = run.id

        listed = next(r for r in client.get("/api/runs").json() if r["id"] == run_id)

        assert isinstance(listed["started_at"], str) and listed["started_at"]
        assert client.get(f"/api/runs/{run_id}").json()["started_at"] == listed["started_at"]

    @pytest.mark.parametrize(
        ("status", "shown"),
        [("pending", {"pending"}), ("sent", {"sent"}), ("rejected", {"rejected"}), ("suggested", set())],
    )
    def test_every_request_status_survives_the_trace_overlay(self, client: TestClient, status: str, shown: set):
        """The `request_candidates.status` values. A suggestion is left out: no run put it on file."""
        from shortlist.server.db.models import RequestCandidate, RunUser

        with client.app.state.sessions() as session:
            user_id = session.query(User).first().id
            run = add_run(session)
            session.add(
                RunUser(
                    run_id=run.id,
                    user_id=user_id,
                    status="ok",
                    trace={"candidates": {"tmdb_similar": {"returns": [{"tmdb_id": 4242, "title": "Wanted"}]}}},
                )
            )
            session.add(RequestCandidate(tmdb_id=4242, media_type="movie", title="Wanted", status=status))
            session.commit()
            run_id = run.id

        payload = client.get(f"/api/runs/{run_id}/users/{user_id}/trace").json()

        assert {title["status"] for title in payload["requests"].values()} == shown
