"""A PATCH that sends half of a row's audience keeps the other half as stored."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from shortlist.server.db.models import Collection, CollectionAudience, User
from shortlist.server.services.rows.editing import (
    audience_after_set,
    projected_snapshot,
    set_audience,
    validate_audience_ids,
)
from shortlist.server.services.rows.models import CollectionIn


@pytest.fixture
def row_of_two(app_sessions):
    """A 'subset' row limited to two of three people: (session, row, [ids])."""
    with app_sessions() as session:
        users = [User(username=name, slug=name, plex_account_id=i) for i, name in enumerate(("ann", "bo", "cy"), 1)]
        row = Collection(name="Gems", slug="gems", audience="subset")
        session.add_all([*users, row])
        session.flush()
        ids = [u.id for u in users]
        session.add_all([CollectionAudience(collection_id=row.id, user_id=uid) for uid in ids[:2]])
        session.commit()
        yield session, row, ids


def _members(session, row) -> set[int]:
    return {m.user_id for m in session.query(CollectionAudience).filter_by(collection_id=row.id)}


def test_ids_sent_alone_narrow_a_subset_row(row_of_two):
    session, row, ids = row_of_two
    body = CollectionIn(name="Gems", audience_user_ids=[ids[0]])

    projected = projected_snapshot(session, row, body, body.model_fields_set)
    set_audience(session, row, body)

    assert _members(session, row) == {ids[0]}
    assert projected["audience"] == frozenset({ids[0]})


def test_subset_sent_without_ids_keeps_the_stored_membership(row_of_two):
    session, row, ids = row_of_two
    body = CollectionIn(name="Gems", audience="subset")

    projected = projected_snapshot(session, row, body, body.model_fields_set)
    set_audience(session, row, body)

    assert _members(session, row) == set(ids[:2])
    assert projected["audience"] == frozenset(ids[:2])


def test_an_empty_list_sent_on_purpose_still_clears(row_of_two):
    session, row, _ids = row_of_two

    set_audience(session, row, CollectionIn(name="Gems", audience_user_ids=[]))

    assert _members(session, row) == set()


def test_everyone_sent_clears_the_membership(row_of_two):
    session, row, _ids = row_of_two

    assert audience_after_set(session, row, CollectionIn(name="Gems", audience="everyone")) == []


def test_an_unknown_id_sent_alone_is_refused_before_anything_is_deleted(row_of_two):
    session, row, ids = row_of_two
    body = CollectionIn(name="Gems", audience_user_ids=[999999])

    with pytest.raises(HTTPException) as refused:
        validate_audience_ids(session, body)
    with pytest.raises(HTTPException):
        set_audience(session, row, body)

    assert "999999" in refused.value.detail
    assert _members(session, row) == set(ids[:2])
