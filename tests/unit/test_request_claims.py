# ruff: noqa: F811
"""All server acquisition paths share durable title claims without holding SQLite over I/O."""

from types import SimpleNamespace
from typing import ClassVar

import httpx
import pytest
import respx
from sqlalchemy import select, text

from shortlist.engine.models import ArrTarget, MediaType, MissingTitle, RequestConfig, SeerrTarget
from shortlist.server.assistant.operation_models import AssistantRequestDispatch
from shortlist.server.db.models import Job, RequestCandidate
from shortlist.server.services.request_actions import (
    AutomaticRequestGuard,
    durable_handled_requests,
    recently_refused_requests,
    request_entry_claim_statuses,
    request_send_entry,
    reserve_request_dispatches,
)
from tests.unit.assistant_fixtures import request_env  # noqa: F401


def automatic_title():
    return MissingTitle(
        tmdb_id=101, media_type=MediaType.MOVIE, title="Wanted", year=2024, rating=8, vote_count=1000, demand=2
    )


def config():
    return RequestConfig(enabled=True, target="arr", radarr=ArrTarget("http://radarr.test", "key", 1, "/movies"))


def test_manual_reservation_blocks_automatic_without_network(request_env):
    env = request_env
    with env.state.sessions() as session:
        session.execute(text("BEGIN IMMEDIATE"))
        row = session.get(RequestCandidate, 1)
        reserve_request_dispatches(session, [row], [request_send_entry(row, config())], origin="manual")
        session.commit()
    with AutomaticRequestGuard(env.state.sessions)("movies", automatic_title(), config()) as record:
        assert record is None
    with env.state.sessions() as session:
        assert durable_handled_requests(session) == {(101, "movie")}


@pytest.mark.parametrize("status", ["sent", "rejected"])
def test_automatic_send_is_blocked_for_a_title_decided_after_the_run_started(request_env, status):
    # The run's handled list was read when it started, so this check is all that stops the send.
    env = request_env
    with env.state.sessions() as session:
        session.get(RequestCandidate, 1).status = status
        session.commit()
    with AutomaticRequestGuard(env.state.sessions)("movies", automatic_title(), config()) as record:
        assert record is None
    with env.state.sessions() as session:
        assert session.scalars(select(AssistantRequestDispatch)).all() == []


def test_automatic_checkpoint_blocks_manual_and_releases_sqlite_before_vendor(request_env):
    env = request_env
    with AutomaticRequestGuard(env.state.sessions)("movies", automatic_title(), config()) as record:
        assert callable(record)
        with env.state.sessions() as session:
            # A second connection can acquire the write lock while the vendor call would be active.
            session.execute(text("BEGIN IMMEDIATE"))
            row = session.get(RequestCandidate, 1)
            with pytest.raises(ValueError, match="acquisition"):
                reserve_request_dispatches(
                    session, [row], [request_send_entry(row, config())], origin="manual"
                )
            session.rollback()
        record(SimpleNamespace(status="requested", detail="accepted", arr_slug=None))
    with env.state.sessions() as session:
        claim = session.scalars(select(AssistantRequestDispatch)).one()
        assert claim.origin == "automatic" and claim.status == "succeeded"
        assert session.get(RequestCandidate, 1).status == "sent"


def test_automatic_uncertainty_survives_missing_candidate_and_blocks_every_fresh_claim(request_env):
    env = request_env
    with env.state.sessions() as session:
        session.delete(session.get(RequestCandidate, 1))
        session.commit()
    with (
        pytest.raises(TimeoutError),
        AutomaticRequestGuard(env.state.sessions)("movies", automatic_title(), config()) as record,
    ):
        assert callable(record)
        raise TimeoutError("vendor may have accepted")
    with env.state.sessions() as session:
        claim = session.scalars(select(AssistantRequestDispatch)).one()
        assert claim.candidate_id is None and claim.status == "outcome_unknown"
        assert durable_handled_requests(session) == {(101, "movie")}
    with AutomaticRequestGuard(env.state.sessions)("another-row", automatic_title(), config()) as record:
        assert record is None


