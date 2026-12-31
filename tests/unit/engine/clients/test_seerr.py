"""Overseerr/Jellyseerr client tests.

Response bodies come from `tests/fixtures/overseerr_*.json`, which are **recorded from a live Seerr
3.4.1** — each file's `_provenance` says exactly what was captured and what was sanitised. Per the
testing rules we assert the REQUEST payloads (the body fields the client is responsible for:
mediaType, mediaId, seasons, userId), not merely that a call happened.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
import respx

from shortlist.engine.clients import http_retry
from shortlist.engine.clients.seerr import PartialRead, SeerrClient, SeerrError
from shortlist.engine.models import MediaType, MissingTitle, RequestConfig, SeerrTarget, TitleKey
from shortlist.engine.requests import missing as requests_mod
from tests.log_support import captured_logs, captured_messages
from tests.unit.engine.requests.requests_support import demand_of

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"

TARGET = SeerrTarget(url="http://overseerr.test", api_key="ok")
BASE = "http://overseerr.test/api/v1"


def _media_page() -> dict:
    return json.loads((FIXTURES / "overseerr_media_page.json").read_text())


def _fixture_ids() -> dict[int, tuple[str, int]]:
    """``{status: (media_type, tmdb_id)}`` from the recorded page — one row per status.

    Derived, never hard-coded: this fixture holds REAL ids from a real server, and re-recording it
    changes every one of them. A test that pins the numbers would have to be rewritten each time,
    which is how a fixture quietly stops being re-recorded.
    """
    return {r["status"]: (r["mediaType"], r["tmdbId"]) for r in _media_page()["results"]}


def _fixture_id(status: int, kind: str) -> int:
    """The recorded tmdb id for one (status, mediaType) pair.

    Keyed on BOTH, because several statuses appear as a movie AND a tv row and a status-only lookup
    silently returns whichever came last — which is how this helper first handed a `tv` id to a
    `MediaType.MOVIE` call and made a "skipped" test assert "requested" instead.
    """
    return next(r["tmdbId"] for r in _media_page()["results"] if r["status"] == status and r["mediaType"] == kind)


def _users_page() -> dict:
    return json.loads((FIXTURES / "overseerr_users_page.json").read_text())


def _client(**kwargs) -> SeerrClient:
    """A client whose throttle never sleeps — the rate limiter is tested by its own case."""
    return SeerrClient(kwargs.pop("target", TARGET), min_write_interval=0.0, **kwargs)


class TestPing:
    def test_ping_names_the_account_the_key_belongs_to(self):
        with respx.mock:
            route = respx.get(f"{BASE}/auth/me").mock(
                return_value=httpx.Response(200, json={"id": 1, "displayName": "serverowner"})
            )
            assert "serverowner" in _client().ping()
        assert route.calls[0].request.headers["X-Api-Key"] == "ok"

    def test_ping_uses_auth_me_not_the_unauthenticated_status_endpoint(self):
        """`/status` declares `security: []`, so it answers 200 to a wrong key.

        Testing against it would call a broken connection healthy — the single reason this client
        pings `/auth/me` instead, and the reason that choice is pinned by a test.
        """
        with respx.mock:
            respx.get(f"{BASE}/auth/me").mock(return_value=httpx.Response(401, json={"message": "denied"}))
            status = respx.get(f"{BASE}/status").mock(return_value=httpx.Response(200, json={"version": "1.33.2"}))
            with pytest.raises(SeerrError, match="rejected the API key"):
                _client().ping()
        assert not status.called

    def test_a_non_json_body_says_to_check_the_url_and_proxy(self):
        """A 200 of HTML is a reverse proxy or SSO page, not the app — say which."""
        with respx.mock:
            respx.get(f"{BASE}/auth/me").mock(return_value=httpx.Response(200, text="<html>login</html>"))
            with pytest.raises(SeerrError, match="non-JSON body"):
                _client().ping()

    def test_a_403_blames_the_permission_not_the_key(self):
        """A working key whose account lacks Manage Requests. Calling that "rejected the API key"
        sends the owner off to regenerate a key that was never the problem — and the permission it
        is nearly always about is the one "Request as" needs."""
        with respx.mock:
            respx.get(f"{BASE}/auth/me").mock(return_value=httpx.Response(403, json={"message": "no"}))
            with pytest.raises(SeerrError, match="Manage Requests"):
                _client().ping()

    def test_the_error_never_carries_the_api_key_or_url(self):
        target = SeerrTarget(url="http://overseerr.test", api_key="SEERR-KEY-CANARY")
        cause = httpx.ConnectError(f"refused {BASE}/auth/me with X-Api-Key SEERR-KEY-CANARY")
        with respx.mock:
            respx.get(f"{BASE}/auth/me").mock(side_effect=cause)
            with pytest.raises(SeerrError) as excinfo:
                _client(target=target).ping()
        message = str(excinfo.value)
        assert "SEERR-KEY-CANARY" not in message and "overseerr.test" not in message


class TestMediaState:
    def test_only_an_available_film_has_an_id_to_put_back(self):
        films = [r for r in _media_page()["results"] if r["mediaType"] == "movie" and not r["downloadStatus"]]
        with respx.mock:
            route = respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=_media_page()))
            client = _client()
            counted = {r["status"]: client.on_the_server(TitleKey(r["tmdbId"], MediaType.MOVIE)) for r in films}
            client.media_state()
        assert len(counted) > 1 and [status for status, found in counted.items() if found] == [5]
        assert route.call_count == 1

    @pytest.mark.parametrize(
        ("media", "request_status", "is4k", "posted"),
        [
            (4, 2, False, "processing"),
            (4, 1, False, "pending"),
            (4, 5, False, "unknown"),  # finished when Overseerr took the clip for the title
            (5, 2, True, "unknown"),
            (3, 2, False, ""),  # put back or synced since the list was read
        ],
    )
    def test_a_title_is_put_back_to_what_its_open_request_makes_it(self, media, request_status, is4k, posted):
        title = json.loads((FIXTURES / "overseerr_title.json").read_text())
        title["mediaInfo"]["status"] = media
        title["mediaInfo"]["requests"][0] |= {"status": request_status, "is4k": is4k}
        with respx.mock:
            respx.get(f"{BASE}/tv/57243").mock(return_value=httpx.Response(200, json=title))
            record = _media_page()["results"][0]  # the reply is the media record itself
            route = respx.post(url__startswith=f"{BASE}/media/14/").mock(return_value=httpx.Response(200, json=record))
            assert _client().put_back(TitleKey(57243, MediaType.SHOW)) == posted
        assert [call.request.url.path.rsplit("/", 1)[-1] for call in route.calls] == ([posted] if posted else [])
        assert all(json.loads(call.request.content) == {"is4k": False} for call in route.calls)

    def test_a_title_this_instance_has_no_record_of_is_left(self):
        with respx.mock:
            respx.get(f"{BASE}/movie/949").mock(return_value=httpx.Response(200, json={"id": 949, "title": "Heat"}))
            assert _client().put_back(TitleKey(949, MediaType.MOVIE)) == ""

    def test_maps_overseerr_status_codes_to_the_inbox_vocabulary(self):
        with respx.mock:
            respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=_media_page()))
            state = _client().media_state()
        ids = _fixture_ids()

        def status_of(code: int) -> str | None:
            kind, tmdb_id = ids[code]
            return state[TitleKey(tmdb_id, MediaType.MOVIE if kind == "movie" else MediaType.SHOW)]

        assert status_of(5) == "downloaded"  # AVAILABLE
        # PENDING gets its OWN word: the inbox renders "queued" as "Searching", which would dress up
        # "a person has not approved this yet" as the machine already working on it.
        assert status_of(2) == "awaiting_approval"
        # PROCESSING and PARTIALLY_AVAILABLE are NOT "downloading". Measured on the server this
        # fixture came from: 76 rows were PROCESSING and exactly ONE was moving — the rest are
        # approved-but-unreleased films and airing series, resting there indefinitely.
        assert status_of(3) == "queued"  # PROCESSING, nothing in the download client
        assert status_of(4) == "queued"  # PARTIALLY_AVAILABLE

    def test_downloadstatus_is_what_makes_a_title_downloading(self):
        """The only honest "moving right now" signal the API offers — it carries the download
        client's own sizeLeft/timeLeft, so a non-empty one is a fact rather than an inference."""
        rows = {
            "pageInfo": {"pages": 1},
            "results": [
                {"mediaType": "movie", "tmdbId": 1, "status": 3, "downloadStatus": []},
                {"mediaType": "movie", "tmdbId": 2, "status": 3, "downloadStatus": [{"sizeLeft": 42}]},
            ],
        }
        with respx.mock:
            respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=rows))
            state = _client().media_state()
        assert state[TitleKey(1, MediaType.MOVIE)] == "queued"
        assert state[TitleKey(2, MediaType.MOVIE)] == "downloading"

    def test_a_deleted_or_unknown_row_is_not_known_so_the_title_stays_requestable(self):
        """DELETED and UNKNOWN say nothing is on its way.

        Treating them as "present" would make a title the server once held, and no longer has,
        permanently unrequestable — a hole in the library that nothing could ever fill. Between them
        these were 1,828 of the 5,000 sampled rows, so this is the common case, not an edge.

        DELETED is 7 here, which is documented NOWHERE — not in Overseerr's spec and not in the
        server's own shipped seerr-api.yml, both of which say 6 and stop. Only the running code says
        otherwise. Which is why the mapping is an allow-list: an unrecognised code means "unknown",
        and unknown means requestable.
        """
        ids = _fixture_ids()
        with respx.mock:
            respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=_media_page()))
            state = _client().media_state()
        for code in (1, 7):
            kind, tmdb_id = ids[code]
            assert TitleKey(tmdb_id, MediaType.MOVIE if kind == "movie" else MediaType.SHOW) not in state

    def test_show_ids_are_keyed_by_tmdb_not_tvdb(self):
        """The reason this target needs no TVDB crossing at all.

        A recorded show row carries BOTH a tmdb and a tvdb id; reading the wrong one would silently
        key the whole show side against a namespace the inbox never uses.
        """
        with respx.mock:
            respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=_media_page()))
            state = _client().media_state()
        row = next(r for r in _media_page()["results"] if r["mediaType"] == "tv" and r.get("tvdbId"))
        assert TitleKey(row["tmdbId"], MediaType.SHOW) in state
        assert TitleKey(row["tvdbId"], MediaType.SHOW) not in state

    def test_pages_until_a_short_page(self):
        size = SeerrClient._PAGE_SIZE
        page_one = {
            "pageInfo": {"pages": 2},
            "results": [{"mediaType": "movie", "tmdbId": i, "status": 5} for i in range(size)],
        }
        page_two = {"pageInfo": {"pages": 2}, "results": [{"mediaType": "movie", "tmdbId": 999_999, "status": 5}]}
        with respx.mock:
            route = respx.get(f"{BASE}/media").mock(
                side_effect=[httpx.Response(200, json=page_one), httpx.Response(200, json=page_two)]
            )
            state = _client().media_state()
        assert len(state) == size + 1
        assert TitleKey(999_999, MediaType.MOVIE) in state
        # Derived from the constant, not hard-coded: the page size is a measured value that has
        # already changed once (100 -> 1000 after walking a real 26,941-row library).
        assert route.calls[1].request.url.params["skip"] == str(size)

    def test_a_page_with_no_usable_mediatype_warns_rather_than_reading_as_an_empty_library(self):
        """The one shape that would fail silently.

        `mediaType` is undocumented in the published MediaInfo schema, so a fork dropping it would
        make every row unusable — and an unusable page is byte-identical to a healthy empty library.
        The run still fails open (a redundant request, never a wrong one), but it must say so.
        """
        rows = {"pageInfo": {"pages": 1}, "results": [{"tmdbId": 273481, "status": 5}]}
        # loguru does not route through stdlib logging, so `caplog` sees nothing — sink pattern.
        with captured_messages() as lines, respx.mock:
            respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=rows))
            state = _client().media_state()
        assert state == {}
        assert any("mediaType" in line for line in lines)

    @pytest.mark.parametrize(
        "usable,unusable,level",
        [(1, 3, "WARNING"), (2, 2, "DEBUG"), (3, 1, "DEBUG")],
        ids=["most-unusable", "exactly-half", "a-few"],
    )
    def test_unusable_rows_are_warned_about_only_past_half(self, usable, unusable, level):
        results = [{"mediaType": "movie", "tmdbId": i, "status": 5} for i in range(usable)]
        results += [{"tmdbId": 100 + i, "status": 5} for i in range(unusable)]
        with captured_logs() as records, respx.mock:
            respx.get(f"{BASE}/media").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": results})
            )
            _client().media_state()
        assert [r["level"].name for r in records if "mediaType" in r["message"]] == [level]

    def test_status_6_is_not_a_known_state(self):
        """6 means blocklisted on one product and deleted on another, so it says nothing."""
        rows = {"pageInfo": {"pages": 1}, "results": [{"mediaType": "movie", "tmdbId": 1, "status": 6}]}
        with respx.mock:
            respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=rows))
            assert _client().media_state() == {}

    def test_state_is_fetched_once_per_client(self):
        """The run's reconcile and the send's presence check must not walk the library twice."""
        with respx.mock:
            route = respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=_media_page()))
            client = _client()
            client.media_state()
            client.media_state()
        assert route.call_count == 1


