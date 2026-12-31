"""Persisting a run's request queue: what lands in the approval inbox, and what's left alone."""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from types import SimpleNamespace

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st
from sqlalchemy.orm import sessionmaker

from shortlist.engine.models import (
    ArrTarget,
    MediaType,
    MissingTitle,
    RequestConfig,
    RequestOutcome,
    RequestReport,
    RequestWhy,
    SeerrTarget,
)
from shortlist.engine.requests.holds import held_by
from shortlist.engine.requests.missing import Refusal, SendSetup, _auto_eligible
from shortlist.server.db.models import RequestCandidate, User
from shortlist.server.services.runs.persistence import persist_request_queue


def _report(
    queued: list[MissingTitle],
    *,
    dry_run: bool = False,
    present: set | None = None,
    arr_present: set | None = None,
    sent: list[MissingTitle] | None = None,
    outcomes: list[RequestOutcome] | None = None,
):
    return SimpleNamespace(
        dry_run=dry_run,
        requests=RequestReport(
            queued=queued, arr_present=arr_present or set(), sent=sent or [], outcomes=outcomes or []
        ),
        library_present=present or set(),
    )


def _title(tmdb_id: int, **kw) -> MissingTitle:
    base = dict(title=f"t{tmdb_id}", media_type=MediaType.MOVIE, year=2020, rating=8.0, vote_count=500, demand=2)
    base.update(kw)
    return MissingTitle(tmdb_id=tmdb_id, **base)


