"""What Ask Shortlist looks up itself: one person's watching, why a title was picked, problems, the library."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType
from shortlist.server.assistant import ask_lookups
from shortlist.server.db.models import (
    Collection,
    CollectionAudience,
    Job,
    PickRow,
    Run,
    RunSharedRow,
    RunUser,
    SharedRowWatch,
    User,
    WatchedTitle,
)
from shortlist.server.services.audit import add_audit
from shortlist.server.services.library.find import Filters
from tests.unit.server.services import chatgpt_support

NOW = datetime.now(UTC)


@pytest.fixture
def state(sessions, tmp_path) -> SimpleNamespace:
    state = chatgpt_support.app_state(sessions, tmp_path)
    table = LibraryTable(tmp_path / "library.db")
    table.replace_section(
        "1",
        "sig",
        [
            TitleRow("1", 1, 1, MediaType.MOVIE, "Heat", year=1995, genres="Crime", content_rating="R"),
            TitleRow("1", 2, 2, MediaType.MOVIE, "Clueless", year=1995, genres="Comedy", content_rating="PG-13"),
            TitleRow("1", 3, 3, MediaType.MOVIE, "Dune", year=2021, genres="Science Fiction", content_rating="PG-13"),
        ],
    )
    state.run_service = SimpleNamespace(
        library_table=table, similar_titles=lambda: None, build_plex_reader=lambda: None
    )
    with state.sessions() as session:
        for number, (username, nickname) in enumerate([("sarah", "Sarah"), ("mike", None), ("mikaela", None)], 1):
            account = {"plex_account_id": number, "username": username, "slug": username, "nickname": nickname}
            session.add(User(id=number, enabled=True, user_type="shared", **account))
        session.add(Collection(id=101, slug="gems", name="Hidden Gems", build="per_person"))
        session.add(Collection(id=102, slug="popular", name="Popular Here", build="shared", audience="everyone"))
        session.commit()
    return state


def _add(state, *rows) -> None:
    with state.sessions() as session:
        for row in rows:
            session.add(row)
            session.flush()
        session.commit()


def _watched(user_id: int, tmdb_id: int, title: str, *, days_ago: float = 1, **fields) -> WatchedTitle:
    fields = {"section_key": "1", "media_type": "movie", "rating_key": tmdb_id, **fields}
    at = NOW - timedelta(days=days_ago)
    return WatchedTitle(user_id=user_id, tmdb_id=tmdb_id, title=title, viewed_at=at, **fields)


def _pick(user_id: int, run_id: int, tmdb_id: int, title: str, **fields) -> PickRow:
    fields = {"collection_slug": "gems", "section_key": "1", "library": "Movies", "rank": 1, **fields}
    fields = {"created_at": NOW - timedelta(days=10 - run_id), "media_type": "movie", "rating_key": tmdb_id, **fields}
    return PickRow(user_id=user_id, run_id=run_id, tmdb_id=tmdb_id, title=title, **fields)


def _run(run_id: int, **fields) -> Run:
    return Run(id=run_id, **{"trigger": "schedule", "status": "ok", "stats": {}, **fields})


class TestPersonWatches:
    def test_someone_past_the_newest_on_the_server_still_has_their_watches(self, state):
        _add(state, *[_watched(2, number, f"Film {number}", days_ago=1) for number in range(100, 130)])
        _add(state, _watched(1, 3, "Dune", days_ago=20, year=2021))

        answer = ask_lookups.person_watches(state, "Sarah", "30")

        assert (answer["person"], answer["everything_on_plex"]["titles"]) == ("Sarah", 1)
        assert [(line["title"], line["kind"], line["from_row"]) for line in answer["everything_on_plex"]["newest"]] == [
            ("Dune", "film", None)
        ]

    def test_the_period_is_kept_to(self, state):
        _add(state, _watched(1, 1, "Heat", days_ago=20), _watched(1, 2, "Clueless", days_ago=2))

        def titles(days: str) -> list[str]:
            return [
                line["title"]
                for line in ask_lookups.person_watches(state, "sarah", days)["everything_on_plex"]["newest"]
            ]

        assert titles("7") == ["Clueless"]
        assert titles("all") == ["Clueless", "Heat"]

    def test_a_copied_watch_counts_on_the_day_it_happened(self, state):
        _add(state, _watched(1, 1, "Heat", days_ago=1, source_viewed_at=NOW - timedelta(days=200)))

        assert ask_lookups.person_watches(state, "Sarah", "30")["everything_on_plex"]["newest"] == []

    def test_a_title_in_two_libraries_is_one_watch(self, state):
        _add(state, _watched(1, 1, "Heat"), _watched(1, 1, "Heat", section_key="2", days_ago=3))

        assert ask_lookups.person_watches(state, "Sarah", "30")["everything_on_plex"]["titles"] == 1

    def test_each_watch_names_the_row_it_came_from(self, state):
        _add(state, _run(1), _watched(1, 1, "Heat"), _watched(1, 2, "Clueless"), _watched(1, 3, "Dune"))
        _add(
            state,
            _pick(1, 1, 1, "Heat", watched_at=NOW),
            _pick(2, 1, 3, "Dune", watched_at=NOW),
            SharedRowWatch(user_id=1, collection_slug="popular", tmdb_id=2, media_type="movie", watched_at=NOW),
        )

        newest = ask_lookups.person_watches(state, "Sarah", "30")["everything_on_plex"]["newest"]

        assert {line["title"]: line["from_row"] for line in newest} == {
            "Heat": "Hidden Gems",
            "Clueless": "Popular Here",
            "Dune": None,
        }

    def test_what_the_rows_picked_is_all_there_whatever_plex_lists_now(self, state):
        _add(state, *[_watched(1, number, f"Film {number}") for number in range(100, 130)])
        _add(
            state,
            _run(1),
            _pick(1, 1, 1, "Heat", watched_at=NOW - timedelta(days=9), finished_at=NOW),
            _pick(1, 1, 3, "Dune", watched_at=NOW - timedelta(days=40)),
            SharedRowWatch(
                user_id=1,
                collection_slug="popular",
                tmdb_id=2,
                media_type="movie",
                title="Gone From Plex",
                watched_at=NOW - timedelta(days=2),
            ),
        )

        answer = ask_lookups.person_watches(state, "Sarah", "30")["picked_by_a_row_first"]

        assert answer["titles"] == 2
        assert [(line["title"], line["row"], line["finished"]) for line in answer["newest"]] == [
            ("Gone From Plex", "Popular Here", False),
            ("Heat", "Hidden Gems", True),
        ]

    def test_a_series_says_how_far_they_got(self, state):
        _add(state, _watched(1, 9, "Severance", media_type="show", viewed_leaf_count=3, leaf_count=19))

        (line,) = ask_lookups.person_watches(state, "Sarah", "30")["everything_on_plex"]["newest"]

        assert (line["kind"], line["episodes_watched"]) == ("show", "3 of 19")

    def test_a_part_of_one_name_is_enough_and_a_part_of_two_is_not(self, state):
        assert ask_lookups.person_watches(state, "mikae", "30")["person"] == "mikaela"
        assert ask_lookups.person_watches(state, "MIKE", "30")["person"] == "mike"
        with pytest.raises(ToolError, match="More than one person fits 'mi': mike, mikaela"):
            ask_lookups.person_watches(state, "mi", "30")

    @pytest.mark.parametrize("name", ["nobody", "", "  "])
    def test_a_name_nobody_has_is_said(self, state, name):
        with pytest.raises(ToolError, match="Nobody on this server"):
            ask_lookups.person_watches(state, name, "30")

    def test_someone_removed_is_not_answered_about(self, state):
        with state.sessions() as session:
            session.get_one(User, 1).removed_at = NOW
            session.commit()

        with pytest.raises(ToolError, match="Nobody on this server"):
            ask_lookups.person_watches(state, "Sarah", "30")


class TestFindPicks:
    def test_a_pick_comes_with_the_reason_it_recorded(self, state):
        _add(
            state,
            _run(1),
            _pick(
                1,
                1,
                3,
                "Dune",
                reason="Because you watched Arrival",
                seed_title="Arrival",
                sources="library_similar,theme_named",
            ),
        )

        (pick,) = ask_lookups.find_picks(state, "Sarah", "dune")["picks"]

        assert pick["person"] == "Sarah" and pick["row"] == "Hidden Gems" and pick["in_the_row_now"]
        assert (pick["reason"], pick["like"]) == ("Because you watched Arrival", "Arrival")
        assert pick["found_by"] == ["Similar titles in your library"]

    def test_with_no_title_only_what_the_rows_hold_now_is_listed(self, state):
        _add(state, _run(1), _run(2), _pick(1, 1, 1, "Heat"), _pick(1, 2, 3, "Dune"), _pick(2, 2, 2, "Clueless"))

        picks = ask_lookups.find_picks(state, "Sarah", "")["picks"]

        assert [pick["title"] for pick in picks] == ["Dune"]

    def test_a_title_the_row_has_dropped_says_so(self, state):
        _add(state, _run(1), _run(2), _pick(1, 1, 1, "Heat"), _pick(1, 2, 3, "Dune"))

        (pick,) = ask_lookups.find_picks(state, "Sarah", "heat")["picks"]

        assert not pick["in_the_row_now"]

    def test_a_row_that_is_off_or_deleted_holds_nothing_now(self, state):
        _add(state, _run(1), _pick(1, 1, 1, "Heat"), _pick(1, 1, 3, "Dune", collection_slug="deleted-row"))
        with state.sessions() as session:
            session.get_one(Collection, 101).enabled = False
            session.commit()

        assert ask_lookups.find_picks(state, "Sarah", "")["found"] == 0
        assert [pick["in_the_row_now"] for pick in ask_lookups.find_picks(state, "Sarah", "heat")["picks"]] == [False]
        assert ask_lookups.find_picks(state, "Sarah", "dune")["found"] == 0

    def test_a_kept_title_is_one_line(self, state):
        _add(state, _run(1), _run(2), _pick(1, 1, 1, "Heat"), _pick(1, 2, 1, "Heat"))

        answer = ask_lookups.find_picks(state, "", "Heat")

        assert answer["found"] == 1 and answer["picks"][0]["in_the_row_now"]

    def test_a_percent_sign_is_not_a_wildcard(self, state):
        _add(state, _run(1), _pick(1, 1, 1, "Heat"))

        assert ask_lookups.find_picks(state, "", "%")["found"] == 0

    @pytest.mark.parametrize(("person", "found"), [("", 1), ("Sarah", 1), ("mike", 0)])
    def test_a_shared_rows_pick_is_only_for_the_people_who_get_it(self, state, person, found):
        with state.sessions() as session:
            session.get_one(Collection, 102).audience = "subset"
            session.add(CollectionAudience(collection_id=102, user_id=1))
            session.commit()
        dune = {"title": "Dune", "year": 2021, "reason": "5 people watched it", "sources": ["tmdb_similar"]}
        _add(
            state,
            _run(1),
            RunSharedRow(
                run_id=1, collection_slug="popular", row_title="Popular", status="ok", picks=[dune], delivered_at=NOW
            ),
        )

        picks = ask_lookups.find_picks(state, person, "dune")["picks"]

        assert [(pick["row"], pick["reason"]) for pick in picks] == [("Popular", "5 people watched it")] * found

    def test_a_dry_run_is_not_what_a_shared_row_holds(self, state):
        _add(
            state,
            _run(1, dry_run=True),
            RunSharedRow(run_id=1, collection_slug="popular", status="ok", picks=[{"title": "Dune"}], delivered_at=NOW),
        )

        assert ask_lookups.find_picks(state, "", "dune")["found"] == 0

    def test_with_neither_the_owner_is_asked(self, state):
        with pytest.raises(ToolError, match="Ask the owner which title"):
            ask_lookups.find_picks(state, " ", " ")


class TestServerStatus:
    def test_a_quiet_server_lists_nothing_wrong(self, state):
        status = ask_lookups.server_status(state)

        assert (status["errors"], status["failed_jobs"]) == ([], [])
        assert (status["server"]["people"], status["server"]["films"]) == (3, 3)

    def test_an_error_is_told_in_its_own_words_and_nothing_else(self, state):
        with state.sessions() as session:
            add_audit(
                session, "email.failed", "error", account_id=987654, error="The mail server refused the password."
            )
            session.commit()

        status = ask_lookups.server_status(state)

        assert [(e["about"], e["error"]) for e in status["errors"]] == [
            ("email.failed", "The mail server refused the password.")
        ]
        assert "987654" not in str(status["errors"])

    def test_an_error_keeps_addresses_and_account_ids_here(self, state):
        error = (
            "550 <sarah.k@example.com> refused, account 98765432, http://plex.test?X-Plex-Token=abcdefghij0123456789"
        )
        _add(state, Job(kind="email.send", status="failed", error=error, finished_at=NOW))
        with state.sessions() as session:
            add_audit(session, "email.failed", "error", error=error)
            session.commit()

        status = ask_lookups.server_status(state)

        said = str([status["failed_jobs"], status["errors"], status["alerts"]])
        assert "550 <[hidden]> refused, account [hidden]" in said
        assert not any(private in said for private in ("sarah.k", "98765432", "abcdefghij0123456789"))

    @pytest.mark.parametrize("worked", [True, False])
    def test_a_failed_job_says_whether_it_has_worked_since(self, state, worked):
        at = NOW - timedelta(hours=1)
        _add(state, Job(kind="privacy.sync", status="failed", error="Plex timed out", finished_at=at))
        _add(state, Job(kind="privacy.sync", status="failed", error="Plex is down", finished_at=at))
        _add(state, Job(kind="privacy.sync" if worked else "sync.users", status="done", finished_at=NOW))

        (line,) = ask_lookups.server_status(state)["failed_jobs"]

        assert (line["job"], line["times"], line["error"]) == ("privacy.sync", 2, "Plex is down")
        assert line["worked_since"] is worked

    def test_an_old_failure_is_left_out(self, state):
        old = NOW - timedelta(days=8)
        _add(state, Job(kind="privacy.sync", status="failed", created_at=old, finished_at=old))

        assert ask_lookups.server_status(state)["failed_jobs"] == []

    def test_a_run_counts_who_failed(self, state):
        _add(state, _run(1), _run(2, status="error"), _run(3, trigger="watch"))
        _add(
            state,
            RunUser(run_id=2, user_id=1, status="error"),
            RunUser(run_id=2, user_id=2, status="ok"),
            RunSharedRow(run_id=2, collection_slug="popular", status="error"),
        )

        runs = ask_lookups.server_status(state)["last_runs"]

        assert [(run["id"], run["status"], run["people_or_rows_failed"]) for run in runs] == [
            (2, "error", 2),
            (1, "ok", 0),
        ]


class TestSearchLibrary:
    def test_filters_alone_count_every_title_that_fits(self, state):
        found = ask_lookups.search_library(state, "", "movie", Filters(year_from=1990, year_to=1999), "best")

        assert found["titles_that_fit"] == 2
        assert {title["title"] for title in found["titles"]} == {"Heat", "Clueless"}

    def test_words_find_a_title_and_claim_no_total(self, state):
        found = ask_lookups.search_library(state, "dune", "both", Filters(), "best")

        assert [title["title"] for title in found["titles"]] == ["Dune"]
        assert "best matches only" in found["titles_that_fit"]

    def test_a_genre_is_matched_whatever_its_case(self, state):
        found = ask_lookups.search_library(state, "", "both", Filters(genre="science fiction"), "best")

        assert [title["title"] for title in found["titles"]] == ["Dune"]

    @pytest.mark.parametrize(
        ("filters", "said"),
        [
            (Filters(genre="Sci-fi"), "the genre 'Sci-fi'. Use one of: Comedy, Crime, Science Fiction"),
            (Filters(age_rating="M"), "the age rating 'M'"),
            (Filters(country="Peru"), "the country 'Peru'"),
        ],
    )
    def test_a_value_no_title_has_lists_the_ones_there_are(self, state, filters, said):
        with pytest.raises(ToolError, match=said):
            ask_lookups.search_library(state, "", "both", filters, "best")

    def test_nothing_to_search_for_is_refused(self, state):
        with pytest.raises(ToolError, match="Give some words"):
            ask_lookups.search_library(state, " ", "both", Filters(), "best")


def test_the_watch_report_says_its_newest_watches_are_not_everyone(state):
    report = ask_lookups.watch_report(state, "30")

    assert "shortlist_person_watches" in report["newest_watches_note"]