class TestUsers:
    def test_names_every_account_for_the_request_as_dropdown(self):
        with respx.mock:
            respx.get(f"{BASE}/user").mock(return_value=httpx.Response(200, json=_users_page()))
            users = _client().users()
        # `permissions` comes straight from the recorded fixture; the two auto-approve flags are
        # derived from it with the bits read off a live Seerr (ADMIN=2 implies every permission,
        # which is why the owner row approves without carrying an AUTO_APPROVE bit at all).
        assert users == [
            {
                "id": 1,
                "name": "serverowner",
                "auto_approve_movies": True,
                "auto_approve_tv": True,
                "is_plex_user": True,
                "plex_id": 111111,
            },
            {
                "id": 4,
                "name": "Shortlist",
                "auto_approve_movies": False,
                "auto_approve_tv": False,
                # userType 2 — a local account made inside Overseerr, not a person on the server.
                "is_plex_user": False,
                "plex_id": None,
            },
            {
                "id": 7,
                "name": "Guest",
                "auto_approve_movies": False,
                "auto_approve_tv": False,
                "is_plex_user": True,
                "plex_id": 222222,
            },
        ]

    def test_falls_back_through_the_documented_name_fields(self):
        """`displayName` is what the live API returns but is NOT in the published User schema."""
        payload = {
            "pageInfo": {"pages": 1},
            "results": [
                {"id": 2, "username": "local-user"},
                {"id": 3, "plexUsername": "plex-user"},
                {"id": 5, "email": "only@example.test"},
                {"id": 6},
            ],
        }
        with respx.mock:
            respx.get(f"{BASE}/user").mock(return_value=httpx.Response(200, json=payload))
            users = _client().users()
        assert [u["name"] for u in users] == ["local-user", "plex-user", "only@example.test", "User 6"]
        # No `permissions` at all reads as no auto-approval — the cautious direction, since the
        # screen uses it to promise whether a title starts downloading.
        assert all(not u["auto_approve_movies"] and not u["auto_approve_tv"] for u in users)


