"""API contract tests: the paged request inbox (every tab reachable however many titles wait) and the
filters that must apply before paging."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from shortlist.server.assistant.operation_models import AssistantRequestDispatch
from shortlist.server.db.models import Collection, RequestCandidate, User
from shortlist.server.settings_store import SettingsStore

pytestmark = pytest.mark.integration

_EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def _seed(client: TestClient, rows: list[dict]) -> None:
    """Insert candidates. Each dict overrides the defaults; `tmdb_id` defaults to a running number
    ((tmdb_id, media_type) is unique), and `n` makes `updated_at` distinct and increasing."""
    with client.app.state.sessions() as session:
        existing = session.query(RequestCandidate).count()
        for i, spec in enumerate(rows):
            fields = {
                "tmdb_id": 100000 + existing + i,
                "media_type": "movie",
                "title": f"Title {existing + i}",
                "status": "pending",
                "demand": 1,
                "rating": 5.0,
                "vote_count": 100,
                "language": "en",
                "wanters": [],
                "updated_at": _EPOCH + timedelta(minutes=existing + i),
            }
            fields.update(spec)
            session.add(RequestCandidate(**fields))
        session.commit()


def _get(client: TestClient, **params: object) -> dict:
    response = client.get("/api/requests", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _walk(client: TestClient, limit: int, **params: object) -> list[int]:
    """Every id the paged list returns for these filters, page after page."""
    ids: list[int] = []
    offset = 0
    while True:
        page = _get(client, limit=limit, offset=offset, **params)
        ids.extend(item["id"] for item in page["items"])
        offset += limit
        if offset >= page["total"]:
            return ids


class TestEveryTabIsReachable:
    """The inbox used to be one list capped at 500 rows, pending first, so a long Waiting queue left Sent
    and Rejected empty."""

    def test_sent_and_rejected_survive_a_waiting_queue_past_the_old_cap(self, client: TestClient):
        _seed(client, [{"status": "pending"} for _ in range(1539)])
        _seed(client, [{"status": "sent"} for _ in range(28)])
        _seed(client, [{"status": "rejected"} for _ in range(2)])

        sent = _get(client, status="sent", limit=200)
        rejected = _get(client, status="rejected", limit=200)

        assert len(sent["items"]) == 28 and sent["total"] == 28
        assert {item["status"] for item in sent["items"]} == {"sent"}
        assert len(rejected["items"]) == 2 and rejected["total"] == 2
        assert sent["counts"] == {"pending": 1539, "sent": 28, "rejected": 2}

    def test_the_default_tab_is_pending_and_the_default_page_is_a_hundred(self, client: TestClient):
        _seed(client, [{"status": "pending"} for _ in range(120)] + [{"status": "sent"}])

        page = _get(client)

        assert len(page["items"]) == 100
        assert page["total"] == 120
        assert {item["status"] for item in page["items"]} == {"pending"}

    def test_an_offset_past_the_end_is_an_empty_page_with_the_true_total(self, client: TestClient):
        _seed(client, [{} for _ in range(5)])

        page = _get(client, limit=10, offset=50)

        assert page["items"] == [] and page["total"] == 5

    def test_the_page_size_is_bounded(self, client: TestClient):
        assert client.get("/api/requests", params={"limit": 201}).status_code == 422
        assert client.get("/api/requests", params={"limit": 0}).status_code == 422
        assert client.get("/api/requests", params={"offset": -1}).status_code == 422


class TestTheInboxNamesTheRow:
    """The name a row has now, so the inbox never shows a title no row has."""

    def _row_names(self, client: TestClient, row_slug: str) -> list[str]:
        why = {"user": "sarah", "row": "Because you watched Heat", "seed": "Heat", "source": "", "row_slug": row_slug}
        _seed(client, [{"why": [why]}])
        return [entry["row"] for entry in _get(client)["items"][0]["why"]]

    def test_a_row_is_called_by_its_configured_name(self, client: TestClient):
        with client.app.state.sessions() as session:
            session.add(Collection(slug="crime", name="Crime night", enabled=True))
            session.commit()

        assert self._row_names(client, "crime") == ["Crime night"]

    def test_a_deleted_row_keeps_the_name_it_was_recorded_under(self, client: TestClient):
        assert self._row_names(client, "gone") == ["Because you watched Heat"]


class TestPagingNeverRepeatsOrSkips:
    @pytest.mark.parametrize("sort", ["recent", "rating", "demand"])
    def test_a_walk_returns_every_id_exactly_once(self, client: TestClient, sort: str):
        # Few distinct demand and rating values, so almost every row ties and only the id decides.
        _seed(client, [{"demand": i % 3, "rating": float(i % 4), "updated_at": _EPOCH} for i in range(330)])

        # SQLite happens to break ties the same way on every page, so "each id once" would pass without the id
        # tie-break. The exact order is what needs it.
        columns = {"recent": ("updated_at",), "rating": ("rating", "demand"), "demand": ("demand", "rating")}[sort]
        with client.app.state.sessions() as session:
            rows = session.query(RequestCandidate).all()
            expected = [r.id for r in sorted(rows, key=lambda r: (*(getattr(r, c) for c in columns), r.id))][::-1]

        walked = _walk(client, limit=100, sort=sort)

        assert len(expected) == 330
        assert walked == expected

    def test_each_sort_orders_as_the_page_always_did(self, client: TestClient):
        _seed(
            client,
            [
                {"title": "low", "demand": 1, "rating": 9.0, "updated_at": _EPOCH},
                {"title": "wanted", "demand": 5, "rating": 6.0, "updated_at": _EPOCH + timedelta(days=1)},
                {"title": "tie-rated", "demand": 3, "rating": 9.0, "updated_at": _EPOCH + timedelta(days=2)},
            ],
        )

        def titles(sort: str) -> list[str]:
            return [item["title"] for item in _get(client, sort=sort)["items"]]

        assert titles("recent") == ["tie-rated", "wanted", "low"]
        assert titles("rating") == ["tie-rated", "low", "wanted"]  # rating, then demand
        assert titles("demand") == ["wanted", "tie-rated", "low"]  # demand, then rating

    def test_an_unknown_sort_or_status_is_refused(self, client: TestClient):
        assert client.get("/api/requests", params={"sort": "newest"}).status_code == 422
        assert client.get("/api/requests", params={"status": "all"}).status_code == 422


class TestFiltersApplyBeforePaging:
    def test_a_match_beyond_the_first_page_is_still_found(self, client: TestClient):
        _seed(client, [{"demand": 9, "rating": 9.0} for _ in range(150)])
        _seed(client, [{"title": "Buried", "demand": 1, "rating": 1.0, "language": "it", "media_type": "show"}])

        by_language = _get(client, language="it", sort="demand")
        by_media = _get(client, media_type="show")

        assert [i["title"] for i in by_language["items"]] == ["Buried"]
        assert by_language["total"] == 1
        assert [i["title"] for i in by_media["items"]] == ["Buried"]

    def test_rating_and_vote_floors(self, client: TestClient):
        _seed(
            client,
            [
                {"title": "weak", "rating": 6.0, "vote_count": 5000},
                {"title": "few votes", "rating": 9.0, "vote_count": 10},
                {"title": "good", "rating": 8.0, "vote_count": 800},
            ],
        )

        assert [i["title"] for i in _get(client, min_rating=7.5, min_votes=500)["items"]] == ["good"]
        assert {i["title"] for i in _get(client, min_rating=7.5)["items"]} == {"few votes", "good"}
        assert {i["title"] for i in _get(client, min_votes=500)["items"]} == {"weak", "good"}

    def test_an_empty_language_means_the_titles_with_none_recorded(self, client: TestClient):
        _seed(client, [{"title": "none", "language": ""}, {"title": "en", "language": "en"}])

        assert [i["title"] for i in _get(client, language="")["items"]] == ["none"]
        assert {i["title"] for i in _get(client)["items"]} == {"none", "en"}

    def test_the_search_matches_a_title_a_username_or_a_display_name(self, client: TestClient):
        with client.app.state.sessions() as session:
            session.query(User).filter_by(username="sarah").one().nickname = "Sazza"
            session.commit()
        _seed(
            client,
            [
                {"title": "Casablanca", "wanters": []},
                {"title": "By name", "wanters": ["sarah"]},
                {"title": "By mike", "wanters": ["mike"]},
            ],
        )

        assert [i["title"] for i in _get(client, q="CASAB")["items"]] == ["Casablanca"]
        assert [i["title"] for i in _get(client, q="sazza")["items"]] == ["By name"]  # the display name
        assert [i["title"] for i in _get(client, q="MIK")["items"]] == ["By mike"]  # the username
        assert _get(client, q="nobody-here")["items"] == []

    def test_the_search_folds_non_ascii_case_in_a_title_and_a_username(self, client: TestClient):
        _seed(
            client,
            [
                {"title": "Élite", "wanters": []},
                {"title": "By wanter", "wanters": ["Ünal"]},
                {"title": "Other", "wanters": []},
            ],
        )

        assert [i["title"] for i in _get(client, q="élite")["items"]] == ["Élite"]
        assert [i["title"] for i in _get(client, q="ünal")["items"]] == ["By wanter"]

    def test_the_search_treats_percent_underscore_and_backslash_as_plain_text(self, client: TestClient):
        _seed(
            client,
            [
                {"title": "100% Wolf"},
                {"title": "Wolf Of Wall Street"},
                {"title": "a_b"},
                {"title": "axb"},
                {"title": "back\\slash"},
            ],
        )

        assert [i["title"] for i in _get(client, q="%")["items"]] == ["100% Wolf"]
        assert [i["title"] for i in _get(client, q="a_b")["items"]] == ["a_b"]
        assert [i["title"] for i in _get(client, q="k\\s")["items"]] == ["back\\slash"]

    def test_the_media_type_alone_narrows_the_list_and_its_total(self, client: TestClient):
        _seed(client, [{"title": "Film", "media_type": "movie"}, {"title": "Show", "media_type": "show"}])

        page = _get(client, media_type="movie")

        assert [i["title"] for i in page["items"]] == ["Film"]
        assert page["total"] == 1
        assert page["counts"]["pending"] == 1

    def test_the_search_is_bounded(self, client: TestClient):
        assert client.get("/api/requests", params={"q": "x" * 201}).status_code == 422


class TestFacets:
    """Each facet is counted with every filter applied except its own, so the controls keep describing what
    the owner could switch to."""

    def test_tab_counts_ignore_the_status_but_follow_the_other_filters(self, client: TestClient):
        _seed(
            client,
            [
                {"status": "pending", "media_type": "show"},
                {"status": "pending", "media_type": "movie"},
                {"status": "sent", "media_type": "show"},
                {"status": "rejected", "media_type": "movie"},
            ],
        )

        page = _get(client, status="sent", media_type="show")

        assert page["counts"] == {"pending": 1, "sent": 1, "rejected": 0}

    def test_languages_still_list_the_other_languages_when_one_is_picked(self, client: TestClient):
        _seed(
            client,
            [
                {"language": "en"},
                {"language": "en"},
                {"language": "it"},
                {"language": ""},
                {"language": "fr", "status": "sent"},
            ],
        )

        page = _get(client, language="it")

        assert [i["language"] for i in page["items"]] == ["it"]
        assert {(f["code"], f["count"]) for f in page["languages"]} == {("en", 2), ("it", 1), ("", 1)}

    def test_languages_follow_the_other_filters(self, client: TestClient):
        _seed(client, [{"language": "en", "rating": 9.0}, {"language": "it", "rating": 3.0}])

        page = _get(client, min_rating=8)

        assert {f["code"] for f in page["languages"]} == {"en"}

    def test_people_still_list_everyone_when_one_is_picked(self, client: TestClient):
        _seed(client, [{"wanters": ["sarah", "mike"]}, {"wanters": ["sarah"]}, {"wanters": [], "status": "sent"}])

        page = _get(client, wanted_by="mike")

        assert len(page["items"]) == 1
        assert {(p["username"], p["count"]) for p in page["people"]} == {("sarah", 2), ("mike", 1)}

    def test_media_counts_still_show_both_types_when_one_is_picked(self, client: TestClient):
        _seed(client, [{"media_type": "movie"}, {"media_type": "movie"}, {"media_type": "show"}])

        page = _get(client, media_type="show")

        assert len(page["items"]) == 1
        assert page["media"] == {"movie": 2, "show": 1}


class TestIdsEndpoint:
    @pytest.mark.parametrize("sort", ["recent", "rating", "demand"])
    def test_ids_are_exactly_what_the_paged_walk_returns_in_the_same_order(self, client: TestClient, sort: str):
        _seed(
            client, [{"demand": i % 3, "rating": float(i % 5), "language": "it" if i % 2 else "en"} for i in range(260)]
        )
        _seed(client, [{"status": "sent"} for _ in range(5)])

        response = client.get("/api/requests/ids", params={"sort": sort, "language": "it"})

        assert response.status_code == 200
        assert response.json() == _walk(client, limit=25, sort=sort, language="it")
        assert len(response.json()) == 130

    def test_ids_with_a_search_match_the_paged_walk(self, client: TestClient):
        with client.app.state.sessions() as session:
            session.query(User).filter_by(username="sarah").one().nickname = "Sazza"
            session.commit()
        _seed(client, [{"title": f"Film {i}", "wanters": ["sarah"] if i % 3 == 0 else []} for i in range(60)])

        response = client.get("/api/requests/ids", params={"q": "sazza"})

        assert response.json() == _walk(client, limit=7, q="sazza")
        assert len(response.json()) == 20

    def test_ids_are_not_limited_to_a_page(self, client: TestClient):
        _seed(client, [{} for _ in range(1100)])

        assert len(client.get("/api/requests/ids").json()) == 1100

    def test_ids_require_the_owner(self, client: TestClient):
        from shortlist.server.auth import SESSION_COOKIE

        client.cookies.delete(SESSION_COOKIE)

        assert client.get("/api/requests/ids").status_code == 401


class TestClearedRowsAreInvisible:
    @pytest.mark.parametrize("how", ["seeded_hidden", "cleared_through_the_api"])
    def test_a_cleared_sent_row_is_in_no_list_count_facet_or_id_list(self, client: TestClient, how: str):
        _seed(
            client,
            [
                {
                    "status": "sent",
                    "language": "fr",
                    "media_type": "show",
                    "wanters": ["mike"],
                    "title": "gone",
                    "hidden": how == "seeded_hidden",
                },
                {"status": "sent", "language": "en", "wanters": ["sarah"], "title": "kept"},
            ],
        )
        if how == "cleared_through_the_api":
            gone = next(i["id"] for i in _get(client, status="sent")["items"] if i["title"] == "gone")
            assert client.post("/api/requests/clear", json={"ids": [gone]}).json() == {"cleared": 1}

        page = _get(client, status="sent")

        assert [i["title"] for i in page["items"]] == ["kept"]
        assert page["total"] == 1
        assert page["counts"]["sent"] == 1
        assert {f["code"] for f in page["languages"]} == {"en"}
        assert {p["username"] for p in page["people"]} == {"sarah"}
        assert page["media"] == {"movie": 1, "show": 0}
        assert client.get("/api/requests/ids", params={"status": "sent"}).json() == [page["items"][0]["id"]]


class TestOneSnapshotPerRead:
    def test_a_write_between_the_page_and_its_counts_changes_neither(self, client: TestClient, monkeypatch):
        from shortlist.server.api import requests as api

        _seed(client, [{"title": f"Film {i}"} for i in range(3)])
        real_facet_counts = api._facet_counts

        def write_then_count(*args, **kwargs):
            # The first _facet_counts call follows the page and total, so this write lands between them.
            with client.app.state.sessions() as other:
                other.query(RequestCandidate).filter_by(title="Film 0").one().status = "sent"
                other.commit()
            return real_facet_counts(*args, **kwargs)

        monkeypatch.setattr(api, "_facet_counts", write_then_count)

        page = _get(client)

        assert page["total"] == 3 and len(page["items"]) == 3
        assert page["counts"]["pending"] == 3 and page["counts"]["sent"] == 0


def _seed_buried_titles(client: TestClient, owner: str, buried: int = 3) -> None:
    """Fill the Sent tab past two pages with titles nobody is recorded as wanting, then add ``buried``
    titles for ``owner`` that sort last (lowest demand, lowest rating)."""
    _seed(client, [{"status": "sent", "demand": 5, "rating": 8.0, "wanters": []} for _ in range(250)])
    _seed(
        client,
        [
            {
                "status": "sent",
                "title": f"{owner} Buried {i}",
                "demand": 1,
                "rating": 1.0,
                "wanters": [owner, "mike"] if i == 0 else [owner],
            }
            for i in range(buried)
        ],
    )


class TestWantedByFilter:
    """ "Wanted by" narrows the inbox to the people named, SERVER-side: the point is to answer "what does
    this new person still need?" across the whole history, however far down the list it sits."""

    def test_the_filter_reaches_the_whole_history(self, client: TestClient):
        _seed_buried_titles(client, "sarah")

        unfiltered = _get(client, status="sent", sort="demand", limit=100)
        filtered = _get(client, status="sent", sort="demand", wanted_by="sarah")

        # Sarah's titles are nowhere on the first page of the unfiltered list...
        assert not [r for r in unfiltered["items"] if "sarah" in r["wanters"]]
        # ...and every one of them comes back when she is named, because the filter runs first.
        assert sorted(r["title"] for r in filtered["items"]) == [f"sarah Buried {i}" for i in range(3)]

    def test_several_names_are_a_union(self, client: TestClient):
        _seed_buried_titles(client, "sarah")

        filtered = _get(client, status="sent", sort="demand", wanted_by=["sarah", "mike"])

        # Mike wanted only the first title, and it is listed once, not twice.
        assert sorted(r["title"] for r in filtered["items"]) == [f"sarah Buried {i}" for i in range(3)]

        mike_only = _get(client, status="sent", wanted_by="mike")
        assert [r["title"] for r in mike_only["items"]] == ["sarah Buried 0"]

    def test_a_name_nobody_carries_returns_nothing(self, client: TestClient):
        """A filter, not a hint: an unmatched name must empty the list rather than fall back to all."""
        _seed_buried_titles(client, "sarah")

        page = _get(client, status="sent", wanted_by="nobody")

        assert page["items"] == [] and page["total"] == 0

    def test_no_name_is_the_whole_inbox_unchanged(self, client: TestClient):
        """The default must mean exactly what it meant before the parameter existed."""
        _seed_buried_titles(client, "sarah")

        # An empty repeated parameter is the same as omitting it: the SPA sends no `wanted_by` at all
        # when no name is picked, but a blank one must not empty the inbox either.
        assert _get(client, status="sent")["total"] == 253
        assert _get(client, status="sent", wanted_by="")["total"] == 253

    def test_each_status_stays_on_its_own_tab_under_a_filter(self, client: TestClient):
        """Each status has its own tab, and the filter must not move a title to another."""
        _seed(
            client,
            [
                {"status": status, "title": f"Sarah {status}", "wanters": ["sarah"]}
                for status in ("rejected", "sent", "pending")
            ],
        )

        for status in ("pending", "sent", "rejected"):
            page = _get(client, status=status, wanted_by="sarah")
            assert [r["status"] for r in page["items"]] == [status]
        assert _get(client, wanted_by="sarah")["counts"] == {"pending": 1, "sent": 1, "rejected": 1}


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


