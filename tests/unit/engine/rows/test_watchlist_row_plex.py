"""The watchlist row's plex.tv read: it wins where it shows titles, and an empty one changes nothing."""

from __future__ import annotations

from shortlist.engine.clients.plex_watchlist import FAILED, PersonRead, WatchlistEntry
from shortlist.engine.models import MediaType, UserType
from shortlist.engine.rows.watchlist import WatchlistLedger, WatchlistTitle, overlay_plex_watchlists
from tests.conftest import make_profile


class _Client:
    def __init__(self, reads):
        self.reads = reads
        self.asked = []

    def read(self, people):
        self.asked = list(people)
        return self.reads


def _title(tmdb_id: int) -> WatchlistTitle:
    return WatchlistTitle(tmdb_id, MediaType.MOVIE, f"t{tmdb_id}")


def _read(*ids: int, complete: bool = True) -> PersonRead:
    return PersonRead([WatchlistEntry(i, MediaType.MOVIE, f"t{i}") for i in ids], complete=complete and bool(ids))


def test_titles_from_plex_replace_seerr_and_the_owner_is_marked():
    client = _Client({1: _read(5)})
    ledger = WatchlistLedger(titles={1: [_title(9)]}, read={1})

    overlay_plex_watchlists(ledger, client, [make_profile("own", UserType.OWNER, account_id=1)])

    assert ledger.for_person(1) == [_title(5)]
    assert ledger.complete_for(1)
    assert client.asked == [(1, True)]


def test_an_empty_plex_read_leaves_what_seerr_said():
    ledger = WatchlistLedger(titles={1: [_title(9)]}, read={1})

    overlay_plex_watchlists(ledger, _Client({1: _read()}), [make_profile(account_id=1)])

    assert ledger.for_person(1) == [_title(9)]
    assert ledger.complete_for(1)


def test_a_partial_read_is_used_but_removes_no_row():
    ledger = WatchlistLedger(titles={1: []}, read={1})

    overlay_plex_watchlists(ledger, _Client({1: _read(5, complete=False)}), [make_profile(account_id=1)])

    assert ledger.for_person(1) == [_title(5)]
    assert not ledger.complete_for(1)


def test_an_empty_read_with_no_seerr_is_not_believed():
    ledger = WatchlistLedger()

    overlay_plex_watchlists(ledger, _Client({1: _read()}), [make_profile(account_id=1)])

    assert not ledger.complete_for(1)


def test_a_failed_read_removes_no_row_even_when_seerr_says_the_list_is_empty():
    ledger = WatchlistLedger(titles={1: []}, read={1})

    overlay_plex_watchlists(ledger, _Client({1: PersonRead(why=FAILED)}), [make_profile(account_id=1)])

    assert not ledger.complete_for(1)
