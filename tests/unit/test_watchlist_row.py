"""The "From your watchlist" row: the Seerr read, the ledger, and the picks built from it."""

from __future__ import annotations

from unittest.mock import MagicMock

import httpx
import pytest
import respx

from shortlist.engine.clients.seerr import SeerrClient, SeerrError
from shortlist.engine.models import MediaType, RowSpec, SeerrTarget, UserProfile, UserType
from shortlist.engine.watchlist_row import (
    WatchlistLedger,
    WatchlistTitle,
    build_watchlist_picks,
    collect_watchlists,
    distrust_an_all_empty_read,
)

TARGET = SeerrTarget(url="http://overseerr.test", api_key="SEERR-KEY-CANARY")
BASE = f"{TARGET.url}/api/v1"
SPEC = RowSpec(slug="saved", name_template="From your watchlist", size=20, watchlist_row=True)


def _item(tmdb_id: int, kind: str = "movie", **kw) -> dict:
    return {
        "id": tmdb_id,
        "mediaType": kind,
        "ratingKey": f"rk{tmdb_id}",
        "title": f"t{tmdb_id}",
        "tmdbId": tmdb_id,
        **kw,
    }


def _page(items: list[dict], total_pages: int = 1) -> dict:
    return {"page": 1, "totalPages": total_pages, "totalResults": len(items), "results": items}


def _person(n: int, **kw) -> UserProfile:
    return UserProfile(
        username=f"person{n}", plex_account_id=100000 + n, user_type=UserType.SHARED, slug=f"person{n}", **kw
    )


class TestUserWatchlist:
    def test_it_pages_to_total_pages_in_order(self):
        with respx.mock() as seerr:
            route = seerr.get(f"{BASE}/user/7/watchlist").mock(
                side_effect=[
                    httpx.Response(200, json=_page([_item(1), _item(2)], total_pages=3)),
                    httpx.Response(200, json=_page([_item(3)], total_pages=3)),
                    httpx.Response(200, json=_page([_item(4, "tv")], total_pages=3)),
                ]
            )
            rows = SeerrClient(TARGET).user_watchlist(7)

        assert [r["tmdbId"] for r in rows] == [1, 2, 3, 4]
        assert [call.request.url.params["page"] for call in route.calls] == ["1", "2", "3"]

    def test_a_user_with_no_readable_watchlist_is_an_empty_list(self):
        with respx.mock() as seerr:
            seerr.get(f"{BASE}/user/7/watchlist").mock(return_value=httpx.Response(200, json=_page([], total_pages=0)))
            assert SeerrClient(TARGET).user_watchlist(7) == []

    def test_a_server_that_never_ends_stops_at_the_page_cap(self):
        with respx.mock() as seerr:
            route = seerr.get(f"{BASE}/user/7/watchlist").mock(
                return_value=httpx.Response(200, json=_page([_item(1)], total_pages=10_000))
            )
            rows = SeerrClient(TARGET).user_watchlist(7)

        assert len(rows) == route.call_count == SeerrClient._WATCHLIST_MAX_PAGES

    @pytest.mark.parametrize("body", [b'{"message": "CANARY"}', b"null", b'{"results": ["CANARY"]}'])
    def test_a_malformed_page_is_an_error_that_does_not_echo_the_body(self, body):
        with respx.mock() as seerr:
            seerr.get(f"{BASE}/user/7/watchlist").mock(return_value=httpx.Response(200, content=body))
            with pytest.raises(SeerrError) as raised:
                SeerrClient(TARGET).user_watchlist(7)

        assert "CANARY" not in str(raised.value)
        assert "SEERR-KEY-CANARY" not in str(raised.value)

    def test_a_refusal_names_the_permission_seerr_asks_for(self):
        # Seerr lets an account read another's watchlist with Manage Requests or Watchlist View.
        with respx.mock() as seerr:
            seerr.get(f"{BASE}/user/7/watchlist").mock(return_value=httpx.Response(403))
            with pytest.raises(SeerrError, match="Manage Requests"):
                SeerrClient(TARGET).user_watchlist(7)

    def test_the_api_key_goes_in_the_header_not_the_url(self):
        with respx.mock() as seerr:
            route = seerr.get(f"{BASE}/user/7/watchlist").mock(return_value=httpx.Response(200, json=_page([])))
            SeerrClient(TARGET).user_watchlist(7)

        request = route.calls[0].request
        assert request.headers["X-Api-Key"] == TARGET.api_key
        assert TARGET.api_key not in str(request.url)