class TestAForbiddenUserReadNamesItsPermission:
    @pytest.mark.parametrize(
        ("method", "args", "path", "permission"),
        [
            ("users", (), "/user", "Manage Users"),
            ("user_identities", (), "/user", "Manage Users"),
            ("user_watchlist", (7,), "/user/7/watchlist", "Manage Requests"),
        ],
    )
    def test_a_403_names_the_permission_the_read_needs(self, method, args, path, permission):
        with respx.mock:
            respx.get(f"{BASE}{path}").mock(return_value=httpx.Response(403, json={"message": "no"}))
            with pytest.raises(SeerrError, match=f"{permission} permission"):
                getattr(_client(), method)(*args)


class TestRequestTitle:
    def _mock_media(self, payload: dict | None = None):
        return respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=payload or _media_page()))

    def test_a_movie_request_sends_media_type_and_the_tmdb_id(self):
        with respx.mock:
            self._mock_media()
            post = respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            status, _, slug = _client().request_title(603, MediaType.MOVIE, dry_run=False)
        assert status == "requested"
        assert slug is None
        assert json.loads(post.calls[0].request.content) == {"mediaType": "movie", "mediaId": 603}

    def test_a_show_request_asks_for_all_seasons(self):
        """Overseerr accepts a show request with no seasons and then never sends it to Sonarr —
        the request sits approved forever with nothing behind it."""
        with respx.mock:
            self._mock_media()
            post = respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            _client().request_title(94997, MediaType.SHOW, dry_run=False)
        assert json.loads(post.calls[0].request.content) == {
            "mediaType": "tv",
            "mediaId": 94997,
            "seasons": "all",
        }

    def test_request_as_user_id_files_the_request_as_that_account(self):
        """`X-API-User`, never a body `userId`. Overseerr, Seerr and Jellyseerr (`MediaRequest.request`)
        take `userId` only for quota and request permission, and decide APPROVED or PENDING from the
        CALLER's permissions. Filing for someone else needs Manage Requests, which is itself an
        auto-approve permission, so every request filed "as" an account with auto-approve off was
        approved anyway. `X-API-User` makes the API key act as that account (`middleware/auth.ts`),
        so its permission, quota and approval all apply."""
        target = SeerrTarget(url="http://overseerr.test", api_key="ok", request_as_user_id=4)
        with respx.mock:
            self._mock_media()
            post = respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            _client(target=target).request_title(603, MediaType.MOVIE, dry_run=False)
        request = post.calls[0].request
        assert request.headers["X-API-User"] == "4"
        assert request.headers["X-Api-Key"] == "ok"
        assert json.loads(request.content) == {"mediaType": "movie", "mediaId": 603}

    def test_request_as_applies_only_to_filing_not_to_reading_what_the_instance_has(self):
        """The media and blocklist reads need the key's own account: a requester account cannot list
        every title on the server, and reading as one would fail the duplicate check."""
        target = SeerrTarget(url="http://overseerr.test", api_key="ok", request_as_user_id=4)
        with respx.mock:
            media = self._mock_media()
            respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            _client(target=target).request_title(603, MediaType.MOVIE, dry_run=False)
        assert all("X-API-User" not in call.request.headers for call in media.calls)

    def test_server_default_sends_no_account_at_all(self):
        """Neither a header nor a null `userId`: "Server default" in the UI means the key's own account."""
        with respx.mock:
            self._mock_media()
            post = respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            _client().request_title(603, MediaType.MOVIE, dry_run=False)
        request = post.calls[0].request
        assert "X-API-User" not in request.headers
        assert "userId" not in json.loads(request.content)

    def test_a_refused_request_says_what_the_instance_said(self):
        """A 403 on filing is the ACCOUNT's permission or quota, or a blocklisted title, and the instance
        names which. Blaming Manage Requests sent owners after a permission filing no longer needs."""
        target = SeerrTarget(url="http://overseerr.test", api_key="ok", request_as_user_id=4)
        with respx.mock:
            self._mock_media()
            respx.post(f"{BASE}/request").mock(
                return_value=httpx.Response(403, json={"message": "You do not have permission to make movie requests."})
            )
            with pytest.raises(SeerrError) as raised:
                _client(target=target).request_title(603, MediaType.MOVIE, dry_run=False)
        assert "You do not have permission to make movie requests." in str(raised.value)
        assert "Manage Requests" not in str(raised.value)
        assert "rejected the API key" not in str(raised.value)

    def test_a_title_overseerr_already_knows_is_skipped_not_re_requested(self):
        with respx.mock:
            self._mock_media()
            post = respx.post(f"{BASE}/request")
            tmdb_id = _fixture_id(5, "movie")  # an AVAILABLE film from the recorded page
            status, detail, _ = _client().request_title(tmdb_id, MediaType.MOVIE, dry_run=False)
        assert status == "skipped_present"
        assert "downloaded" in detail
        assert not post.called

    def test_a_show_request_can_name_its_seasons(self):
        with respx.mock:
            self._mock_media()
            post = respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            _, detail, _ = _client().request_title(94997, MediaType.SHOW, dry_run=False, seasons=[1, 2])
        assert json.loads(post.calls[0].request.content)["seasons"] == [1, 2]
        assert "seasons 1-2" in detail

    def test_the_dry_run_names_the_seasons(self):
        with respx.mock:
            self._mock_media()
            post = respx.post(f"{BASE}/request")
            _, detail, _ = _client().request_title(94997, MediaType.SHOW, dry_run=True, seasons=[3])
        assert "season 3" in detail
        assert not post.called

    def test_a_movie_never_sends_seasons(self):
        with respx.mock:
            self._mock_media()
            post = respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            _client().request_title(603, MediaType.MOVIE, dry_run=False, seasons=[1])
        assert "seasons" not in json.loads(post.calls[0].request.content)

    def test_dry_run_writes_nothing(self):
        with respx.mock:
            self._mock_media()
            post = respx.post(f"{BASE}/request")
            status, _, _ = _client().request_title(603, MediaType.MOVIE, dry_run=True)
        assert status == "would_request"
        assert not post.called

    def test_a_refused_request_keeps_the_apps_own_message(self):
        """Any non-2xx, whatever it means. Overseerr's code for a duplicate is deliberately NOT
        special-cased: the API docs do not state it, and guessing one would turn a real failure
        into a silent "already there". The app's own words reach the inbox instead."""
        with respx.mock:
            self._mock_media()
            respx.post(f"{BASE}/request").mock(
                return_value=httpx.Response(409, json={"message": "Request for this media already exists"})
            )
            with pytest.raises(SeerrError, match="already exists"):
                _client().request_title(603, MediaType.MOVIE, dry_run=False)