def test_known_refusal_releases_automatic_claim(request_env):
    env = request_env
    with AutomaticRequestGuard(env.state.sessions)("movies", automatic_title(), config()) as record:
        record(SimpleNamespace(status="skipped_no_tvdb", detail="no identity", arr_slug=None))
    with AutomaticRequestGuard(env.state.sessions)("movies", automatic_title(), config()) as record:
        assert callable(record)
        record(SimpleNamespace(status="requested", detail="accepted", arr_slug=None))


def test_startup_settles_only_orphaned_synchronous_work_and_is_idempotent(request_env):
    from shortlist.server.services.request_actions import recover_abandoned_request_dispatches

    env = request_env
    with env.state.sessions() as session:
        row = session.get(RequestCandidate, 1)
        entry = request_send_entry(row, config())
        session.add_all(
            [
                AssistantRequestDispatch(
                    origin="manual",
                    candidate_id=1,
                    destination="http://radarr.test",
                    request_body=entry,
                    status="reserved",
                ),
                AssistantRequestDispatch(
                    origin="automatic",
                    candidate_id=1,
                    destination="http://radarr.test",
                    request_body=entry,
                    status="external_started",
                ),
                AssistantRequestDispatch(
                    origin="assistant",
                    operation_id="waiting",
                    candidate_id=1,
                    destination="http://radarr.test",
                    request_body=entry,
                    status="reserved",
                ),
                Job(kind="assistant.request_send", operation_id="waiting", payload={}, status="queued"),
            ]
        )
        session.commit()
    assert recover_abandoned_request_dispatches(env.state.sessions) == 2
    assert recover_abandoned_request_dispatches(env.state.sessions) == 0
    with env.state.sessions() as session:
        assert {claim.origin: claim.status for claim in session.scalars(select(AssistantRequestDispatch))} == {
            "manual": "refused",
            "automatic": "outcome_unknown",
            "assistant": "reserved",
        }


@pytest.mark.parametrize(
    ("job_status", "claim_status", "settled"),
    [
        ("running", "reserved", "reserved"),
        ("failed", "reserved", "refused"),
        ("done", "reserved", "refused"),
        ("failed", "external_started", "outcome_unknown"),
        (None, "reserved", "refused"),
    ],
)
def test_startup_settles_an_assistant_claim_only_when_no_job_will_come_back_for_it(
    request_env, job_status, claim_status, settled
):
    from shortlist.server.services.request_actions import recover_abandoned_request_dispatches

    env = request_env
    with env.state.sessions() as session:
        entry = request_send_entry(session.get(RequestCandidate, 1), config())
        session.add(
            AssistantRequestDispatch(
                operation_id="send",
                candidate_id=1,
                destination="http://radarr.test",
                request_body=entry,
                status=claim_status,
            )
        )
        if job_status:
            session.add(Job(kind="assistant.request_send", operation_id="send", payload={}, status=job_status))
        session.commit()

    recover_abandoned_request_dispatches(env.state.sessions)

    with env.state.sessions() as session:
        assert session.scalars(select(AssistantRequestDispatch)).one().status == settled