def _seerr(identities: dict[int, int | None], watchlists: dict[int, list[dict] | Exception]) -> MagicMock:
    """A fake client: Seerr user id -> plexId, and Seerr user id -> its watchlist (or the error reading it)."""
    client = MagicMock()
    client.user_identities.return_value = {
        uid: {"created_at": None, "plex_id": plex_id} for uid, plex_id in identities.items()
    }

    def watchlist(uid: int) -> list[dict]:
        answer = watchlists[uid]
        if isinstance(answer, Exception):
            raise answer
        return answer

    client.user_watchlist.side_effect = watchlist
    return client


class TestCollectWatchlists:
    def test_each_person_gets_only_their_own_watchlist(self):
        a, b = _person(1), _person(2)
        client = _seerr(
            {11: a.plex_account_id, 12: b.plex_account_id},
            {11: [_item(1), _item(2, "tv")], 12: [_item(3)]},
        )

        ledger = collect_watchlists(TARGET, [a, b], [a, b], seerr=client)

        assert [(t.tmdb_id, t.media_type) for t in ledger.for_person(a.plex_account_id)] == [
            (1, MediaType.MOVIE),
            (2, MediaType.SHOW),
        ]
        assert [t.tmdb_id for t in ledger.for_person(b.plex_account_id)] == [3]
        assert ledger.read == {a.plex_account_id, b.plex_account_id}

    def test_a_chosen_account_is_read_beside_the_plex_id_match(self):
        a = _person(1, seerr_user_id=20)
        client = _seerr({11: a.plex_account_id, 20: None}, {11: [_item(1)], 20: [_item(2)]})

        ledger = collect_watchlists(TARGET, [a], [a], seerr=client)

        assert [t.tmdb_id for t in ledger.for_person(a.plex_account_id)] == [1, 2]

    @pytest.mark.parametrize("plex_owner_on_roster", [True, False])
    def test_an_account_signed_in_with_another_plex_account_is_never_read(self, plex_owner_on_roster):
        # Seerr reads a watchlist with the Plex token the account signed in with, so a chosen account that signed
        # in as someone else (a parent's, for a child's managed profile) would hand that person's watchlist over.
        parent, kid = _person(1), _person(2, seerr_user_id=11)
        client = _seerr({11: parent.plex_account_id}, {11: [_item(1)]})
        roster = [parent, kid] if plex_owner_on_roster else [kid]

        ledger = collect_watchlists(TARGET, roster, [kid], seerr=client)

        assert ledger.for_person(kid.plex_account_id) == []

    def test_an_account_chosen_for_someone_else_still_serves_the_person_it_signed_in_as(self):
        parent, kid = _person(1), _person(2, seerr_user_id=11)
        client = _seerr({11: parent.plex_account_id}, {11: [_item(1)]})

        ledger = collect_watchlists(TARGET, [parent, kid], [parent, kid], seerr=client)

        assert [t.tmdb_id for t in ledger.for_person(parent.plex_account_id)] == [1]
        assert ledger.for_person(kid.plex_account_id) == []

    def test_an_account_two_people_chose_belongs_to_neither(self):
        a, b = _person(1, seerr_user_id=20), _person(2, seerr_user_id=20)
        client = _seerr({20: None}, {20: [_item(2)]})

        ledger = collect_watchlists(TARGET, [a, b], [a, b], seerr=client)

        assert ledger.for_person(a.plex_account_id) == [] and ledger.for_person(b.plex_account_id) == []
        client.user_watchlist.assert_not_called()

    def test_only_the_viewers_asked_for_are_read(self):
        a, b = _person(1), _person(2)
        client = _seerr({11: a.plex_account_id, 12: b.plex_account_id}, {11: [_item(1)], 12: [_item(3)]})

        ledger = collect_watchlists(TARGET, [a, b], [a], seerr=client)

        assert ledger.read == {a.plex_account_id}
        assert [call.args[0] for call in client.user_watchlist.call_args_list] == [11]

    def test_a_person_with_no_seerr_account_has_a_complete_empty_read(self):
        a = _person(1)
        ledger = collect_watchlists(TARGET, [a], [a], seerr=_seerr({}, {}))

        assert ledger.for_person(a.plex_account_id) == []
        assert ledger.complete_for(a.plex_account_id)

    def test_one_failed_read_leaves_only_that_person_incomplete(self):
        a, b = _person(1), _person(2)
        client = _seerr(
            {11: a.plex_account_id, 12: b.plex_account_id}, {11: SeerrError("Overseerr unreachable"), 12: [_item(3)]}
        )

        ledger = collect_watchlists(TARGET, [a, b], [a, b], seerr=client)

        assert not ledger.complete_for(a.plex_account_id)
        assert ledger.complete_for(b.plex_account_id)
        assert [t.tmdb_id for t in ledger.for_person(b.plex_account_id)] == [3]
        assert ledger.problems

    def test_an_unreadable_user_list_leaves_everyone_incomplete(self):
        a = _person(1)
        client = MagicMock()
        client.user_identities.side_effect = SeerrError("Overseerr unreachable")

        ledger = collect_watchlists(TARGET, [a], [a], seerr=client)

        assert not ledger.complete_for(a.plex_account_id)
        client.user_watchlist.assert_not_called()

    def test_duplicates_and_unusable_rows_are_dropped_keeping_order(self):
        a = _person(1)
        rows = [_item(5), _item(5), {"mediaType": "person", "tmdbId": 9}, {"mediaType": "tv"}, _item(4, "tv"), _item(2)]
        ledger = collect_watchlists(TARGET, [a], [a], seerr=_seerr({11: a.plex_account_id}, {11: rows}))

        assert [t.tmdb_id for t in ledger.for_person(a.plex_account_id)] == [5, 4, 2]

    def test_a_title_in_both_a_movie_and_a_show_id_space_is_kept_separately(self):
        a = _person(1)
        rows = [_item(5, "movie"), _item(5, "tv")]
        ledger = collect_watchlists(TARGET, [a], [a], seerr=_seerr({11: a.plex_account_id}, {11: rows}))

        assert [(t.tmdb_id, t.media_type) for t in ledger.for_person(a.plex_account_id)] == [
            (5, MediaType.MOVIE),
            (5, MediaType.SHOW),
        ]