class TestPersistRequestQueue:
    def test_new_queued_titles_are_inserted_pending(self, app_sessions: sessionmaker):
        with app_sessions() as s:
            persist_request_queue(s, 7, _report([_title(1), _title(2)]))
            s.commit()
        with app_sessions() as s:
            rows = s.query(RequestCandidate).all()
            assert {r.tmdb_id for r in rows} == {1, 2}
            assert all(r.status == "pending" and r.first_seen_run_id == 7 for r in rows)

    def test_it_returns_how_many_titles_are_actually_waiting_in_the_inbox(self, app_sessions: sessionmaker):
        # A queued title that was already requested (`sent` row) or that the library already holds
        # waits nowhere, so it must not be counted as "waiting for approval".
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([], sent=[_title(1)], outcomes=[]))
            s.commit()
        with app_sessions() as s:
            waiting = persist_request_queue(
                s, 2, _report([_title(1), _title(2), _title(3)], present={(3, MediaType.MOVIE)})
            )
            s.commit()
        assert waiting == 1, "only title 2 is new; 1 was already sent and 3 is already in the library"
        with app_sessions() as s:
            # A refreshed pending row still waits.
            assert persist_request_queue(s, 3, _report([_title(2)])) == 1

    @pytest.mark.parametrize(
        ("report", "left"),
        [
            (_report([_title(1, wanters={"sam"})]), ("pending", ["sam"])),
            (_report([], sent=[_title(1, wanters={"sam"})]), ("sent", ["sam"])),
            (_report([], present={(1, MediaType.MOVIE)}), None),
            (_report([_title(2)]), ("suggested", ["alex"])),
        ],
        ids=["found", "sent", "arrived", "not found"],
    )
    def test_what_a_run_makes_of_a_title_people_were_only_shown(self, app_sessions: sessionmaker, report, left):
        with app_sessions() as s:
            shown = {"title": "t1", "status": "suggested", "wanters": ["alex"]}
            s.add(RequestCandidate(tmdb_id=1, media_type="movie", **shown))
            s.commit()

            persist_request_queue(s, 1, report)
            s.commit()

            row = s.query(RequestCandidate).filter_by(tmdb_id=1).one_or_none()
            assert (row and (row.status, row.wanters)) == left

    def test_a_dry_run_reports_nothing_waiting(self, app_sessions: sessionmaker):
        with app_sessions() as s:
            assert persist_request_queue(s, 1, _report([_title(1)], dry_run=True)) == 0

    def test_auto_sent_titles_persist_the_arr_slug(self, app_sessions: sessionmaker):
        # The nightly auto-send route must file the arr's titleSlug so the inbox deep-links to it —
        # both when the title was already queued (existing row) and brand new (fresh insert).

        def _outcome(tmdb_id: int) -> RequestOutcome:
            return RequestOutcome(
                tmdb_id=tmdb_id,
                title=f"t{tmdb_id}",
                media_type=MediaType.MOVIE,
                status="requested",
                detail="queued in Radarr",
                arr_slug=f"movie-{tmdb_id}",
            )

        # Existing pending row -> a later run auto-sends it: status flips to sent and the slug lands.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1)]))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([], sent=[_title(1, arr_slug="movie-1")], outcomes=[_outcome(1)]))
            s.commit()
        # A never-queued title auto-sent straight in is inserted as sent WITH its slug.
        with app_sessions() as s:
            persist_request_queue(s, 3, _report([], sent=[_title(2, arr_slug="movie-2")], outcomes=[_outcome(2)]))
            s.commit()
        with app_sessions() as s:
            rows = {r.tmdb_id: r for r in s.query(RequestCandidate).all()}
            assert (rows[1].status, rows[1].arr_slug) == ("sent", "movie-1")
            assert (rows[2].status, rows[2].arr_slug) == ("sent", "movie-2")

    def test_dry_run_persists_nothing(self, app_sessions: sessionmaker):
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1)], dry_run=True))
            s.commit()
        with app_sessions() as s:
            assert s.query(RequestCandidate).count() == 0  # a preview must not fill the inbox

    def test_resurfaced_pending_refreshes_facts_without_duplicating(self, app_sessions: sessionmaker):
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, demand=2, rating=7.5)]))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([_title(1, demand=6, rating=8.9)]))
            s.commit()
        with app_sessions() as s:
            rows = s.query(RequestCandidate).all()
            assert len(rows) == 1  # the unique (tmdb_id, media_type) key prevents a duplicate
            assert rows[0].demand == 6 and rows[0].rating == 8.9  # latest run's facts win

    def test_poster_path_is_persisted_on_insert(self, app_sessions: sessionmaker):
        # The engine side of the poster chain is well covered, but THIS is where the value reaches
        # the database — and nothing exercised it: deleting `poster_path=m.poster_path` from
        # `_candidate_row` left the whole suite green.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, poster_path="/art.jpg")]))
            s.commit()
        with app_sessions() as s:
            assert s.query(RequestCandidate).one().poster_path == "/art.jpg"

    def test_a_resurfaced_title_keeps_its_artwork_when_the_new_pass_has_none(self, app_sessions: sessionmaker):
        """The retain rule, and the ONLY way rows queued before 0044 ever get artwork.

        A later run can surface the same title from a poster-less source (Trakt, the web search). If
        that blanked the stored path, the inbox would lose artwork it already had — and the backfill
        the migration relies on would never happen, because it IS this expression.
        """
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, poster_path="/art.jpg")]))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([_title(1, poster_path="")]))
            s.commit()
        with app_sessions() as s:
            assert s.query(RequestCandidate).one().poster_path == "/art.jpg"

    def test_a_resurfaced_title_gains_artwork_it_did_not_have(self, app_sessions: sessionmaker):
        # The backfill direction: a row stored before 0044 (or from a poster-less source) picks the
        # artwork up on the first run that re-surfaces it with one.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, poster_path="")]))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([_title(1, poster_path="/later.jpg")]))
            s.commit()
        with app_sessions() as s:
            assert s.query(RequestCandidate).one().poster_path == "/later.jpg"

    def test_overview_is_persisted_on_insert(self, app_sessions: sessionmaker):
        # Same gap the poster test above exists to close: the engine chain can be perfect and the
        # synopsis still never reach the database if `_candidate_row` doesn't carry it.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, overview="A synopsis.")]))
            s.commit()
        with app_sessions() as s:
            assert s.query(RequestCandidate).one().overview == "A synopsis."

    def test_a_resurfaced_title_keeps_its_synopsis_when_the_new_pass_has_none(self, app_sessions: sessionmaker):
        """The retain rule for text, and the ONLY way rows queued before 0071 ever get a synopsis."""
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, overview="A synopsis.")]))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([_title(1, overview="")]))
            s.commit()
        with app_sessions() as s:
            assert s.query(RequestCandidate).one().overview == "A synopsis."

    def test_a_resurfaced_title_gains_a_synopsis_it_did_not_have(self, app_sessions: sessionmaker):
        # The backfill direction — the whole migration note for 0071 is this expression.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, overview="")]))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([_title(1, overview="Filled in later.")]))
            s.commit()
        with app_sessions() as s:
            assert s.query(RequestCandidate).one().overview == "Filled in later."

    def test_pending_titles_now_in_the_library_are_dropped(self, app_sessions: sessionmaker):
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1), _title(2)]))
            s.commit()
        # Next run: title 1 has since arrived in the library, so it should leave the inbox; a run
        # with nothing newly queued must still prune.
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([], present={(1, MediaType.MOVIE)}))
            s.commit()
        with app_sessions() as s:
            assert {r.tmdb_id for r in s.query(RequestCandidate).all()} == {2}

    def test_pending_titles_an_arr_now_tracks_are_dropped(self, app_sessions: sessionmaker):
        # ONE PIECE case: added to Sonarr by hand (or by a send that predates the ledger) but
        # unaired/undownloaded, so never in Plex — only the arr-presence prune can clear the row.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1), _title(2, media_type=MediaType.SHOW)]))
            s.add(RequestCandidate(tmdb_id=1, media_type="show", title="x", rating=1.0, vote_count=1, status="sent"))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([], arr_present={(1, "movie"), (1, "show"), (2, "show")}))
            s.commit()
        with app_sessions() as s:
            rows = [(r.tmdb_id, r.media_type, r.status) for r in s.query(RequestCandidate).all()]
            assert rows == [(1, "show", "sent")]  # both pending pruned; the sent ledger row survives

    def test_a_title_pruned_as_present_is_not_re_queued_the_same_run(self, app_sessions: sessionmaker):
        # Issue #104. The two answers to "does Sonarr have this show?" can disagree — the pool drop
        # matches on TVDB, `arr_present` on Sonarr's own tmdbId — so one run can both prune a pending
        # row as present AND re-queue the same title. Deleting and re-inserting one unique key in a
        # single flush dies with an IntegrityError, because SQLAlchemy emits the INSERT before the
        # DELETE — and the whole run's report was lost with it, not just the inbox row.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, media_type=MediaType.SHOW)]))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([_title(1, media_type=MediaType.SHOW)], arr_present={(1, "show")}))
            s.commit()
        with app_sessions() as s:
            # The arr has it: the prune wins, and the run does not put it straight back.
            assert s.query(RequestCandidate).all() == []

    def test_a_title_present_but_never_queued_before_is_not_inserted(self, app_sessions: sessionmaker):
        # Same disagreement, first sighting: nothing to prune, so the queued copy would land a row
        # for a title the arr already tracks — an inbox entry the NEXT run would only delete again.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, media_type=MediaType.SHOW)], arr_present={(1, "show")}))
            s.commit()
        with app_sessions() as s:
            assert s.query(RequestCandidate).all() == []

    def test_a_key_reaching_the_persist_twice_lands_one_row(self, app_sessions: sessionmaker):
        # Belt and braces for #104. The engine dedupes `queued` before it gets here, but the crash
        # this guards is worth a barrier in BOTH modules: two copies of one key cost the entire run's
        # report, not the duplicate row. Registering each insert makes the second copy a refresh.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, demand=2), _title(1, demand=5), _title(2)]))
            s.commit()
        with app_sessions() as s:
            rows = {(r.tmdb_id, r.demand) for r in s.query(RequestCandidate).all()}
            assert rows == {(1, 5), (2, 2)}  # the later copy refreshed the first

    def test_a_sent_key_reaching_the_persist_twice_lands_one_row(self, app_sessions: sessionmaker):
        # Same barrier on the sent pass, where a fresh insert is followed by a second copy of the key.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([], sent=[_title(1), _title(1)]))
            s.commit()
        with app_sessions() as s:
            row = s.query(RequestCandidate).one()
            assert (row.tmdb_id, row.status) == (1, "sent")

    def test_a_title_the_run_sent_survives_the_present_prune(self, app_sessions: sessionmaker):
        # The send is the newer fact and the one worth keeping: filing it as `sent` is what stops the
        # title being re-requested every night. So the prune must leave its row for the sent pass,
        # rather than deleting it into the same delete-then-insert collision.
        with app_sessions() as s:
            persist_request_queue(s, 1, _report([_title(1, media_type=MediaType.SHOW)]))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(
                s, 2, _report([], arr_present={(1, "show")}, sent=[_title(1, media_type=MediaType.SHOW)])
            )
            s.commit()
        with app_sessions() as s:
            row = s.query(RequestCandidate).one()
            assert (row.tmdb_id, row.media_type, row.status) == (1, "show", "sent")
            assert row.sent_at is not None

    @pytest.mark.parametrize("status", ["sent", "rejected"])
    def test_present_does_not_drop_sent_or_rejected(self, status, app_sessions: sessionmaker):
        with app_sessions() as s:
            s.add(RequestCandidate(tmdb_id=1, media_type="movie", title="x", rating=1.0, vote_count=1, status=status))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([], present={(1, MediaType.MOVIE)}))
            s.commit()
        with app_sessions() as s:
            # A handled title being in the library is expected. Dropping a rejected one would forget the owner's no.
            assert s.query(RequestCandidate).one().status == status

    def test_sent_or_rejected_rows_are_left_untouched(self, app_sessions: sessionmaker):
        with app_sessions() as s:
            s.add(
                RequestCandidate(
                    tmdb_id=1, media_type="movie", title="old", rating=1.0, vote_count=1, status="rejected"
                )
            )
            s.add(RequestCandidate(tmdb_id=2, media_type="movie", title="old", rating=1.0, vote_count=1, status="sent"))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 5, _report([_title(1, demand=9, rating=9.9), _title(2, demand=9)]))
            s.commit()
        with app_sessions() as s:
            by_id = {r.tmdb_id: r for r in s.query(RequestCandidate).all()}
            # A dismissed title must not reappear, and a sent one must not be re-queued as pending.
            assert by_id[1].status == "rejected" and by_id[1].demand == 1
            assert by_id[2].status == "sent" and by_id[2].demand == 1


