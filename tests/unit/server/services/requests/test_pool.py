"""Storing each person's missing titles after a run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from shortlist.engine.models import MediaType, PickPool, PoolTitle, UserRunReport
from shortlist.server.db.models import Collection, MissingPick, Run, User
from shortlist.server.services.requests.pool import (
    AI_FINDS_KEPT_FOR,
    POOL_SIZE,
    finding_rows,
    forget_finds,
    pool_of,
    row_for,
    save_finds,
    save_pool,
)
from shortlist.server.services.runs import persistence


def pool(*ids: int, partial: bool = False) -> PickPool:
    titles = [PoolTitle(i, MediaType.MOVIE, f"Film {i}", genres=("Drama",), score=float(i)) for i in ids]
    return PickPool(titles, partial=partial)


def add_users(session) -> list[int]:
    users = [User(plex_account_id=n, username=f"p{n}", slug=f"p{n}", enabled=True) for n in (1, 2)]
    session.add_all(users)
    session.commit()
    return [u.id for u in users]


def held(session, user_id: int) -> set[int]:
    return {t.tmdb_id for t in pool_of(session, user_id)}


def test_a_full_run_replaces_only_that_persons_pool(session):
    alex, sam = add_users(session)
    save_pool(session, alex, pool(1, 2))
    save_pool(session, sam, pool(3))
    session.commit()

    save_pool(session, alex, pool(2, 4))
    session.commit()

    assert held(session, alex) == {2, 4}
    assert held(session, sam) == {3}


def test_a_title_keeps_the_row_that_found_it(session):
    alex, sam = add_users(session)
    for person, slug in ((alex, "first"), (sam, "second")):
        session.add(Collection(slug=slug, name=slug, media="both", enabled=True))
        save_pool(session, person, PickPool([PoolTitle(1, MediaType.MOVIE, "Film 1", row_slug=slug)]))
    session.commit()

    assert [t.row_slug for t in pool_of(session, alex)] == ["first"]
    found = finding_rows(session, [1])
    assert found == {("movie", 1): {alex: "first", sam: "second"}}
    assert row_for(found["movie", 1], [sam, alex]) == "second"
    assert row_for(found["movie", 1], [99]) == "first"


def test_a_partial_run_adds_and_only_old_titles_age_out(session):
    alex, _ = add_users(session)
    save_pool(session, alex, pool(1, 2))
    session.commit()
    session.query(MissingPick).filter_by(tmdb_id=1).update({"seen_at": datetime.now(UTC) - timedelta(days=40)})
    session.commit()

    save_pool(session, alex, pool(3, partial=True))
    session.commit()

    assert held(session, alex) == {2, 3}


def test_a_partial_run_into_a_full_pool_keeps_the_best(session):
    alex, _ = add_users(session)
    save_pool(session, alex, pool(*range(101, 101 + POOL_SIZE)))
    session.commit()

    save_pool(session, alex, pool(1, 500, partial=True))
    session.commit()

    assert held(session, alex) == {500, *range(102, 101 + POOL_SIZE)}


def test_a_persons_report_is_stored_unless_the_run_was_a_dry_run(session):
    alex, _ = add_users(session)
    user = session.get(User, alex)
    report = UserRunReport(username="p1", slug="p1", status="ok", missing_picks=pool(5))
    session.add(Run(id=1, trigger="manual"))
    session.add(Run(id=2, trigger="manual"))
    session.commit()

    persistence._persist_user_report(session, 1, user, report, True)
    session.commit()
    assert held(session, alex) == set()

    persistence._persist_user_report(session, 2, user, report, False)
    session.commit()
    assert held(session, alex) == {5}


def test_a_failed_persons_report_leaves_the_pool_alone(session):
    alex, _ = add_users(session)
    save_pool(session, alex, pool(1))
    session.add(Run(id=1, trigger="manual"))
    session.commit()

    failed = UserRunReport(username="p1", slug="p1", status="error", error="boom")
    persistence._persist_user_report(session, 1, session.get(User, alex), failed, False)
    session.commit()

    assert held(session, alex) == {1}


def ask_row(session, titles_from: str = "both", slug: str = "ask") -> Collection:
    row = Collection(slug=slug, name=slug, media="both", enabled=True, trailer_row=True, titles_from=titles_from)
    session.add(row)
    session.commit()
    return row


def by_rows(*ids: int, partial: bool = False) -> PickPool:
    return PickPool([PoolTitle(i, MediaType.MOVIE, f"Film {i}", row_slug="picked") for i in ids], partial=partial)


def finds(*ids: int) -> list[PoolTitle]:
    return [PoolTitle(i, MediaType.MOVIE, f"Film {i}", year=2020, rating=7.5, votes=900) for i in ids]


def test_a_row_takes_its_titles_from_the_rows_the_ai_or_both(session):
    alex, sam = add_users(session)
    rows, ai, both = (ask_row(session, source, slug=source) for source in ("rows", "ai", "both"))
    save_pool(session, alex, by_rows(1, 2))
    save_finds(session, alex, ai, finds(2, 3))
    save_finds(session, alex, both, finds(4))
    session.commit()

    def ids(row) -> set[int]:
        return {t.tmdb_id for t in pool_of(session, alex, row)}

    assert ids(rows) == {1, 2}
    assert ids(ai) == {2, 3}
    assert ids(both) == {1, 2, 4}, "another row's finds were made for that row's words"
    assert held(session, alex) == {1, 2, 3, 4}
    assert pool_of(session, sam, ai) == []


def test_what_the_ai_found_outlasts_the_runs_that_do_not_find_it(session):
    alex, _ = add_users(session)
    row = ask_row(session)
    save_pool(session, alex, by_rows(1, 2))
    save_finds(session, alex, row, finds(2, 3))
    session.commit()

    save_pool(session, alex, by_rows(1))
    session.commit()
    assert held(session, alex) == {1, 2, 3}
    row.titles_from = "rows"
    assert {t.tmdb_id for t in pool_of(session, alex, row)} == {1}, "no row finds 2 any more"

    long_ago = datetime.now(UTC) - AI_FINDS_KEPT_FOR - timedelta(days=1)
    session.query(MissingPick).filter(MissingPick.ai_found_at.isnot(None)).update({"ai_found_at": long_ago})
    save_pool(session, alex, by_rows(1))
    session.commit()
    assert held(session, alex) == {1}


def test_an_old_find_counts_for_nobody_before_a_run_clears_it(session):
    alex, _ = add_users(session)
    row = ask_row(session, "ai")
    save_finds(session, alex, row, finds(1))
    save_pool(session, alex, by_rows(2))
    save_finds(session, alex, row, finds(2))
    long_ago = datetime.now(UTC) - AI_FINDS_KEPT_FOR - timedelta(days=1)
    session.query(MissingPick).update({"ai_found_at": long_ago})
    session.commit()

    assert held(session, alex) == {2}, "the picks email reads the whole pool"
    assert pool_of(session, alex, row) == []


def test_partial_runs_let_go_of_what_no_row_found_for_a_month_though_the_ai_did(session):
    alex, _ = add_users(session)
    row = ask_row(session)
    save_pool(session, alex, by_rows(1))
    save_finds(session, alex, row, finds(1))
    session.query(MissingPick).update({"seen_at": datetime.now(UTC) - timedelta(days=31)})
    save_pool(session, alex, by_rows(5, partial=True))
    session.commit()

    assert held(session, alex) == {1, 5}
    row.titles_from = "rows"
    assert {t.tmdb_id for t in pool_of(session, alex, row)} == {5}


def test_the_ais_finds_take_no_place_from_what_the_rows_found(session):
    alex, _ = add_users(session)
    save_finds(session, alex, ask_row(session), finds(1, 2))
    save_pool(session, alex, pool(*range(101, 101 + POOL_SIZE)))
    session.commit()

    assert held(session, alex) == {1, 2, *range(101, 101 + POOL_SIZE)}


def test_forgetting_one_rows_finds_keeps_what_the_rows_and_other_ais_found(session):
    alex, _ = add_users(session)
    mine, other = ask_row(session, "ai", slug="mine"), ask_row(session, "ai", slug="other")
    save_pool(session, alex, by_rows(1))
    save_finds(session, alex, mine, finds(1, 2))
    save_finds(session, alex, other, finds(3))
    session.commit()

    forget_finds(session, mine)
    session.commit()

    assert held(session, alex) == {1, 3}
    assert pool_of(session, alex, mine) == []
    assert {t.tmdb_id for t in pool_of(session, alex, other)} == {3}