class TestAFailureBeforeSendingNeverBlocksTheTitle:
    """A claim records any outcome but `requested`/`skipped_*` as an uncertain send, and an uncertain
    send is excluded from every later run until the owner releases it by hand. So a failure that
    provably sent nothing must not report "error" — or one TMDB or Sonarr blip blocks the show for good,
    while its detail promises it "may work next run"."""

    SHOW = MissingTitle(tmdb_id=202, media_type=MediaType.SHOW, title="Show", year=2020, rating=8, vote_count=900)

    def _send(self, env, tmdb, sonarr=None, monkeypatch=None):
        from shortlist.engine import requests as requests_mod

        if sonarr is not None:
            monkeypatch.setattr(requests_mod, "SonarrClient", lambda *a, **k: sonarr)
        cfg = RequestConfig(enabled=True, target="arr", sonarr=ArrTarget("http://sonarr.test", "key", 1, "/tv"))
        [outcome] = requests_mod._send_claims(
            [("movies", self.SHOW)],
            {"movies": cfg},
            tmdb,
            dry_run=False,
            min_write_interval=0,
            acquisition_guard=AutomaticRequestGuard(env.state.sessions),
        )
        with env.state.sessions() as session:
            claim = session.scalars(select(AssistantRequestDispatch)).one()
            return outcome, claim.status, durable_handled_requests(session)

    def test_an_unreachable_tmdb_during_the_tvdb_lookup(self, request_env):
        from tests.unit.test_requests import FakeTmdb

        outcome, claim_status, handled = self._send(request_env, FakeTmdb(raise_on=202))

        assert outcome.status.startswith("skipped_"), outcome.status
        assert "next run" in outcome.detail
        assert claim_status == "refused"
        assert handled == set()

    def test_sonarr_failing_its_lookup_before_the_add(self, request_env, monkeypatch):
        from shortlist.engine.clients.arr import ArrError, SonarrClient
        from tests.unit.test_requests import FakeTmdb

        class LookupDown(SonarrClient):
            def __init__(self):
                super().__init__(ArrTarget("http://sonarr.test", "key", 1, "/tv"))

            def _get(self, path, **params):
                raise ArrError("Sonarr unreachable (ConnectError)")

            def _post(self, path, body):
                pytest.fail("nothing may be posted after a failed lookup")

        outcome, claim_status, handled = self._send(request_env, FakeTmdb({202: 81189}), LookupDown(), monkeypatch)

        assert outcome.status.startswith("skipped_"), outcome.status
        assert "unreachable" in outcome.detail
        assert claim_status == "refused"
        assert handled == set()

    def test_a_failed_add_post_is_still_uncertain(self, request_env, monkeypatch):
        """The other side of the line: once the add itself was attempted, Sonarr may have taken it, so
        the claim stays uncertain and the title is not sent twice."""
        from shortlist.engine.clients.arr import ArrError, SonarrClient
        from tests.unit.test_requests import FakeTmdb

        class AddTimesOut(SonarrClient):
            def __init__(self):
                super().__init__(ArrTarget("http://sonarr.test", "key", 1, "/tv"))

            def _get(self, path, **params):
                if path.startswith("/api/v3/series/lookup"):
                    return [{"tvdbId": 81189, "title": "Show", "titleSlug": "show", "seasons": []}]
                return []

            def _post(self, path, body):
                raise ArrError("Sonarr unreachable (ReadTimeout)")

        outcome, claim_status, handled = self._send(request_env, FakeTmdb({202: 81189}), AddTimesOut(), monkeypatch)

        assert outcome.status == "error"
        assert claim_status == "outcome_unknown"
        assert handled == {(202, "show")}