class TestFailingOpen:
    """What happens when the media walk cannot be done — the contract the run path depends on."""

    def test_a_request_still_goes_out_when_the_library_cannot_be_read(self):
        """The bug this pins: `request_title` raised, so `_apply_seerr_state`'s fail-open was undone
        one step later and EVERY title in the run became an error instead of being requested."""
        with respx.mock:
            respx.get(f"{BASE}/media").mock(side_effect=httpx.ConnectError("down"))
            post = respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            status, _, _ = _client().request_title(603, MediaType.MOVIE, dry_run=False)
        assert status == "requested"
        assert json.loads(post.calls[0].request.content) == {"mediaType": "movie", "mediaId": 603}

    def test_a_failed_walk_is_attempted_once_per_client_not_once_per_title(self):
        """Three HTTP retries live inside each attempt, so re-walking per title turns one outage
        into a long stall on every send in the run."""
        with respx.mock:
            route = respx.get(f"{BASE}/media").mock(side_effect=httpx.ConnectError("down"))
            respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 9}))
            client = _client()
            for tmdb_id in (603, 604, 605):
                client.request_title(tmdb_id, MediaType.MOVIE, dry_run=False)
        # One attempt, retried internally by http_retry — never a second walk.
        assert route.call_count == http_retry.DEFAULT_ATTEMPTS

    def test_the_status_endpoint_still_learns_the_walk_failed(self):
        """`request_title` swallows it; `media_state` must NOT, or the inbox could not tell
        "Overseerr tracks none of these" from "Overseerr never answered"."""
        with respx.mock:
            respx.get(f"{BASE}/media").mock(side_effect=httpx.ConnectError("down"))
            client = _client()
            with pytest.raises(SeerrError):
                client.media_state()
            with pytest.raises(SeerrError):
                client.media_state()  # the memoised error, re-raised rather than re-fetched


class TestNaming:
    def test_ping_falls_back_through_the_name_fields_and_never_crashes_on_a_bare_reply(self):
        with respx.mock:
            respx.get(f"{BASE}/auth/me").mock(return_value=httpx.Response(200, json={"id": 1}))
            assert _client().ping().endswith("?")

    def test_a_blank_display_name_does_not_win_over_a_real_username(self):
        """`or`-chaining already skipped "", but not "   " — which reads as a nameless account."""
        with respx.mock:
            respx.get(f"{BASE}/auth/me").mock(
                return_value=httpx.Response(200, json={"id": 1, "displayName": "   ", "username": "real"})
            )
            assert "real" in _client().ping()


