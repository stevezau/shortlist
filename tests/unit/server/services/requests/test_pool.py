"""Storing each person's missing titles after a run."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from shortlist.engine.models import MediaType, PickPool, PoolTitle, UserRunReport
from shortlist.server.db.models import Collection, MissingPick, Run, User
from shortlist.server.services.requests.pool import POOL_SIZE, finding_rows, pool_of, row_for, save_pool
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