class TestAnUnreadCardLanguage:
    @pytest.mark.parametrize(("unread", "kept"), [(True, "Deutsch"), (False, "English")])
    def test_the_stored_text_survives_only_when_it_could_not_be_read(self, app_sessions, unread, kept):
        def text(word: str, **kw) -> MissingTitle:
            return _title(1, title=word, overview=word, poster_path=f"/{word}.jpg", **kw)

        with app_sessions() as s:
            persist_request_queue(s, 1, _report([text("Deutsch")]))
            s.commit()
        with app_sessions() as s:
            persist_request_queue(s, 2, _report([text("English", text_unread=unread)]))
            s.commit()
        with app_sessions() as s:
            row = s.query(RequestCandidate).one()
            assert (row.title, row.overview, row.poster_path) == (kept, kept, f"/{kept}.jpg")


class TestWhatALaterRunKeeps:
    """A pending row resurfaced by a later run: what that run does not know must not be blanked."""

    def _persist_twice(self, sessions: sessionmaker, first: MissingTitle, second: MissingTitle) -> RequestCandidate:
        for run_id, title in ((1, first), (2, second)):
            with sessions() as s:
                persist_request_queue(s, run_id, _report([title]))
                s.commit()
        with sessions() as s:
            return s.query(RequestCandidate).one()

    @pytest.mark.parametrize(
        ("first", "second", "kept"),
        [
            pytest.param(
                "Sonarr returned HTTP 503",
                "max_per_run (5) already filled",
                "Sonarr returned HTTP 503",
                id="a-hold-note-does-not-erase-a-failure",
            ),
            pytest.param(
                "Sonarr returned HTTP 503",
                "Sonarr returned HTTP 500",
                "Sonarr returned HTTP 500",
                id="a-newer-failure-replaces-it",
            ),
            pytest.param(
                "rating below auto_min_rating (8.0)",
                "max_per_run (5) already filled",
                "max_per_run (5) already filled",
                id="a-newer-hold-note-replaces-a-hold-note",
            ),
        ],
    )
    def test_the_stored_reason(self, app_sessions: sessionmaker, first, second, kept):
        titles = (_title(1, detail=d, send_failed="HTTP" in d) for d in (first, second))  # the failures; rest are notes
        row = self._persist_twice(app_sessions, *titles)
        assert row.detail == kept

    def test_a_blank_language_imdb_id_and_row_keep_the_stored_values(self, app_sessions: sessionmaker):
        row = self._persist_twice(
            app_sessions, _title(1, language="ko", imdb_id="tt0000001", row_slug="gems"), _title(1)
        )
        assert (row.language, row.imdb_id, row.row_slug) == ("ko", "tt0000001", "gems")

    def test_a_second_send_report_leaves_the_send_time(self, app_sessions: sessionmaker):
        stamps = []
        for run_id in (1, 2):
            with app_sessions() as s:
                persist_request_queue(s, run_id, _report([], sent=[_title(1)]))
                s.commit()
            with app_sessions() as s:
                stamps.append(s.query(RequestCandidate).one().sent_at)
        assert stamps[0] is not None
        assert stamps[1] == stamps[0]