class TestTheEngineDrivesTheRealClient:
    """`request_missing` against the REAL `SeerrClient`, with only HTTP faked.

    Every other engine test uses `FakeSeerr`, and a fake can drift from the interface it stands in
    for — it already did: `_send_claims` began keying its client cache by `client.target` and the
    fake, lacking the attribute, AttributeError'd on a path the tests were meant to be covering.
    This is the one case where nothing between the pipeline and the wire is a stand-in.
    """

    def _cfg(self):
        return RequestConfig(
            enabled=True,
            overseerr=TARGET,
            min_rating=7.0,
            min_votes=100,
            max_per_run=10,
            auto_min_demand=1,
            auto_min_rating=0.0,
        )

    def _mock_blocklist(self, rows=None):
        return respx.get(f"{BASE}/blocklist").mock(
            return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": rows or []})
        )

    def _run(self, demand, *, dry_run=False):
        cfg = self._cfg()
        return requests_mod.request_missing(
            cfg,
            _EngineTmdb(),
            [requests_mod.RowRequest("picked", cfg, demand)],
            dry_run=dry_run,
            min_write_interval=0.0,
        )

    def test_a_movie_and_a_show_reach_the_wire_correctly_shaped(self):
        demand = demand_of(
            MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3),
            MissingTitle(94997, "a show", MediaType.SHOW, 2022, rating=8.8, vote_count=900, demand=3),
        )
        with respx.mock:
            self._mock_blocklist()
            respx.get(f"{BASE}/media").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": []})
            )
            post = respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 1}))
            report = self._run(demand)

        bodies = sorted((json.loads(c.request.content) for c in post.calls), key=lambda b: b["mediaId"])
        assert bodies == [
            {"mediaType": "movie", "mediaId": 603},
            {"mediaType": "tv", "mediaId": 94997, "seasons": "all"},
        ]
        assert {o.status for o in report.outcomes} == {"requested"}
        assert len(report.sent) == 2

    def test_the_run_walks_media_once_for_the_reconcile_and_the_send_together(self):
        demand = demand_of(
            *(
                MissingTitle(i, f"title {i}", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3)
                for i in (603, 604, 605)
            )
        )
        with respx.mock:
            self._mock_blocklist()
            media = respx.get(f"{BASE}/media").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": []})
            )
            respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 1}))
            self._run(demand)
        # The reconcile client is seeded into the send's cache, so three sends add no second walk.
        assert media.call_count == 1

    def test_a_title_overseerr_already_has_never_reaches_the_wire(self):
        present_id = _fixture_id(5, "movie")  # an AVAILABLE film from the recorded page
        demand = demand_of(
            MissingTitle(present_id, "already there", MediaType.MOVIE, 2015, rating=8.7, vote_count=900, demand=3),
        )
        with respx.mock:
            self._mock_blocklist()
            respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=_media_page()))
            post = respx.post(f"{BASE}/request")
            report = self._run(demand)
        assert not post.called
        assert report.sent == []

    def test_an_unreachable_overseerr_still_sends_rather_than_erroring_every_title(self):
        """The fail-open contract, proved through the pipeline rather than at the client alone."""
        demand = demand_of(
            MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3),
        )
        with respx.mock:
            self._mock_blocklist()
            respx.get(f"{BASE}/media").mock(side_effect=httpx.ConnectError("down"))
            post = respx.post(f"{BASE}/request").mock(return_value=httpx.Response(201, json={"id": 1}))
            report = self._run(demand)
        assert post.called
        assert [o.status for o in report.outcomes] == ["requested"]

    def test_a_dry_run_reaches_no_write_at_all(self):
        demand = demand_of(
            MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3),
        )
        with respx.mock:
            self._mock_blocklist()
            respx.get(f"{BASE}/media").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": []})
            )
            post = respx.post(f"{BASE}/request")
            report = self._run(demand, dry_run=True)
        assert not post.called
        assert [o.status for o in report.outcomes] == ["would_request"]


class _EngineTmdb:
    """The TMDB surface `request_missing` touches on the Overseerr route.

    A show's TVDB id IS read here, though it never goes on the wire: Seerr hands a show to Sonarr by
    TVDB id and deletes a request it cannot map, so Shortlist holds back a show without one. This stub
    used to raise on the lookup, pinning the assumption that the route never needs it."""

    def tvdb_id(self, tmdb_id: int, media_type) -> int | None:
        return 900_000 + tmdb_id

    def imdb_id(self, tmdb_id: int, media_type) -> str | None:
        return None

    def poster_path(self, tmdb_id: int, media_type) -> str:
        return ""

    def overview(self, tmdb_id: int, media_type) -> str:
        return ""


class TestTheBlocklist:
    """The exclusion list this route was wrongly documented as lacking."""

    def test_blocklisted_titles_come_back_keyed_by_type_and_id(self):
        rows = {
            "pageInfo": {"pages": 1},
            "results": [
                {"tmdbId": 603, "title": "x", "media": {"mediaType": "movie", "tmdbId": 603}},
                {"tmdbId": 1399, "title": "y", "media": {"mediaType": "tv", "tmdbId": 1399}},
            ],
        }
        with respx.mock:
            respx.get(f"{BASE}/blocklist").mock(return_value=httpx.Response(200, json=rows))
            assert _client().blocklisted() == {TitleKey(603, MediaType.MOVIE), TitleKey(1399, MediaType.SHOW)}

    def test_a_row_with_no_media_object_blocks_both_types(self):
        """Half-knowing that the owner said never is not a reason to ask."""
        rows = {"pageInfo": {"pages": 1}, "results": [{"tmdbId": 603, "title": "x"}]}
        with respx.mock:
            respx.get(f"{BASE}/blocklist").mock(return_value=httpx.Response(200, json=rows))
            assert _client().blocklisted() == {TitleKey(603, MediaType.MOVIE), TitleKey(603, MediaType.SHOW)}

    def test_it_falls_back_to_the_deprecated_alias(self):
        with respx.mock:
            respx.get(f"{BASE}/blocklist").mock(return_value=httpx.Response(404))
            respx.get(f"{BASE}/blacklist").mock(
                return_value=httpx.Response(
                    200,
                    json={"pageInfo": {"pages": 1}, "results": [{"tmdbId": 7, "media": {"mediaType": "movie"}}]},
                )
            )
            assert _client().blocklisted() == {TitleKey(7, MediaType.MOVIE)}

    def test_an_instance_serving_neither_simply_has_no_blocklist(self):
        """Classic Overseerr. Fails OPEN — a redundant request, never a suppressed title."""
        with respx.mock:
            respx.get(f"{BASE}/blocklist").mock(return_value=httpx.Response(404))
            respx.get(f"{BASE}/blacklist").mock(return_value=httpx.Response(404))
            assert _client().blocklisted() == set()

    def test_a_successful_empty_read_is_authoritative_and_does_not_try_the_alias(self):
        """An empty blocklist is an answer, not a failure — the real server this was built against
        has exactly that, and re-asking the deprecated alias would be a wasted round trip."""
        with respx.mock:
            respx.get(f"{BASE}/blocklist").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": []})
            )
            alias = respx.get(f"{BASE}/blacklist")
            assert _client().blocklisted() == set()
        assert not alias.called

    def test_it_is_read_once_per_client(self):
        with respx.mock:
            route = respx.get(f"{BASE}/blocklist").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": []})
            )
            client = _client()
            client.blocklisted()
            client.blocklisted()
        assert route.call_count == 1

    def test_a_broken_blocklist_never_fails_the_reconcile(self):
        """It sits inside the same guard as the media walk: a reconcile problem must cost a redundant
        request, never the whole request pass."""
        from shortlist.engine.requests.missing import _apply_seerr_state

        class Boom(SeerrClient):
            def media_state(self):
                return {}

            def blocklisted(self):
                raise SeerrError("Overseerr unreachable (ConnectError)")

        pool = [MissingTitle(603, "a movie", MediaType.MOVIE, 1999, rating=8.7, vote_count=900, demand=3)]
        kept, dropped, present = _apply_seerr_state(pool, Boom(TARGET))
        assert kept == pool and dropped == 0 and present == set()