def _policy(section_index, *, watched_movies=(), watched_shows=None, visible=None, trailers=frozenset()):
    policy = MagicMock()
    policy.user = _person(1)
    policy.ctx.section_index = section_index
    policy.ctx.plex.placeholder_keys.return_value = trailers
    policy.ctx.plex.fetch_items.side_effect = lambda keys: (
        [MagicMock(ratingKey=k, title=f"t{k}", year=2020) for k in keys],
        [],
    )
    policy.watched_movies = set(watched_movies)
    policy.watched_shows = watched_shows or {}
    policy.visible.side_effect = lambda keys: visible if visible is not None else None
    policy.report.trace = {}
    return policy


def _section(key="1", kind="movie"):
    s = MagicMock()
    s.key = key
    s.type = kind
    s.title = "Movies" if kind == "movie" else "TV Shows"
    return s


def _ledger(*titles: WatchlistTitle) -> WatchlistLedger:
    return WatchlistLedger(titles={_person(1).plex_account_id: list(titles)}, read={_person(1).plex_account_id})


def _movie(n: int) -> WatchlistTitle:
    return WatchlistTitle(tmdb_id=n, media_type=MediaType.MOVIE, title=f"t{n}")


def _show(n: int) -> WatchlistTitle:
    return WatchlistTitle(tmdb_id=n, media_type=MediaType.SHOW, title=f"t{n}")


