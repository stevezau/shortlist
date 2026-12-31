"""What deleting a person does to every table keyed to them, as `User`'s docstring states it."""

from __future__ import annotations

from shortlist.server.db.models import Base

#: Worth nothing without the person: a cache of what Plex knows, or the owner's settings for their rows.
FOLLOWS_THE_PERSON_OUT = {
    "agent_runs",
    "collection_audience",
    "collection_user_overrides",
    "missing_picks",
    "pick_offers",
    "row_refreshes",
    "theme_history",
    "watch_sync_state",
    "watched_titles",
    "watchlist_titles",
    "trailer_choices",
    "trailer_picks",
}

#: The only copy of what happened, or of an account as it was before Shortlist changed it.
BLOCKS_THE_DELETE = {
    "picks",
    "restriction_snapshots",
    "row_delivery_snapshots",
    "run_users",
    "shared_row_watches",
    "watch_state_snapshots",
}


def test_every_table_keyed_to_a_person_has_a_decided_delete_rule():
    """A new foreign key to `users.id` lands here until somebody decides which set it belongs in: an undecided
    one is NO ACTION, and a CASCADE on a record that cannot be rebuilt destroys it without a word."""
    rules = {
        table.name: key.ondelete
        for table in Base.metadata.tables.values()
        for key in table.foreign_keys
        if key.target_fullname == "users.id"
    }

    assert rules == dict.fromkeys(FOLLOWS_THE_PERSON_OUT, "CASCADE") | dict.fromkeys(BLOCKS_THE_DELETE, "RESTRICT")