class TestWhoAutoApproves:
    """Which accounts skip Overseerr's approval queue — bits read off a live Seerr 3.4.1."""

    def _users(self, *perms: int) -> list[dict]:
        rows = [{"id": i, "displayName": f"u{i}", "permissions": p} for i, p in enumerate(perms)]
        with respx.mock:
            respx.get(f"{BASE}/user").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": rows})
            )
            return _client().users()

    def test_admin_approves_everything_without_any_auto_approve_bit(self):
        """The case that matters most: an owner's API key is an admin, and Overseerr's own permission
        check short-circuits on ADMIN — so it approves instantly while carrying none of the
        AUTO_APPROVE bits. Reading only those bits would label it "requests wait", which is the exact
        opposite of what it does."""
        [admin] = self._users(2)
        assert admin["auto_approve_movies"] and admin["auto_approve_tv"]

    def test_the_blanket_bit_covers_both_types(self):
        [u] = self._users(128 | 32)
        assert u["auto_approve_movies"] and u["auto_approve_tv"]

    def test_per_type_bits_are_read_separately(self):
        films, shows = self._users(256 | 32, 512 | 32)
        assert films["auto_approve_movies"] and not films["auto_approve_tv"]
        assert shows["auto_approve_tv"] and not shows["auto_approve_movies"]

    def test_a_plain_requester_approves_nothing(self):
        """32 = REQUEST, which is what every ordinary Plex user on a real instance carries."""
        [u] = self._users(32)
        assert not u["auto_approve_movies"] and not u["auto_approve_tv"]


class TestUserListingTagPushAndSendEdges:
    """Edge cases of listing accounts, pushing tags and sending requests, each a way one has gone wrong."""

    def _users(self, *rows: dict) -> list[dict]:
        with respx.mock:
            respx.get(f"{BASE}/user").mock(
                return_value=httpx.Response(
                    200, json={"pageInfo": {"pages": 1, "results": len(rows)}, "results": list(rows)}
                )
            )
            return _client().users()

    def test_manage_requests_auto_approves_even_without_an_auto_approve_bit(self):
        """Read from Overseerr's approval RULE, not its permission enum. `MediaRequest.js` on a live
        3.4.1: `hasPermission([AUTO_APPROVE, AUTO_APPROVE_MOVIE, MANAGE_REQUESTS], {or})` decides
        APPROVED vs PENDING. Omitting it told the owner such an account would hold their titles for
        review while it in fact sent them straight to Radarr."""
        [u] = self._users({"id": 1, "displayName": "mod", "permissions": 16 | 32})
        assert u["auto_approve_movies"] and u["auto_approve_tv"]

    def test_an_account_of_unknown_type_counts_as_a_person_and_is_hidden(self):
        """The picker offers only NON-people. Defaulting an unreadable `userType` to "not a person"
        would put every real account on the server back in the dropdown, and take the paragraph
        explaining their absence away with them."""
        rows = self._users(
            {"id": 1, "displayName": "no type at all", "permissions": 32},
            {"id": 2, "displayName": "odd type", "permissions": 32, "userType": 9},
            {"id": 3, "displayName": "local", "permissions": 32, "userType": 2},
        )
        assert [u["is_plex_user"] for u in rows] == [True, True, False]

    def test_a_blocklist_row_naming_its_own_type_does_not_block_the_other_one(self):
        """TMDB's movie and tv id spaces overlap. Reading the type only from the nested `media`
        object sent a row shaped {tmdbId, mediaType, title} down the both-types fallback — so
        blocklisting a FILM also held back the unrelated series sharing that id."""
        rows = {
            "pageInfo": {"pages": 1, "results": 1},
            "results": [{"id": 1, "tmdbId": 438631, "mediaType": "movie", "title": "a film"}],
        }
        with respx.mock:
            respx.get(f"{BASE}/blocklist").mock(return_value=httpx.Response(200, json=rows))
            assert _client().blocklisted() == {TitleKey(438631, MediaType.MOVIE)}

    def test_a_server_that_caps_take_is_reported_rather_than_believed(self):
        """A capped page looks exactly like the end of the list — every row usable, nothing missing
        as far as anything downstream can tell — while `pageInfo` in the same payload says
        otherwise. 100 rows of 26,941, silently, was the failure."""
        page = {
            "pageInfo": {"pages": 27, "pageSize": 1000, "results": 3},
            "results": [{"mediaType": "movie", "tmdbId": 1, "status": 5}],
        }
        empty = {"pageInfo": {"pages": 27, "pageSize": 1000, "results": 3}, "results": []}
        with captured_messages() as lines, respx.mock:
            # One capped page, then nothing — while pageInfo in the same payload says 3.
            respx.get(f"{BASE}/media").mock(
                side_effect=[httpx.Response(200, json=page), httpx.Response(200, json=empty)]
            )
            state = _client().media_state()
        assert len(state) == 1
        assert any("of the 3 rows" in line for line in lines)

    def test_a_page_shorter_than_the_page_size_is_not_the_end_when_pageinfo_disagrees(self):
        """The bug in one line: the walk returned on a short batch BEFORE consulting pageInfo."""
        first = {
            "pageInfo": {"pages": 2, "results": 2},
            "results": [{"mediaType": "movie", "tmdbId": 1, "status": 5}],
        }
        second = {
            "pageInfo": {"pages": 2, "results": 2},
            "results": [{"mediaType": "movie", "tmdbId": 2, "status": 5}],
        }
        with respx.mock:
            respx.get(f"{BASE}/media").mock(
                side_effect=[httpx.Response(200, json=first), httpx.Response(200, json=second)]
            )
            state = _client().media_state()
        assert state == {TitleKey(1, MediaType.MOVIE): "downloaded", TitleKey(2, MediaType.MOVIE): "downloaded"}


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text())