def _connect_overseerr(client: TestClient) -> None:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("requests.overseerr.url", "http://seerr")
        store.set("requests.overseerr.apikey", "k")
        session.commit()


def _connect_radarr(client: TestClient) -> None:
    with client.app.state.sessions() as session:
        store = SettingsStore(session, client.app.state.secrets)
        store.set("requests.radarr.url", "http://radarr")
        store.set("requests.radarr.apikey", "k")
        session.commit()


class TestRowSourcesSetupCheck:
    """`GET /requests/row-sources` is the owner's "is the requests row going to work?" screen: which
    source is connected, whether Overseerr tags what it sends, and who is linked to an account."""

    def test_row_sources_reports_each_source_and_who_is_linked(self, client: TestClient):
        _connect_overseerr(client)
        with client.app.state.sessions() as session:
            session.query(User).filter_by(username="mike").update({"enabled": True})
            session.commit()
            ids = {u.username: u.id for u in session.query(User).all()}
        reqs = json.loads((FIXTURES / "overseerr_requests_page.json").read_text())
        # Sarah is the recorded requester 10 (one completed show); the request carries her Plex id.
        # Mike has an Overseerr account but asked for nothing — he must still read as linked, so
        # "linked" is proven to mean "has an account", not "has a request".
        for r in reqs["results"]:
            if r["requestedBy"]["id"] == 10:
                r["requestedBy"]["plexId"] = 555000100
        users = {
            "pageInfo": {"results": 2, "pages": 1},
            "results": [
                {"id": 10, "plexId": 555000100, "displayName": "Sarah"},
                {"id": 99, "plexId": 555000200, "displayName": "Mike"},
            ],
        }
        with respx.mock:
            respx.get("http://seerr/api/v1/request").mock(return_value=httpx.Response(200, json=reqs))
            respx.get("http://seerr/api/v1/user").mock(return_value=httpx.Response(200, json=users))
            respx.get("http://seerr/api/v1/settings/radarr").mock(
                return_value=httpx.Response(200, json=[{"name": "r", "is4k": False, "tagRequests": True}])
            )
            respx.get("http://seerr/api/v1/settings/sonarr").mock(return_value=httpx.Response(200, json=[]))
            respx.get("http://seerr/api/v1/media").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"results": 0}, "results": []})
            )
            r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        out = r.json()
        assert (out["overseerr"], out["radarr"], out["sonarr"], out["complete"]) == ("connected", "off", "off", True)
        assert out["servers"] == [{"kind": "radarr", "name": "r", "is4k": False, "tag_requests": True}]
        assert out["seerr_requests"] == len(reqs["results"])
        assert out["seerr_linked"] == 1  # of the requesters, only Sarah maps to someone on the roster
        people = {p["display_name"]: p for p in out["people"]}
        assert people["sarah"] == {"user_id": ids["sarah"], "display_name": "sarah", "linked": True, "ready": 1}
        assert people["mike"] == {"user_id": ids["mike"], "display_name": "mike", "linked": True, "ready": 0}

    def test_row_sources_resolves_tags_against_the_same_roster_as_the_run(self, client: TestClient):
        """A disabled person is still on the Users page and still owns their tag: the check lists them,
        and a tag typed on them and on someone enabled reads ambiguous here exactly as the run reads it
        — an enabled-only preview would have shown the tag resolved to the one person switched on."""
        _connect_radarr(client)
        with client.app.state.sessions() as session:
            session.query(User).filter_by(username="sarah").update({"requested_by_tag": "fam"})
            session.query(User).filter_by(username="mike").update({"enabled": False, "requested_by_tag": "fam"})
            session.commit()
            ids = {u.username: u.id for u in session.query(User).all()}
        with respx.mock:
            respx.get("http://radarr/api/v3/tag").mock(
                return_value=httpx.Response(200, json=[{"id": 1, "label": "fam"}])
            )
            respx.get("http://radarr/api/v3/movie").mock(
                return_value=httpx.Response(
                    200, json=[{"tmdbId": 501, "title": "A", "tags": [1], "hasFile": True, "movieFile": {}}]
                )
            )
            r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        out = r.json()
        people = {p["display_name"]: p for p in out["people"]}
        assert people["mike"]["user_id"] == ids["mike"]
        assert [(t["label"], t["ambiguous"], t["user_id"]) for t in out["tags"]] == [("fam", True, None)]

    @pytest.mark.parametrize(
        "row_param,expected",
        [
            # No row_id: nothing is being edited, so every enabled row's saved pattern joins the typed one.
            pytest.param(None, ("req-mike", True, ""), id="no-row-id-adds-every-enabled-rows-pattern"),
            pytest.param("no-id-disabled", ("req-mike", False, "mike"), id="no-row-id-ignores-a-disabled-rows-pattern"),
            # With row_id: the OTHER enabled requests rows' patterns join, as in a run.
            pytest.param("first", ("req-mike", True, ""), id="row-id-adds-the-other-enabled-rows-patterns"),
            # A disabled row's pattern is not in a run, so it is not in the preview.
            pytest.param("disabled", ("req-mike", False, "mike"), id="a-disabled-rows-pattern-is-not-in-play"),
        ],
    )
    def test_row_sources_with_a_row_id_judges_the_tag_against_every_enabled_requests_row(
        self, client: TestClient, row_param, expected
    ):
        """Sarah is nicknamed mike and Mike's username is mike: `req-mike` is Mike's under `req-{username}`
        alone, and nobody's once another enabled row renders `req-{name}` too — what a run decides."""
        _connect_radarr(client)
        with client.app.state.sessions() as session:
            session.query(User).filter_by(username="sarah").update({"nickname": "mike"})
            session.query(User).filter_by(username="mike").update({"enabled": True})
            session.add_all(
                [
                    Collection(
                        slug="a", name="A", build="per_person", requests_row=True, requests_tag_pattern="req-{username}"
                    ),
                    Collection(
                        slug="b",
                        name="B",
                        build="per_person",
                        requests_row=True,
                        requests_tag_pattern="req-{name}",
                        enabled=row_param not in ("disabled", "no-id-disabled"),
                    ),
                ]
            )
            session.commit()
            first = session.query(Collection).filter_by(slug="a").one().id
        params: dict[str, object] = {"pattern": "req-{username}"}
        if row_param in ("first", "disabled"):
            params["row_id"] = first
        with respx.mock:
            respx.get("http://radarr/api/v3/tag").mock(
                return_value=httpx.Response(200, json=[{"id": 1, "label": "req-mike"}])
            )
            respx.get("http://radarr/api/v3/movie").mock(
                return_value=httpx.Response(
                    200, json=[{"tmdbId": 501, "title": "A", "tags": [1], "hasFile": True, "movieFile": {}}]
                )
            )
            r = client.get("/api/requests/row-sources", params=params)

        assert r.status_code == 200, r.text
        tags = r.json()["tags"]
        assert [(t["label"], t["ambiguous"], t["display_name"]) for t in tags] == [expected]

    def test_row_sources_radarr_alone_is_connected_even_when_its_tags_need_overseerr(self, client: TestClient):
        """The Arr-tags-without-Overseerr setup this screen exists for: the engine's advice names
        Overseerr, and that must not read as a Radarr outage."""
        _connect_radarr(client)
        with respx.mock:
            respx.get("http://radarr/api/v3/tag").mock(
                return_value=httpx.Response(200, json=[{"id": 1, "label": "10-sarah"}])
            )
            respx.get("http://radarr/api/v3/movie").mock(return_value=httpx.Response(200, json=[]))
            r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        out = r.json()
        assert (out["overseerr"], out["radarr"], out["sonarr"], out["complete"]) == ("off", "connected", "off", True)
        assert any("Overseerr isn't connected" in p for p in out["problems"])

    def test_row_sources_refuses_a_pattern_longer_than_the_column_it_previews(self, client: TestClient):
        """`requests_tag_pattern` is stored at 128; a preview of what could never be saved is refused."""
        assert client.get("/api/requests/row-sources", params={"pattern": "x" * 128}).status_code == 200
        assert client.get("/api/requests/row-sources", params={"pattern": "x" * 129}).status_code == 422

    def test_row_sources_says_off_when_nothing_is_configured(self, client: TestClient):
        out = client.get("/api/requests/row-sources").json()

        assert (out["overseerr"], out["radarr"], out["sonarr"], out["complete"]) == ("off", "off", "off", True)
        assert out["people"] and all(p["linked"] is False and p["ready"] == 0 for p in out["people"])

    def test_row_sources_redacts_credentials_in_a_failure_before_a_read_starts(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        _connect_overseerr(client)

        def boom(*_a: object, **_k: object) -> None:
            raise RuntimeError("refused http://seerr/api?apikey=SUPERSECRETKEY123")

        monkeypatch.setattr("shortlist.engine.requests_row.collect_requests", boom)
        r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        assert "SUPERSECRETKEY123" not in r.text
        assert any(p.startswith("Request sources could not be read") for p in r.json()["problems"])

    def test_row_sources_says_unreachable_when_overseerr_is_down(self, client: TestClient):
        _connect_overseerr(client)
        with respx.mock:
            respx.get(url__startswith="http://seerr/").mock(side_effect=httpx.ConnectError("refused"))
            r = client.get("/api/requests/row-sources")

        assert r.status_code == 200, r.text
        out = r.json()
        assert (out["overseerr"], out["complete"]) == ("unreachable", False)
        assert any(p.startswith("Overseerr could not be read") for p in out["problems"])


class TestWhereASentTitleWent:
    """The Sent log is a record: it names the app a title was sent to, whatever the route is today."""

    @staticmethod
    def _dispatch(client: TestClient, tmdb_id: int, service: str, status: str, *, minutes: int) -> None:
        with client.app.state.sessions() as session:
            session.add(
                AssistantRequestDispatch(
                    origin="manual",
                    destination=f"http://{service}.test",
                    request_body={"title": {"tmdb_id": tmdb_id, "media_type": "movie"}, "target": {"service": service}},
                    status=status,
                    finished_at=_EPOCH + timedelta(minutes=minutes),
                )
            )
            session.commit()

    def test_the_newest_succeeded_send_names_the_app_and_an_unrecorded_title_names_none(self, client: TestClient):
        _seed(client, [{"tmdb_id": 1, "status": "sent"}, {"tmdb_id": 2, "status": "sent"}])
        self._dispatch(client, 1, "radarr", "succeeded", minutes=1)
        self._dispatch(client, 1, "overseerr", "succeeded", minutes=2)
        self._dispatch(client, 1, "radarr", "refused", minutes=3)
        self._dispatch(client, 2, "radarr", "outcome_unknown", minutes=4)

        items = client.get("/api/requests", params={"status": "sent"}).json()["items"]

        assert {item["tmdb_id"]: item["sent_via"] for item in items} == {1: "overseerr", 2: None}