class TestEveryQueueReasonIsAThresholdNotAFailure:
    """A title held back from auto-send carries a note, never a failed send: a failed send outlives the notes of
    later runs."""

    def test_no_reason_the_gate_holds_a_title_for_is_a_failed_send(self):
        radarr, sonarr = ArrTarget("http://radarr", "k", 1, "/m"), ArrTarget("http://sonarr", "k", 1, "/t")
        seerr = SeerrTarget("http://seerr", "k")
        arr = RequestConfig(auto_send=True, radarr=radarr, sonarr=sonarr, auto_min_demand=1, auto_min_rating=0.0)
        overseerr = replace(arr, target="overseerr", overseerr=seerr)
        movie, show = _title(1, rating=8.0), _title(1, media_type=MediaType.SHOW, rating=8.0)
        key = movie.key
        refusal = Refusal("Radarr returned HTTP 400", SendSetup.of(arr, MediaType.MOVIE))
        cases: list[tuple[RequestConfig, MissingTitle, dict]] = [
            (replace(arr, auto_send=False), movie, {}),
            (replace(arr, radarr=None), movie, {}),
            (replace(arr, sonarr=None), show, {}),
            (replace(overseerr, overseerr=None), movie, {}),
            (arr, show, {"no_tvdb": {show.key}}),
            (replace(overseerr, sonarr_monitor="pilot"), show, {}),
            (arr, movie, {"refused": {key: refusal}}),
            (arr, replace(movie, excluded=True), {}),
            (overseerr, replace(movie, excluded=True), {}),
            (arr, movie, {"holds": {key: "genre Music"}}),
            (replace(arr, auto_min_demand=99), movie, {}),
            (replace(arr, auto_min_rating=9.9), movie, {}),
            (replace(arr, language_mode="prefer", min_rating_other=9.9), replace(movie, language="ko"), {}),
        ]

        reasons = []
        for cfg, title, extra in cases:
            eligible, held_back = _auto_eligible(cfg, [replace(title)], Counter(), **extra)
            assert not eligible, (cfg, extra)
            assert not held_back[0].send_failed, held_back[0].detail
            reasons.append(held_back[0].detail)

        assert len(set(reasons)) == len(reasons), "each case holds for its own reason"
        # Only the owner's request filter is named to the inbox as a hold.
        assert [held_by(text) for text in reasons if held_by(text)] == ["genre Music"]