class TestRequestReads:
    def test_requests_walks_the_list_with_filter_all(self):
        page = _fixture("overseerr_requests_page.json")
        with respx.mock:
            route = respx.get(f"{BASE}/request").mock(return_value=httpx.Response(200, json=page))
            got = _client().requests()
        assert len(got) == page["pageInfo"]["results"] == 7
        assert route.calls[0].request.url.params["filter"] == "all"
        assert route.calls[0].request.url.params["sort"] == "added"
        assert got[0]["requestedBy"]["plexId"] == page["results"][0]["requestedBy"]["plexId"]

    def test_user_identities_reads_created_at_and_plex_id(self):
        users = _fixture("overseerr_users_page.json")
        with respx.mock:
            respx.get(f"{BASE}/user").mock(return_value=httpx.Response(200, json=users))
            got = _client().user_identities()
        first = users["results"][0]
        assert got[first["id"]] == {"created_at": first["createdAt"], "plex_id": first["plexId"]}
        assert {uid: v["plex_id"] for uid, v in got.items()} == {u["id"]: u["plexId"] for u in users["results"]}
        assert any(v["plex_id"] is None for v in got.values())  # the local (non-Plex) account

    def test_arr_settings_returns_both_lists_with_tag_requests(self):
        st = _fixture("overseerr_arr_settings.json")
        with respx.mock:
            respx.get(f"{BASE}/settings/radarr").mock(return_value=httpx.Response(200, json=st["radarr"]))
            respx.get(f"{BASE}/settings/sonarr").mock(return_value=httpx.Response(200, json=st["sonarr"]))
            got = _client().arr_settings()
        assert [s["tagRequests"] for s in got["radarr"]] == [True]
        assert [s["tagRequests"] for s in got["sonarr"]] == [True]

    def test_media_dates_keys_by_media_type_and_tmdb_id(self):
        page = _fixture("overseerr_media_page.json")
        with respx.mock:
            respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json=page))
            got = _client().media_dates()
        row = page["results"][0]
        assert got[TitleKey(row["tmdbId"], MediaType.MOVIE)]["mediaAddedAt"] == row.get("mediaAddedAt")
        assert set(got[TitleKey(row["tmdbId"], MediaType.MOVIE)]) == {
            "mediaAddedAt",
            "lastSeasonChange",
            "tvdbId",
            "status",
            "status4k",
        }
        # Seerr's own word for a show is "tv"; the key is the same TitleKey a requested title has.
        show = next(r for r in page["results"] if r["mediaType"] == "tv")
        assert got[TitleKey(show["tmdbId"], MediaType.SHOW)]["mediaAddedAt"] == show.get("mediaAddedAt")

    def test_a_request_read_failure_raises_seerr_error(self):
        with respx.mock:
            respx.get(f"{BASE}/request").mock(return_value=httpx.Response(500, text="boom"))
            with pytest.raises(SeerrError):
                _client().requests()


class TestPartialReads:
    """The two reads that can take a row DOWN (`requests`, `user_identities`) refuse a partial page.

    `media_state`, `media_dates` and `blocklisted` keep tolerating one — they only ever hold a request
    back or leave a date blank — so `test_a_server_that_caps_take_is_reported_rather_than_believed`
    still stands for them.
    """

    @staticmethod
    def _short(path: str, promised: int = 3) -> list[httpx.Response]:
        page = {"pageInfo": {"pages": 1, "results": promised}, "results": [{"id": 1, "plexId": 100}]}
        empty = {"pageInfo": {"pages": 1, "results": promised}, "results": []}
        return [httpx.Response(200, json=page), httpx.Response(200, json=empty)]

    def test_partial_read_is_a_seerr_error(self):
        """So `collect_requests`' existing `except` catches it and flips `complete`."""
        assert issubclass(PartialRead, SeerrError)

    def test_requests_raises_when_page_info_promises_more_than_arrived(self):
        with respx.mock:
            respx.get(f"{BASE}/request").mock(side_effect=self._short("/request"))
            with pytest.raises(PartialRead, match="1 of the 3"):
                _client().requests()

    def test_user_identities_raises_when_page_info_promises_more_than_arrived(self):
        with respx.mock:
            respx.get(f"{BASE}/user").mock(side_effect=self._short("/user"))
            with pytest.raises(PartialRead):
                _client().user_identities()

    def test_requests_raises_when_the_page_cap_trips(self):
        client = _client()
        client._PAGE_SIZE, client._MAX_PAGES = 1, 2
        full = {"pageInfo": {"pages": 99}, "results": [{"id": 1}]}  # no `results` count, a full page each time
        with respx.mock:
            respx.get(f"{BASE}/request").mock(return_value=httpx.Response(200, json=full))
            with pytest.raises(PartialRead, match="2-page"):
                client.requests()

    def test_a_complete_walk_is_untouched(self):
        page = _fixture("overseerr_requests_page.json")
        with respx.mock:
            respx.get(f"{BASE}/request").mock(return_value=httpx.Response(200, json=page))
            assert len(_client().requests()) == page["pageInfo"]["results"]

    def test_media_dates_still_tolerates_a_short_page(self):
        with respx.mock:
            respx.get(f"{BASE}/media").mock(
                side_effect=[
                    httpx.Response(
                        200,
                        json={
                            "pageInfo": {"pages": 1, "results": 3},
                            "results": [{"mediaType": "movie", "tmdbId": 1, "mediaAddedAt": "2026-01-01T00:00:00Z"}],
                        },
                    ),
                    httpx.Response(200, json={"pageInfo": {"pages": 1, "results": 3}, "results": []}),
                ]
            )
            assert list(_client().media_dates()) == [TitleKey(1, MediaType.MOVIE)]


class TestMalformedPages:
    """The two reads that can take a row DOWN refuse a 200 that is not a ``{results: [objects]}`` page.

    Coerced to an empty batch, ``{}``, ``null`` or a proxy's string read as "nobody asked for anything"
    (or "nobody is linked"), which a complete ledger turns into row removals. The message names the
    endpoint and the JSON type, never the body or the key.
    """

    READS = (
        pytest.param("/request", "requests", id="requests"),
        pytest.param("/user", "user_identities", id="user_identities"),
    )

    @pytest.mark.parametrize("path,method", READS)
    @pytest.mark.parametrize(
        "body,shape",
        [
            pytest.param(b'{"message": "CANARY"}', "an object whose results are null", id="object-without-results"),
            pytest.param(b"null", "null", id="null"),
            pytest.param(b'"CANARY"', "a string", id="string"),
            pytest.param(b"[]", "a list", id="bare-list"),
            pytest.param(
                b'{"pageInfo": {"results": 1}, "results": ["CANARY"]}',
                "an object whose results are a list holding a string",
                id="results-holding-a-string",
            ),
        ],
    )
    def test_a_malformed_200_is_a_seerr_error_naming_the_endpoint_and_shape(self, path, method, body, shape):
        target = SeerrTarget(url="http://overseerr.test", api_key="SEERR-KEY-CANARY")
        with respx.mock:
            respx.get(f"{BASE}{path}").mock(return_value=httpx.Response(200, content=body))
            with pytest.raises(SeerrError) as raised:
                getattr(SeerrClient(target), method)()
        message = str(raised.value)
        assert f"Overseerr GET {path} answered with {shape}" in message
        assert "CANARY" not in message and "overseerr.test" not in message

    @pytest.mark.parametrize("path,method", READS)
    def test_a_genuinely_empty_page_is_a_complete_empty_read(self, path, method):
        empty = {"pageInfo": {"pages": 0, "results": 0}, "results": []}
        with respx.mock:
            respx.get(f"{BASE}{path}").mock(return_value=httpx.Response(200, json=empty))
            assert getattr(_client(), method)() in ([], {})

    def test_the_lenient_reads_still_tolerate_a_malformed_page(self):
        """`media_dates` only ever leaves a date blank, so it keeps failing open."""
        with respx.mock:
            respx.get(f"{BASE}/media").mock(return_value=httpx.Response(200, json={"message": "x"}))
            assert _client().media_dates() == {}


