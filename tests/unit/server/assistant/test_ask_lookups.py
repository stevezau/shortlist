"""What Ask Shortlist looks up itself: one person's watching, why a title was picked, problems, the library."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from shortlist.engine.library.table import TitleRow
from shortlist.engine.models import MediaType
from shortlist.server.assistant import ask_lookups
from shortlist.server.db.models import (
    Collection,
    Delivery,
    Job,
    PickRow,
    Run,
    RunSharedRow,
    RunUser,
    Server,
    SharedRowWatch,
    User,
    WatchedTitle,
    WatchSyncState,
    iso_utc,
)
from shortlist.server.services.audit import add_audit
from shortlist.server.services.library.find import Filters
from shortlist.server.services.runs.service import RunService
from tests.unit.server.services import chatgpt_support
from tests.watch_fixtures import live_row, personal_delivery, shared_delivery

NOW = datetime.now(UTC)


@pytest.fixture
def state(app_sessions, tmp_path) -> SimpleNamespace:
    state = chatgpt_support.app_state(app_sessions, tmp_path)
    state.run_service = RunService(app_sessions, SimpleNamespace(), state.secrets, library_db=tmp_path / "library.db")
    state.run_service.library_table.replace_section(
        "1",
        "sig",
        [
            TitleRow("1", 1, 1, MediaType.MOVIE, "Heat", year=1995, genres="Crime", content_rating="R", minutes=170),
            TitleRow(
                "1", 2, 2, MediaType.MOVIE, "Clueless", year=1995, genres="Comedy", content_rating="PG-13", minutes=97
            ),
            TitleRow("1", 3, 3, MediaType.MOVIE, "Dune", year=2021, genres="Science Fiction", content_rating="PG-13"),
        ],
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

        answer = ask_lookups.person_watches(state, "Sarah", "30")

        assert answer["everything_on_plex"]["titles"] == 30
        assert answer["picked_by_a_row_first"]["titles"] == 2
        assert [
            (line["title"], line["row"], line["outcome"]) for line in answer["picked_by_a_row_first"]["newest"]
        ] == [
            ("Gone From Plex", "Popular Here", "watching"),
            ("Heat", "Hidden Gems", "finished"),
        ]

    def test_a_series_says_how_far_they_got(self, state):
        _add(state, _watched(1, 9, "Severance", media_type="show", viewed_leaf_count=3, leaf_count=19))

        (line,) = ask_lookups.person_watches(state, "Sarah", "30")["everything_on_plex"]["newest"]

        assert (line["kind"], line["episodes_watched"]) == ("show", "3 of 19")

    @pytest.mark.parametrize("name", ["mike", "MIKE", " Mike "])
    def test_a_whole_name_is_found_in_any_case(self, state, name):
        assert ask_lookups.person_watches(state, name, "30")["person"] == "mike"

    @pytest.mark.parametrize("name", ["jane", "Jane Doe", "jane.doe", "jane.doe@(hidden)", "jane.doe@example.com"])
    def test_a_whole_word_of_one_persons_names_is_enough(self, state, name):
        account = {
            "plex_account_id": 9,
            "username": "jane.doe@example.com",
            "slug": "jane",
            "friendly_name": "Jane Doe",
        }
        _add(state, User(id=9, enabled=True, user_type="shared", **account))

        assert ask_lookups.person_watches(state, name, "30")["person"] == "Jane Doe"

    @pytest.mark.parametrize(("name", "account"), [("mike@(hidden)", 9), ("mike@example.com", 9), ("mike", 2)])
    def test_an_address_is_never_mixed_up_with_the_name_it_starts_with(self, state, name, account):
        _add(state, User(id=9, plex_account_id=9, username="mike@example.com", slug="mike-2", user_type="shared"))

        with state.sessions() as session:
            assert ask_lookups._person(session, name).id == account

    @pytest.mark.parametrize(("name", "close"), [("ara", "Sarah"), ("mikae", "mikaela"), ("mi", "mike, mikaela")])
    def test_a_part_of_a_word_suggests_names_and_answers_about_nobody(self, state, name, close):
        with pytest.raises(ToolError, match=f"Close names: {close}. Ask the owner who they mean."):
            ask_lookups.person_watches(state, name, "30")

    def test_a_name_two_people_share_asks_which(self, state):
        with state.sessions() as session:
            session.get_one(User, 2).nickname = "Sam Lee"
            session.get_one(User, 3).nickname = "Sam Park"
            session.commit()

        with pytest.raises(ToolError, match="Close names: Sam Lee, Sam Park"):
            ask_lookups.person_watches(state, "sam", "30")

    def test_a_history_plex_never_gave_is_not_told_as_nothing_watched(self, state):
        assert "watches can be missing" in ask_lookups.person_watches(state, "Sarah", "30")["plex_history_read"]

        _add(state, WatchSyncState(user_id=1, section_key="1", last_full_at=NOW, item_count=0))

        assert ask_lookups.person_watches(state, "Sarah", "30")["plex_history_read"] == iso_utc(NOW)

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


def _deliver(state, run_id: int, *picks: PickRow, user_id: int = 1) -> None:
    """A run that put these picks on Plex in one person's row, by the app's own ledger."""
    with state.sessions() as session:
        session.add(_run(run_id))
        session.flush()
        session.add_all(picks)
        live_row(session, user_id, "gems", "1")
        personal_delivery(session, run_id, user_id=user_id, slug="gems")
        session.commit()


def _deliver_shared(state, run_id: int, *picks: dict, audience=None, muted=()) -> None:
    titles = [{"media_type": "movie", "rating_key": 1, **pick} for pick in picks]
    with state.sessions() as session:
        report = {"collection_slug": "popular", "row_title": "Popular", "status": "ok", "delivered_at": NOW}
        session.add_all([_run(run_id), RunSharedRow(run_id=run_id, picks=titles, **report)])
        if session.get(Delivery, ("popular", "shared_popular", "1")) is None:
            ledger = {"user_slug": "shared_popular", "collection_slug": "popular", "library_key": "1"}
            session.add(Delivery(rating_key=1, **ledger))
        session.flush()
        shared_delivery(session, run_id, slug="popular", audience=audience, muted=muted)
        session.commit()


class TestFindPicks:
    def test_a_pick_comes_with_the_reason_it_recorded(self, state):
        dune = _pick(
            1,
            1,
            3,
            "Dune",
            reason="Because you watched Arrival",
            seed_title="Arrival",
            sources="library_similar,theme_named",
        )
        _deliver(state, 1, dune)

        (pick,) = ask_lookups.find_picks(state, "Sarah", "dune")["picks"]

        assert pick["person"] == "Sarah" and pick["row"] == "Hidden Gems" and pick["in_the_row_now"]
        assert (pick["reason"], pick["like"]) == ("Because you watched Arrival", "Arrival")
        assert pick["found_by"] == ["Similar titles in your library"]

    def test_with_no_title_only_what_their_rows_hold_now_is_listed(self, state):
        _deliver(state, 1, _pick(1, 1, 1, "Heat"))
        _deliver(state, 2, _pick(1, 2, 3, "Dune"))
        _deliver(state, 3, _pick(2, 3, 2, "Clueless"), user_id=2)

        answer = ask_lookups.find_picks(state, "Sarah", "")

        assert [pick["title"] for pick in answer["picks"]] == ["Dune"]

    def test_a_list_cut_short_still_counts_the_titles_in_every_row(self, state):
        _deliver(state, 1, *[_pick(1, 1, number, f"Film {number}") for number in range(1, 31)])
        _deliver_shared(state, 2, {"tmdb_id": 3, "title": "Dune"})

        answer = ask_lookups.find_picks(state, "Sarah", "")

        assert answer["titles_in_each_row"] == {"Hidden Gems": 30, "Popular": 1}
        assert (answer["found"], len(answer["picks"])) == (31, 25)

    def test_a_newer_pick_that_never_reached_plex_does_not_hide_the_one_that_did(self, state):
        _deliver(state, 1, _pick(1, 1, 1, "Heat", reason="On Plex"))
        _add(state, _run(2), _pick(1, 2, 1, "Heat", reason="Never written"))

        (pick,) = ask_lookups.find_picks(state, "Sarah", "heat")["picks"]

        assert (pick["in_the_row_now"], pick["reason"]) == (True, "On Plex")

    def test_a_title_the_row_has_dropped_says_so(self, state):
        _deliver(state, 1, _pick(1, 1, 1, "Heat", reason="Tense"))
        _deliver(state, 2, _pick(1, 2, 3, "Dune"))

        (pick,) = ask_lookups.find_picks(state, "Sarah", "heat")["picks"]

        assert (pick["in_the_row_now"], pick["reason"]) == (False, "Tense")

    def test_a_row_taken_off_plex_holds_nothing_now(self, state):
        _deliver(state, 1, _pick(1, 1, 1, "Heat"))
        with state.sessions() as session:
            session.delete(session.get_one(Delivery, ("gems", "sarah", "1")))
            session.commit()

        assert ask_lookups.find_picks(state, "Sarah", "")["found"] == 0
        assert not ask_lookups.find_picks(state, "Sarah", "heat")["picks"][0]["in_the_row_now"]

    def test_a_cleared_run_history_changes_nothing(self, state):
        _deliver(state, 1, _pick(1, 1, 1, "Heat"))
        with state.sessions() as session:
            session.query(PickRow).update({PickRow.run_id: None})
            session.commit()

        assert ask_lookups.find_picks(state, "Sarah", "")["found"] == 1

    def test_a_deleted_rows_picks_are_left_out(self, state):
        _add(state, _run(1), _pick(1, 1, 3, "Dune", collection_slug="deleted-row"))

        assert ask_lookups.find_picks(state, "Sarah", "dune")["found"] == 0

    def test_a_kept_title_is_one_line(self, state):
        _deliver(state, 1, _pick(1, 1, 1, "Heat"))
        _deliver(state, 2, _pick(1, 2, 1, "Heat"))

        answer = ask_lookups.find_picks(state, "", "Heat")

        assert answer["found"] == 1 and answer["picks"][0]["in_the_row_now"]

    def test_what_is_in_a_row_now_comes_before_what_was(self, state):
        _deliver(state, 1, _pick(1, 1, 1, "Heat"))
        _deliver(state, 2, _pick(2, 2, 1, "Heat"), user_id=2)
        _deliver(state, 3, _pick(2, 3, 3, "Dune"), user_id=2)

        picks = ask_lookups.find_picks(state, "", "heat")["picks"]

        assert [(pick["person"], pick["in_the_row_now"]) for pick in picks] == [("Sarah", True), ("mike", False)]

    def test_a_percent_sign_is_not_a_wildcard(self, state):
        _deliver(state, 1, _pick(1, 1, 1, "Heat"))

        assert ask_lookups.find_picks(state, "", "%")["found"] == 0

    @pytest.mark.parametrize(
        ("person", "audience", "muted", "found"),
        [
            ("", [1], (), 1),
            ("Sarah", [1], (), 1),
            ("mike", [1], (), 0),
            ("mike", None, (), 1),
            ("mike", None, [2], 0),
        ],
    )
    def test_a_shared_rows_pick_is_only_for_the_people_who_get_it(self, state, person, audience, muted, found):
        dune = {"tmdb_id": 3, "title": "Dune", "year": 2021, "reason": "5 people watched it"}
        _deliver_shared(state, 1, dune, audience=audience, muted=muted)

        picks = ask_lookups.find_picks(state, person, "dune")["picks"]

        assert [(pick["row"], pick["reason"]) for pick in picks] == [("Popular", "5 people watched it")] * found

    def test_a_shared_row_that_came_back_empty_holds_nothing(self, state):
        _deliver_shared(state, 1, {"tmdb_id": 3, "title": "Dune"})
        _deliver_shared(state, 2)

        assert ask_lookups.find_picks(state, "", "dune")["found"] == 0

    def test_with_neither_the_owner_is_asked(self, state):
        with pytest.raises(ToolError, match="Ask the owner which title"):
            ask_lookups.find_picks(state, " ", " ")


class TestServerStatus:
    def test_a_quiet_server_lists_nothing_wrong(self, state):
        status = ask_lookups.server_status(state)

        assert (status["errors"]["total"], status["failed_jobs"]) == (0, [])
        assert (status["server"]["people"], status["server"]["films"]) == (3, 3)

    def test_an_error_is_told_in_its_own_words_and_nothing_else(self, state):
        with state.sessions() as session:
            add_audit(
                session, "email.failed", "error", account_id=987654, error="The mail server refused the password."
            )
            session.commit()

        status = ask_lookups.server_status(state)

        assert [(e["about"], e["error"]) for e in status["errors"]["newest"]] == [
            ("email.failed", "The mail server refused the password.")
        ]
        assert "987654" not in str(status["errors"])

    def test_an_error_keeps_addresses_and_account_ids_here(self, state):
        _add(state, Server(machine_id="abcdef0123456789", url="http://films.example.net:32400", owner_account_id=1))
        error = (
            "<sarah.k@example.com> refused, account_98765432, http://films.example.net:32400/?X-Plex-Token=abcdefghij01"
        )
        _add(state, Job(kind="email.send", status="failed", error=error, finished_at=NOW))
        with state.sessions() as session:
            add_audit(session, "email.failed", "error", error=error)
            session.commit()

        status = ask_lookups.server_status(state)

        said = [status["failed_jobs"][0]["error"], status["errors"]["newest"][0]["error"]]
        assert all("refused, account_<account>" in words for words in said)
        private = ("sarah.k", "98765432", "films.example.net", "abcdefghij01")
        assert not [word for word in private if word in str(status)]

    def test_a_list_cut_short_says_how_many_errors_there_were(self, state):
        with state.sessions() as session:
            for number in range(12):
                add_audit(session, "email.failed", "error", error=f"Failure {number}")
            session.commit()

        errors = ask_lookups.server_status(state)["errors"]

        assert (errors["total"], len(errors["newest"]), errors["newest"][0]["error"]) == (12, 10, "Failure 11")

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

    def test_a_length_keeps_the_short_ones_and_says_how_long_they_are(self, state):
        found = ask_lookups.search_library(state, "", "movie", Filters(max_minutes=100), "best")

        assert found["titles_that_fit"] == 1
        assert [(title["title"], title["minutes"]) for title in found["titles"]] == [("Clueless", 97)]

    def test_words_find_a_title_and_claim_no_total(self, state):
        found = ask_lookups.search_library(state, "dune", "both", Filters(), "best")

        assert [title["title"] for title in found["titles"]] == ["Dune"]
        # A model repeats any number here as how many there are.
        assert not {"titles_that_fit", "shown"} & found.keys()
        assert "no number" in found["note"]

    def test_titles_like_the_one_named_are_passed_on_apart(self, state, monkeypatch):
        table = state.run_service.library_table
        similar = SimpleNamespace(nearest=lambda to, **_: table.by_title(["Heat"]), matching=lambda words, **_: [])
        monkeypatch.setattr(state.run_service, "similar_titles", lambda: similar)

        found = ask_lookups.search_library(state, "dune", "both", Filters(), "best")

        assert [title["title"] for title in found["titles"]] == ["Dune"]
        like = found["titles_like"]
        assert (like["title"], like["year"], [title["title"] for title in like["titles"]]) == ("Dune", 2021, ["Heat"])

    def test_titles_like_one_take_no_line_from_the_matches(self, state, monkeypatch):
        table = state.run_service.library_table
        similar = SimpleNamespace(
            nearest=lambda to, **_: table.by_title(["Heat"]), matching=lambda words, **_: table.by_title(["Clueless"])
        )
        monkeypatch.setattr(state.run_service, "similar_titles", lambda: similar)
        monkeypatch.setattr(ask_lookups, "LINES", 2)

        found = ask_lookups.search_library(state, "dune", "both", Filters(), "best")

        assert [title["title"] for title in found["titles"]] == ["Dune", "Clueless"]
        assert [title["title"] for title in found["titles_like"]["titles"]] == ["Heat"]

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


def test_the_watch_report_has_everyones_figures_and_says_its_list_is_short(state):
    _deliver(state, 1, _pick(1, 1, 1, "Heat", watched_at=NOW), _pick(1, 1, 3, "Dune"))
    _add(state, _watched(1, 1, "Heat", days_ago=0), _watched(1, 2, "Clueless"))

    report = ask_lookups.watch_report(state, "30")

    assert report["each_person"] == [{"person": "Sarah", "delivered": 2, "watched": 1, "finished": 0}]
    assert [(line["person"], line["title"], line["row"]) for line in report["newest_watches"]] == [
        ("Sarah", "Heat", "Hidden Gems")
    ]
    assert "shortlist_person_watches" in report["newest_watches_note"]
    # The figures the dashboard shows, so an answer about "50%" or "9 days" can match the page.
    assert report["overall"]["viewing_share"] == {"watched": 2, "from_rows": 1, "rate": 0.5}
    assert report["overall"]["median_days_to_watch"] == 9


def test_the_ai_is_told_what_a_search_was_read_as_and_how_many_fit(state):
    found = ask_lookups.search_library(state, "films without comedy", "both", Filters(), "best")

    assert (found["read_as"], found["titles_that_fit"]) == (["without: Comedy", "media: Films"], 2)
    assert "note" not in found


def test_a_plain_search_says_nothing_was_read_into_it(state):
    assert "read_as" not in ask_lookups.search_library(state, "heat", "both", Filters(), "best")