_KEYS = st.sampled_from([(1, MediaType.MOVIE), (1, MediaType.SHOW), (2, MediaType.MOVIE), (3, MediaType.SHOW)])


class TestOneRowPerTitleHolds:
    """Issue #104's real invariant: NO report shape may make the persist raise.

    The bug was never about one title — it was that a single duplicate key costs the ENTIRE run's
    report, the whole `persist_report` transaction rolling back with it. Hand-picked cases proved the
    two routes found by reading the code; this proves there is no third, across every combination of
    what a run can claim: rows already in the inbox in any status, titles queued, titles sent, and
    either presence check reporting the title as already there — including the contradictory shapes
    the engine should never emit, since the engine is the module the barrier exists to be independent
    of.
    """

    @given(
        pre=st.lists(st.tuples(_KEYS, st.sampled_from(["pending", "sent", "rejected"])), max_size=4),
        queued=st.lists(_KEYS, max_size=4),
        sent=st.lists(_KEYS, max_size=4),
        present=st.lists(_KEYS, max_size=4),
        held=st.lists(_KEYS, max_size=4),
    )
    @example(
        pre=[((1, MediaType.MOVIE), "pending")],
        queued=[(1, MediaType.MOVIE)],
        sent=[(1, MediaType.MOVIE)],
        present=[(1, MediaType.MOVIE)],
        held=[],
    )
    @settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
    def test_no_report_shape_can_break_the_persist(self, app_sessions, pre, queued, sent, present, held):
        with app_sessions() as s:
            s.query(RequestCandidate).delete()
            s.commit()
        with app_sessions() as s:
            for (tmdb_id, media_type), status in dict(pre).items():
                s.add(
                    RequestCandidate(
                        tmdb_id=tmdb_id,
                        media_type=media_type.value,
                        title="x",
                        rating=1.0,
                        vote_count=1,
                        status=status,
                    )
                )
            s.commit()

        report = _report(
            [_title(tmdb_id, media_type=media_type) for tmdb_id, media_type in queued],
            sent=[_title(tmdb_id, media_type=media_type) for tmdb_id, media_type in sent],
            arr_present={(tmdb_id, media_type.value) for tmdb_id, media_type in present},
            present={(tmdb_id, media_type) for tmdb_id, media_type in held},
        )
        with app_sessions() as s:
            persist_request_queue(s, 1, report)
            s.commit()  # the assertion IS this line: a duplicate key here loses the whole report

        with app_sessions() as s:
            after = {(r.tmdb_id, r.media_type): r.status for r in s.query(RequestCandidate).all()}

        def stored(keys) -> set:
            return {(tmdb_id, media_type.value) for tmdb_id, media_type in keys}

        sent_keys = stored(sent)
        for key, status in {(k[0], k[1].value): v for k, v in dict(pre).items()}.items():
            if status != "pending":
                # An owner-actioned row is never deleted or put back in the queue.
                assert after[key] == ("sent" if key in sent_keys else status)
        assert all(after[key] == "sent" for key in sent_keys)
        for key in (stored(present) | stored(held)) - sent_keys:
            assert after.get(key) != "pending", "a title already on the server must not wait in the inbox"