class TestRecentlyCompleted:
    SINCE = datetime(2026, 9, 10, tzinfo=UTC)

    def test_recently_completed_sends_filter_and_sort(self):
        page = _fixture("overseerr_requests_page.json")
        with respx.mock:
            route = respx.get(f"{BASE}/request").mock(return_value=httpx.Response(200, json=page))
            _client().recently_completed(self.SINCE)
        params = route.calls[0].request.url.params
        assert params["filter"] == "completed"
        assert params["sort"] == "modified"

    def test_recently_completed_stops_at_since(self):
        page = _fixture("overseerr_requests_page.json")
        first = {**page, "results": page["results"][:4]}
        second = {**page, "results": page["results"][4:]}
        client = _client()
        client._PAGE_SIZE = 4  # a full first page, so only `since` can end the walk
        with respx.mock:
            route = respx.get(f"{BASE}/request").mock(
                side_effect=[httpx.Response(200, json=first), httpx.Response(200, json=second)]
            )
            got = client.recently_completed(self.SINCE)
        assert route.call_count == 1
        assert [r["id"] for r in got] == [753, 752, 751]

    def test_a_row_with_no_date_is_not_called_recent(self):
        rows = [{"id": 2, "updatedAt": "2026-09-11T00:00:00.000Z"}, {"id": 1}]
        page = {"pageInfo": {"results": 2}, "results": rows}
        with respx.mock:
            respx.get(f"{BASE}/request").mock(return_value=httpx.Response(200, json=page))
            assert [r["id"] for r in _client().recently_completed(self.SINCE)] == [2]

    def test_recently_completed_stops_at_the_page_cap_and_says_so(self):
        client = _client()
        client._PAGE_SIZE, client._RECENT_MAX_PAGES = 1, 2
        full = {"pageInfo": {"pages": 99}, "results": [{"id": 1, "updatedAt": "2026-09-11T00:00:00.000Z"}]}
        with captured_messages() as lines, respx.mock:
            route = respx.get(f"{BASE}/request").mock(return_value=httpx.Response(200, json=full))
            got = client.recently_completed(self.SINCE)
        assert route.call_count == 2 and len(got) == 2
        assert any("2-page safety cap" in line for line in lines)

    def test_recently_completed_rejects_malformed_page(self):
        with respx.mock:
            respx.get(f"{BASE}/request").mock(return_value=httpx.Response(200, json={"message": "nope"}))
            with pytest.raises(SeerrError):
                _client().recently_completed(self.SINCE)

    def test_a_server_that_caps_take_is_still_walked_to_the_end(self):
        page = _fixture("overseerr_requests_page.json")
        rows = page["results"][:3]
        info = {"pageInfo": {"results": len(rows)}}
        with respx.mock:
            route = respx.get(f"{BASE}/request").mock(
                side_effect=[
                    httpx.Response(200, json={**info, "results": rows[:2]}),
                    httpx.Response(200, json={**info, "results": rows[2:]}),
                ]
            )
            got = _client().recently_completed(self.SINCE)
        assert [r["id"] for r in got] == [r["id"] for r in rows]
        assert [c.request.url.params["skip"] for c in route.calls] == ["0", "2"]


class TestAReplyThatDoesNotConfirmTheRequest:
    """A 2xx is not proof: only a reply carrying the new request's id is. Anything else is the uncertain
    `error` outcome, never `requested`, which would block the title from ever being asked for again."""

    def _file(self, reply: httpx.Response) -> str:
        with respx.mock:
            respx.get(f"{BASE}/media").mock(
                return_value=httpx.Response(200, json={"pageInfo": {"pages": 1}, "results": []})
            )
            respx.post(f"{BASE}/request").mock(return_value=reply)
            with pytest.raises(SeerrError) as raised:
                _client().request_title(603, MediaType.MOVIE, dry_run=False)
        return str(raised.value)

    def test_a_proxy_page_answering_200_is_not_a_filed_request(self):
        assert "non-JSON body" in self._file(httpx.Response(200, text="<html>sign in</html>"))

    def test_a_reply_without_a_request_id_carries_the_apps_own_message(self):
        message = self._file(httpx.Response(202, json={"message": "No seasons available to request"}))
        assert "No seasons available to request" in message


class TestAFailedBlocklistReadIsSaid:
    """Failing open is deliberate. Doing it without a word, when the app has the feature, is not."""

    def _warnings(self, status: int) -> list[str]:
        with captured_messages() as lines, respx.mock:
            respx.get(f"{BASE}/blocklist").mock(return_value=httpx.Response(status))
            respx.get(f"{BASE}/blacklist").mock(return_value=httpx.Response(status))
            assert _client().blocklisted() == set()
        return lines

    def test_a_missing_permission_is_warned_about_by_name(self):
        (line,) = self._warnings(403)
        assert "View Blocklist" in line

    def test_the_client_keeps_the_failure_for_the_run_to_report(self):
        client = _client()
        with respx.mock:
            respx.get(f"{BASE}/blocklist").mock(return_value=httpx.Response(403))
            respx.get(f"{BASE}/blacklist").mock(return_value=httpx.Response(403))
            client.blocklisted()

        assert client.blocklist_error is not None
        assert "View Blocklist" in client.blocklist_error

    def test_a_build_with_no_blocklist_stays_quiet(self):
        assert self._warnings(404) == []


def test_a_server_address_that_is_not_a_url_reads_as_unreachable():
    client = SeerrClient(SeerrTarget(url="http://overseerr.test:78x8", api_key="ok"))

    with pytest.raises(SeerrError, match="Overseerr unreachable"):
        client.ping()
