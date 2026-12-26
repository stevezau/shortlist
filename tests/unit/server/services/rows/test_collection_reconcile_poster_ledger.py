"""Poster reset for a row whose title cannot be rendered: the delivery ledger names it."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

from shortlist.server.db.models import Collection, Delivery, User
from shortlist.server.services.rows import collection_reconcile as rec


def _collection(title: str) -> MagicMock:
    collection = MagicMock()
    collection.title = title
    return collection


def test_a_seed_named_row_is_reset_when_the_latest_run_did_not_build_it(app_sessions):
    with app_sessions() as session:
        session.add(User(username="sam", slug="sam", plex_account_id=7))
        session.add(Collection(name="Because you watched", slug="because", name_template="Because {top_seed}"))
        session.add(
            Delivery(
                collection_slug="because",
                user_slug="sam",
                library_key="1",
                rating_key=501,
                title="Because Heat",
            )
        )
        session.commit()
    theirs = _collection("Because Heat")
    another_row = _collection("Another row")
    section = MagicMock(key="1")
    section.title = "Movies"
    plex = MagicMock()
    plex.sections.return_value = [section]
    plex.find_owned_collections.return_value = [theirs, another_row]
    ctx = SimpleNamespace(plex=plex, config=SimpleNamespace(dry_run=False, row_name_template="Picked"))
    state = SimpleNamespace(
        sessions=app_sessions, secrets=None, run_service=SimpleNamespace(build_context=lambda **_: ctx)
    )

    reset: list[str] = []
    rec._reconcile_poster_reset(state, slug="because", build="per_person", reset=reset, failed=[])

    plex.reset_poster.assert_called_once_with(theirs)
    assert reset == ["Movies"]


def test_a_collection_is_reset_by_its_ledger_key_when_no_recorded_title_matches(app_sessions):
    with app_sessions() as session:
        session.add(User(username="sam", slug="sam", plex_account_id=7))
        session.add(Collection(name="Because you watched", slug="because", name_template="Because {top_seed}"))
        session.add(Delivery(collection_slug="because", user_slug="sam", library_key="1", rating_key=501, title=""))
        session.commit()
    theirs, another_row = _collection("Because Heat"), _collection("Another row")
    theirs.ratingKey, another_row.ratingKey = 501, 502
    section = MagicMock(key="1")
    section.title = "Movies"
    plex = MagicMock()
    plex.sections.return_value = [section]
    plex.find_owned_collections.return_value = [theirs, another_row]
    ctx = SimpleNamespace(plex=plex, config=SimpleNamespace(dry_run=False, row_name_template="Picked"))
    state = SimpleNamespace(
        sessions=app_sessions, secrets=None, run_service=SimpleNamespace(build_context=lambda **_: ctx)
    )

    rec._reconcile_poster_reset(state, slug="because", build="per_person", reset=[], failed=[])

    plex.reset_poster.assert_called_once_with(theirs)
