"""What one person gets on one row: their own number, else the row's, else the server's."""

from __future__ import annotations

from shortlist.server.db.models import DEFAULT_SLUG, Collection, CollectionUserOverride, User
from shortlist.server.services.people.person_row_overrides import read_person_row_override_in_session
from shortlist.server.settings_store import SettingsStore


def test_each_number_falls_back_from_the_person_to_the_row_to_the_server(sessions):
    with sessions() as session:
        session.add(User(id=1, slug="sarah", username="sarah", plex_account_id=10))
        row = Collection(slug="quiet", name="Quiet picks", size=12, recent_count=4)
        session.add(row)
        store = SettingsStore(session)
        store.set_in_transaction("recommendations.favourite_count", 3)
        store.set_in_transaction("recommendations.older_count", 2)
        session.flush()
        session.add(CollectionUserOverride(collection_id=row.id, user_id=1, older_count=0))
        session.commit()

        read = read_person_row_override_in_session(session, 1, row.id, secrets=None)

    assert read["stored"] == {
        "muted": False,
        "row_size": None,
        "recent_count": None,
        "favourite_count": None,
        "older_count": 0,
    }
    assert read["effective"] == {
        "muted": False,
        "row_size": 12,
        "recent_count": 4,
        "favourite_count": 3,
        "older_count": 0,
        "base_row_size": 12,
        "base_recent_count": 4,
        "base_favourite_count": 3,
        "base_older_count": 2,
    }


def test_the_default_rows_size_is_the_global_row_size(sessions):
    with sessions() as session:
        session.add(User(id=1, slug="sarah", username="sarah", plex_account_id=10))
        row = session.query(Collection).filter_by(slug=DEFAULT_SLUG).first()
        if row is None:
            row = Collection(slug=DEFAULT_SLUG, name="Picked for You")
            session.add(row)
        row.size = 30
        SettingsStore(session).set_in_transaction("row.size", 17)
        session.commit()

        read = read_person_row_override_in_session(session, 1, row.id, secrets=None)

    assert read["effective"]["row_size"] == read["effective"]["base_row_size"] == 17