class TestARefusalThatWillRepeatSitsOutAWhile:
    """Release review 2026-10-12: a title refused with a standing reason won an auto-send slot every
    night. The server hands such titles back so the next runs hold them in the inbox instead."""

    def _refuse(self, env, status: str, detail: str, *, days_ago: float = 0):
        from datetime import UTC, datetime, timedelta

        with AutomaticRequestGuard(env.state.sessions)("movies", automatic_title(), config()) as record:
            record(SimpleNamespace(status=status, detail=detail, arr_slug=None))
        with env.state.sessions() as session:
            claim = session.scalars(select(AssistantRequestDispatch)).all()[-1]
            claim.finished_at = datetime.now(UTC) - timedelta(days=days_ago)
            session.commit()

    def _refused(self, env):
        with env.state.sessions() as session:
            return recently_refused_requests(session)

    def test_a_standing_refusal_is_handed_back_with_its_reason(self, request_env):
        self._refuse(request_env, "skipped_not_found", "Radarr could not find this title")
        [(key, refusal)] = self._refused(request_env).items()
        assert key == (101, "movie")
        assert refusal.detail == "Radarr could not find this title"
        assert refusal.target.service == "radarr"

    def test_a_blip_is_retried_next_run(self, request_env):
        self._refuse(request_env, "skipped_not_sent", "Radarr unreachable (ConnectError)")
        assert self._refused(request_env) == {}

    def test_a_week_on_it_is_tried_again(self, request_env):
        self._refuse(request_env, "skipped_not_found", "Radarr could not find this title", days_ago=8)
        assert self._refused(request_env) == {}

    def test_a_later_send_that_succeeded_clears_it(self, request_env):
        self._refuse(request_env, "skipped_not_found", "Radarr could not find this title", days_ago=2)
        with AutomaticRequestGuard(request_env.state.sessions)("movies", automatic_title(), config()) as record:
            record(SimpleNamespace(status="requested", detail="accepted", arr_slug=None))
        assert self._refused(request_env) == {}

    def test_a_claim_that_never_reached_the_app_does_not_lift_it(self, request_env):
        """A claim closed before sending (authority changed, server restarted) records no outcome."""
        from datetime import UTC, datetime

        self._refuse(request_env, "skipped_not_found", "Radarr could not find this title", days_ago=1)
        with request_env.state.sessions() as session:
            session.add(
                AssistantRequestDispatch(
                    origin="manual",
                    destination="http://radarr",
                    status="refused",
                    request_body={"title": {"tmdb_id": 101, "media_type": "movie"}},
                    result={"detail": "The send stopped before a final outcome was recorded."},
                    finished_at=datetime.now(UTC),
                )
            )
            session.commit()

        assert [refusal.detail for refusal in self._refused(request_env).values()] == [
            "Radarr could not find this title"
        ]


def test_a_claim_without_a_candidate_flags_only_its_own_title(request_env):
    def entry(candidate_id, tmdb_id):
        return {"candidate_id": candidate_id, "title": {"tmdb_id": tmdb_id, "media_type": "movie"}}

    with request_env.state.sessions() as session:
        session.add(
            AssistantRequestDispatch(
                origin="automatic",
                candidate_id=None,
                destination="http://radarr",
                status="outcome_unknown",
                request_body={"title": {"tmdb_id": 1, "media_type": "movie", "title": "A"}},
            )
        )
        session.commit()
        other, same = entry(None, 2), entry(None, 1)
        assert [e for e, _ in request_entry_claim_statuses(session, [other, same])] == [same]


def test_a_title_with_several_claims_reports_the_one_the_owner_can_act_on(request_env):
    entry = {"candidate_id": None, "title": {"tmdb_id": 1, "media_type": "movie"}}
    with request_env.state.sessions() as session:
        for status in ("succeeded", "outcome_unknown", "reserved"):
            session.add(
                AssistantRequestDispatch(
                    origin="automatic",
                    candidate_id=None,
                    destination="http://radarr",
                    status=status,
                    request_body={"title": {"tmdb_id": 1, "media_type": "movie", "title": "A"}},
                )
            )
        session.commit()
        assert request_entry_claim_statuses(session, [entry]) == [(entry, "outcome_unknown")]


def test_a_send_of_the_most_ids_the_route_accepts_is_checked_against_claims(request_env):
    def entry(candidate_id, tmdb_id, media_type="movie"):
        return {"candidate_id": candidate_id, "title": {"tmdb_id": tmdb_id, "media_type": media_type}}

    with request_env.state.sessions() as session:
        session.add(
            AssistantRequestDispatch(
                origin="automatic",
                candidate_id=None,
                destination="http://radarr",
                status="succeeded",
                request_body={"title": {"tmdb_id": 5, "media_type": "movie", "title": "A"}},
            )
        )
        session.commit()
        # A show sharing the claimed film's id is a different title.
        entries = [entry(n, n) for n in range(1, 1000)] + [entry(1000, 5, "show")]

        assert request_entry_claim_statuses(session, entries) == [(entries[4], "succeeded")]


