"""A watchlist is only ever read from the Overseerr account that is still the one the owner chose."""

from __future__ import annotations

from unittest.mock import MagicMock

from shortlist.engine.models import SeerrTarget, UserProfile, UserType
from shortlist.engine.rows.watchlist import collect_watchlists

TARGET = SeerrTarget(url="http://overseerr.test", api_key="k")


def test_a_chosen_account_id_handed_to_another_local_account_is_never_read():
    """Overseerr was reset and gave the chosen id to a stranger's local account: no plexId, another createdAt."""
    person = UserProfile(
        username="person1",
        plex_account_id=100001,
        user_type=UserType.SHARED,
        slug="person1",
        seerr_user_id=20,
        seerr_identity={"created_at": "2026-01-01T00:00:00.000Z", "plex_id": None},
    )
    seerr = MagicMock()
    seerr.user_identities.return_value = {20: {"created_at": "2026-06-01T00:00:00.000Z", "plex_id": None}}
    seerr.user_watchlist.return_value = [{"mediaType": "movie", "tmdbId": 9, "title": "Stranger's pick"}]

    ledger = collect_watchlists(TARGET, [person], [person], seerr=seerr)

    assert ledger.for_person(person.plex_account_id) == []
    seerr.user_watchlist.assert_not_called()