@pytest.mark.parametrize("tagged", [True, False])
def test_a_run_keeps_who_asked_through_an_ai_row_or_a_watchlist(app_sessions: sessionmaker, tagged):
    asked = [
        {"user": "Zelda", "row": "Agent", "seed": "", "source": "agent", "row_slug": "agent", "account_id": 5},
        {"user": "Old", "row": "Picks", "seed": "", "source": "trakt", "row_slug": "picked"},
    ]
    with app_sessions() as s:
        s.add(User(plex_account_id=5, username="Zelda", slug="zelda", enabled=True, user_type="shared"))
        s.add(
            RequestCandidate(
                tmdb_id=1,
                media_type="movie",
                title="t1",
                status="pending",
                demand=2,
                wanters=["Old", "Zelda"],
                tags=["old", "zelda"] if tagged else [],
                why=asked,
            )
        )
        s.commit()
    new = _title(
        1,
        demand=1,
        wanters={"Maya"},
        tags={"maya"} if tagged else set(),
        why=[RequestWhy("Maya", "Picks", source="trakt", row_slug="picked")],
    )

    for run_id in (2, 3):
        with app_sessions() as s:
            persist_request_queue(s, run_id, _report([new]))
            s.commit()

    with app_sessions() as s:
        row = s.query(RequestCandidate).one()
        assert [(why["user"], why["source"]) for why in row.why] == [("Maya", "trakt"), ("Zelda", "agent")]
        assert (row.demand, row.wanters) == (2, ["Maya", "Zelda"])
        assert row.tags == (["maya", "zelda"] if tagged else [])