class TestWhatAFailedWriteLeavesBehind:
    """Only a write that may have landed stays uncertain. One that certainly did not is released, so the title
    is not parked until the owner presses Allow retry (plex-safety rule 6's no-repeat rule holds)."""

    MOVIE = MissingTitle(tmdb_id=603, media_type=MediaType.MOVIE, title="Film", year=1999, rating=8, vote_count=900)
    RADARR = RequestConfig(enabled=True, target="arr", radarr=ArrTarget("http://radarr.test", "key", 1, "/movies"))
    SEERR = RequestConfig(enabled=True, target="overseerr", overseerr=SeerrTarget("http://seerr.test", "key"))

    REPLIES: ClassVar[list] = [
        pytest.param(httpx.ConnectError("refused"), "skipped_not_sent", "refused", id="no-connection"),
        pytest.param(httpx.Response(401), "skipped_not_sent", "refused", id="rejected-key"),
        pytest.param(httpx.Response(429), "skipped_not_sent", "refused", id="rate-limited"),
        pytest.param(httpx.Response(400, json={"message": "no root"}), "skipped_refused", "refused", id="bad-request"),
        pytest.param(httpx.Response(403, json={"message": "quota"}), "skipped_refused", "refused", id="forbidden"),
        pytest.param(httpx.ReadTimeout("slow"), "error", "outcome_unknown", id="read-timeout"),
        pytest.param(httpx.Response(502), "error", "outcome_unknown", id="server-error"),
    ]

    def _send(self, env, cfg: RequestConfig):
        from shortlist.engine import requests as requests_mod
        from tests.unit.test_requests import FakeTmdb

        [outcome] = requests_mod._send_claims(
            [("movies", self.MOVIE)],
            {"movies": cfg},
            FakeTmdb(),
            dry_run=False,
            min_write_interval=0,
            acquisition_guard=AutomaticRequestGuard(env.state.sessions),
        )
        with env.state.sessions() as session:
            claim = session.scalars(select(AssistantRequestDispatch)).one()
            return outcome, claim.status, recently_refused_requests(session)

    @staticmethod
    def _mock(route, reply):
        if isinstance(reply, Exception):
            route.mock(side_effect=reply)
        else:
            route.mock(return_value=reply)

    @pytest.mark.parametrize(("reply", "status", "claim"), REPLIES)
    def test_radarr(self, request_env, monkeypatch, reply, status, claim):
        monkeypatch.setattr("shortlist.engine.clients.http_retry.time.sleep", lambda _s: None)
        with respx.mock:
            respx.get(url__startswith="http://radarr.test/api/v3/movie/lookup/tmdb").mock(
                return_value=httpx.Response(200, json={"tmdbId": 603, "titleSlug": "film"})
            )
            respx.get("http://radarr.test/api/v3/tag").mock(return_value=httpx.Response(200, json=[]))
            respx.post("http://radarr.test/api/v3/tag").mock(return_value=httpx.Response(201, json={"id": 1}))
            self._mock(respx.post("http://radarr.test/api/v3/movie"), reply)

            outcome, claim_status, held = self._send(request_env, self.RADARR)

        assert (outcome.status, claim_status) == (status, claim)
        assert bool(held) is (status == "skipped_refused")

    @pytest.mark.parametrize(("reply", "status", "claim"), REPLIES)
    def test_overseerr(self, request_env, monkeypatch, reply, status, claim):
        monkeypatch.setattr("shortlist.engine.clients.http_retry.time.sleep", lambda _s: None)
        with respx.mock:
            respx.get(url__startswith="http://seerr.test/api/v1/media").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"results": 0}, "results": []})
            )
            self._mock(respx.post("http://seerr.test/api/v1/request"), reply)

            outcome, claim_status, held = self._send(request_env, self.SEERR)

        assert (outcome.status, claim_status) == (status, claim)
        assert bool(held) is (status == "skipped_refused")