class TestBuildWatchlistPicks:
    def test_only_titles_in_the_library_are_picked_in_the_order_seerr_gave_them(self):
        ledger = _ledger(_movie(3), _movie(1), _movie(2))
        policy = _policy({"1": {1: 11, 3: 33}})

        picks = build_watchlist_picks(policy, SPEC, [_section()], 20, ledger)

        assert [p.tmdb_id for p in picks["1"]] == [3, 1]
        assert [p.rank for p in picks["1"]] == [1, 2]
        assert all(p.sources == ["watchlist"] for p in picks["1"])
        results = {r["tmdb_id"]: r["result"] for r in policy.report.trace["selection"][0]["watchlist"]}
        assert results == {3: "in_row", 1: "in_row", 2: "not_on_plex"}

    def test_a_watched_movie_and_a_finished_show_drop_but_an_unfinished_show_stays(self):
        ledger = _ledger(_movie(1), _show(2), _show(3))
        policy = _policy(
            {"1": {1: 11}, "2": {2: 22, 3: 33}}, watched_movies={1}, watched_shows={2: (10, 10), 3: (4, 10)}
        )

        picks = build_watchlist_picks(policy, SPEC, [_section(), _section("2", "show")], 20, ledger)

        assert picks["1"] == [] and [p.tmdb_id for p in picks["2"]] == [3]

    def test_an_agregarr_trailer_placeholder_is_not_a_pick(self):
        policy = _policy({"1": {1: 11, 2: 22}}, trailers=frozenset({22}))

        picks = build_watchlist_picks(policy, SPEC, [_section()], 20, _ledger(_movie(1), _movie(2)))

        assert [p.tmdb_id for p in picks["1"]] == [1]

    def test_titles_their_plex_restrictions_hide_are_dropped(self):
        policy = _policy({"1": {1: 11, 2: 22}}, visible={11})

        picks = build_watchlist_picks(policy, SPEC, [_section()], 20, _ledger(_movie(1), _movie(2)))

        assert [p.tmdb_id for p in picks["1"]] == [1]
        results = {r["tmdb_id"]: r["result"] for r in policy.report.trace["selection"][0]["watchlist"]}
        assert results == {1: "in_row", 2: "hidden"}

    def test_the_row_size_keeps_the_first_titles_in_order(self):
        policy = _policy({"1": {n: n * 10 for n in range(1, 6)}})

        picks = build_watchlist_picks(policy, SPEC, [_section()], 2, _ledger(*(_movie(n) for n in range(1, 6))))

        assert [p.tmdb_id for p in picks["1"]] == [1, 2]
        results = [r["result"] for r in policy.report.trace["selection"][0]["watchlist"]]
        assert results == ["in_row", "in_row", "over_size", "over_size", "over_size"]

    def test_another_persons_watchlist_is_never_used(self):
        ledger = WatchlistLedger(titles={_person(2).plex_account_id: [_movie(1)]}, read={_person(2).plex_account_id})
        policy = _policy({"1": {1: 11}})

        assert build_watchlist_picks(policy, SPEC, [_section()], 20, ledger) == {"1": []}


class TestTheLedgerGuard:
    def test_a_person_never_read_is_incomplete(self):
        assert not WatchlistLedger().complete_for(100001)


class TestAnAllEmptyRead:
    """Seerr answers a failed plex.tv read with an empty watchlist, so everyone empty at once is distrusted."""

    @staticmethod
    def _ledger(titles: dict[int, list[WatchlistTitle]], read: set[int] | None = None) -> WatchlistLedger:
        return WatchlistLedger(titles=titles, read=set(titles) if read is None else read)

    def test_two_people_who_had_a_row_both_reading_empty_is_distrusted(self):
        ledger = self._ledger({100: [], 101: [], 102: []})

        assert distrust_an_all_empty_read(ledger, {100, 101})
        assert not ledger.complete_for(100) and not ledger.complete_for(102)
        assert ledger.problems

    def test_anyone_reading_a_title_means_plextv_answered(self):
        ledger = self._ledger({100: [], 101: [], 102: [WatchlistTitle(tmdb_id=1, media_type=MediaType.MOVIE)]})

        assert not distrust_an_all_empty_read(ledger, {100, 101})
        assert ledger.complete_for(100)

    def test_one_person_who_had_a_row_reading_empty_is_believed(self):
        ledger = self._ledger({100: [], 101: []})

        assert not distrust_an_all_empty_read(ledger, {100})
        assert ledger.complete_for(100)

    def test_a_failed_read_is_not_counted_as_an_empty_one(self):
        ledger = self._ledger({100: [], 101: []}, read={100})

        assert not distrust_an_all_empty_read(ledger, {100, 101})
        assert ledger.complete_for(100)
