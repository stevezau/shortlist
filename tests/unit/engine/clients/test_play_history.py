"""`PlexClient.play_history` — the server's own play log, parsed from a recorded real response.

Shortlist read exactly one watch signal before this: `unwatched=0` per user, which is Plex's binary
watched flag with a single `lastViewedAt` per title. That cannot say WHEN someone watched something
(a rewatch overwrites the date) and it cannot see a partial play at all.

`tests/fixtures/pms_play_history.xml.txt` is a real `/status/sessions/history/all` response from
PMS 1.43.3.10793 (2026-08-23). Every assertion below is about a shape that server actually produced —
including the two it produces that are easy to design around and wrong: no `grandparentRatingKey`
attribute on episodes, and duplicate rows for one play.
"""

# ruff: noqa: F811 -- a test requests the imported fixture by name, which reads as a redefinition

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from shortlist.engine.clients.plex_pms import PlexClient
from tests.log_support import captured_messages
from tests.unit.engine.clients.play_history_support import FIXTURE, _response, client  # noqa: F401

SESSIONS = (Path(__file__).resolve().parents[3] / "fixtures" / "pms_active_sessions.xml.txt").read_text()


def _log_of(text: str):
    """A server holding exactly ``text``'s rows: the recording keeps the real log's totalSize, which is cut to
    what is replayed so the walk has an end."""
    root = ET.fromstring(text)
    root.set("totalSize", str(len(root)))
    return lambda *args, **kwargs: _response(ET.tostring(root, encoding="unicode"))


def _capped_server(total: int, cap: int):
    """A play log of ``total`` rows that answers at most ``cap`` of them a page, from the asked-for start."""

    def get(url, *, params, headers, timeout):
        start = int(headers["X-Plex-Container-Start"])
        rows = "".join(
            f'<Video historyKey="/h/{n}" ratingKey="{n + 1}" accountID="5" type="movie" '
            f'viewedAt="{1_700_000_000 - n}"/>'
            for n in range(start, min(total, start + cap))
        )
        return _response(f'<MediaContainer totalSize="{total}">{rows}</MediaContainer>')

    return get


class TestParsing:
    def test_a_movie_row_becomes_an_event_with_no_show_key(self, client):
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=_log_of(FIXTURE)):
            events = client.play_history()

        movie = next(e for e in events if e.rating_key == 456294)
        assert movie.plex_account_id == 1000001
        assert movie.media_type == "movie"
        assert movie.show_rating_key is None
        assert movie.viewed_at == datetime.fromtimestamp(1787395686, tz=UTC)

    def test_an_episode_carries_the_shows_key_dug_out_of_grandparentKey(self, client):
        """The whole reason `show_rating_key` exists. A history row has NO `grandparentRatingKey`
        attribute — only `grandparentKey="/library/metadata/592373"` — while a pick for a series
        stores the SHOW's rating key. Measured on 30 days of real history: 46 of 78 matches against
        our picks were reachable ONLY through this mapping, so parsing it wrong loses most of them
        silently."""
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=_log_of(FIXTURE)):
            events = client.play_history()

        episode = next(e for e in events if e.rating_key == 592386)
        assert episode.show_rating_key == 592373, "the show key must come out of grandparentKey's path"
        assert episode.media_type == "episode"

    def test_every_row_keeps_its_own_history_key_even_when_the_play_is_duplicated(self, client):
        """The log emits the same play more than once — these two rows are one play of one film, same
        account, same second, same device, differing only by `historyKey`. That id is what makes
        dedupe exact instead of a guess about how close together is 'the same watch'."""
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=_log_of(FIXTURE)):
            events = client.play_history()

        dupes = [e for e in events if e.rating_key == 618492]
        assert len(dupes) == 2
        assert {e.history_key for e in dupes} == {
            "/status/sessions/history/110516",
            "/status/sessions/history/110517",
        }
        assert len({e.viewed_at for e in dupes}) == 1, "same second — only the id separates them"


class TestRequestShape:
    def test_both_container_headers_are_sent(self, client):
        """`X-Plex-Container-Size` ALONE is ignored by this PMS: the server answers a request for 1000
        rows with the entire log — 101,604 rows, tens of MB. Sending Start as well is what makes it
        honour the page size. Live-probed 2026-08-23."""
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=_log_of(FIXTURE)) as get:
            client.play_history()

        headers = get.call_args.kwargs["headers"]
        assert headers["X-Plex-Container-Start"] == "0"
        assert headers["X-Plex-Container-Size"] == "1000"

    def test_since_is_sent_as_a_viewedAt_filter_not_a_sort(self, client):
        """`viewedAt>` IS honoured here, unlike `lastViewedAt>=` on the library read, which this PMS
        silently ignores (see `watched_titles`). Verified live: 101,604 rows unfiltered, 2,049 for 30
        days, 102 for 24 hours. Sending it as a sort instead would quietly re-read everything."""
        since = datetime(2026, 8, 22, 12, 0, tzinfo=UTC)
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=_log_of(FIXTURE)) as get:
            client.play_history(since=since)

        params = get.call_args.kwargs["params"]
        assert params["viewedAt>"] == int(since.timestamp())
        assert params["sort"] == "viewedAt:desc"

    def test_the_token_never_reaches_the_query_string(self, client):
        """Rule 9: tokens are never logged, and the PMS request logger keeps the path but drops params
        only because the token is in the HEADER. `includeToken=False` on the URL is what guarantees it."""
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=_log_of(FIXTURE)) as get:
            client.play_history()

        assert "X-Plex-Token" not in get.call_args.args[0]
        assert "X-Plex-Token" not in str(get.call_args.kwargs["params"])
        assert get.call_args.kwargs["headers"]["X-Plex-Token"] == "tok"


class TestPaging:
    def test_a_page_shorter_than_asked_is_not_the_end_while_the_total_is_not_reached(self, client):
        server = _capped_server(total=450, cap=200)
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=server) as get:
            events = client.play_history()

        assert [e.rating_key for e in events] == list(range(1, 451))
        assert [c.kwargs["headers"]["X-Plex-Container-Start"] for c in get.call_args_list] == ["0", "200", "400"]

    def test_a_short_page_with_no_total_does_not_end_the_read(self, client):
        capped = _capped_server(total=450, cap=200)

        def server(url, **kwargs):
            return _response(capped(url, **kwargs).text.replace(' totalSize="450"', ""))

        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=server) as get:
            events = client.play_history()

        assert [e.rating_key for e in events] == list(range(1, 451))
        assert get.call_count == 4, "only the empty page ends it"

    def test_the_walk_stops_once_the_limit_is_read(self, client):
        server = _capped_server(total=450, cap=100)
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=server) as get:
            events = client.play_history(limit=150)

        assert len(events) == 150
        assert get.call_count == 2

    @pytest.mark.parametrize(("limit", "warned"), [(150, True), (1000, False)])
    def test_a_walk_cut_at_the_limit_says_so(self, client, limit, warned):
        with (
            captured_messages() as messages,
            patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=_capped_server(450, cap=100)),
        ):
            client.play_history(limit=limit)

        assert any(f"limit of {limit} rows" in message for message in messages) is warned

    def test_limit_keeps_the_newest_events_not_the_oldest(self, client):
        """The read is newest-first, so truncation has to drop the far end. A caller that hits the
        limit on a first backfill wants this week, not 2020."""
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=_log_of(FIXTURE)):
            events = client.play_history(limit=2)

        assert len(events) == 2
        assert events[0].viewed_at > events[1].viewed_at

    def test_a_row_missing_its_account_is_dropped_rather_than_attributed_to_nobody(self, client):
        broken = FIXTURE.replace('accountID="1000001"', 'accountID=""')
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", side_effect=_log_of(broken)):
            events = client.play_history()

        assert all(e.plex_account_id for e in events)
        assert 456294 not in {e.rating_key for e in events}


class TestActiveSessions:
    """`/status/sessions`, against a sanitised capture of a real response.

    This read is what turns an anonymous position update off the websocket into "this person is 40%
    through this title" — the socket carries no user and no runtime. It was written from the XML shape
    and proved only against a hand-built mock until this fixture existed; recording the real response
    is what plex-safety rule 11 asks for, and it is the difference between "my mock agrees with me"
    and "the server does this".
    """

    def test_a_session_yields_the_account_the_runtime_and_the_position(self, client):
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", return_value=_response(SESSIONS)):
            sessions = client.active_sessions()

        movie = sessions["604"]
        assert movie["account_id"] == 502, "`<User id>` is the plex.tv account id, which joins to users"
        assert movie["duration_ms"] == 5_818_592, "the denominator for every percentage we report"
        assert movie["media_type"] == "movie"
        assert movie["show_rating_key"] is None
        assert movie["state"] == "paused"

    def test_an_episode_carries_its_shows_key_as_an_attribute_here(self, client):
        """Note the difference from the history log, which has NO `grandparentRatingKey` and forces
        the show key to be parsed out of a path. The two endpoints disagree, so the code has to."""
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", return_value=_response(SESSIONS)):
            sessions = client.active_sessions()

        assert sessions["605"]["show_rating_key"] == 590681
        assert sessions["605"]["rating_key"] == 654995

    def test_a_session_with_no_user_resolves_to_no_account_rather_than_raising(self, client):
        """The listener drops these rather than guessing. A session it cannot attribute is worse than
        no session — it would credit somebody's row for a play that was not theirs."""
        nobody = (
            '<MediaContainer size="1"><Video sessionKey="999" ratingKey="123456" type="movie" duration="5400000" '
            'viewOffset="60000"><Player state="playing" /></Video></MediaContainer>'
        )
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", return_value=_response(nobody)):
            sessions = client.active_sessions()

        assert sessions["999"]["account_id"] is None

    def test_the_token_goes_in_the_header_not_the_url(self, client):
        with patch("shortlist.engine.clients.plex_pms.http_retry.get", return_value=_response(SESSIONS)) as get:
            client.active_sessions()

        assert "X-Plex-Token" not in get.call_args.args[0]
        assert get.call_args.kwargs["headers"]["X-Plex-Token"] == "tok"


class TestNotificationSocketUrl:
    def test_the_socket_url_carries_no_token(self, client):
        """It is handed to a websocket library that puts URLs in log lines and exception messages, so
        a token in the query string reaches both — rule 9. The caller sends it as a header."""
        client._server.url = lambda path, includeToken=True: f"http://pms:32400{path}?X-Plex-Token=tok"

        url = client.notification_socket_url()

        assert url == "ws://pms:32400/:/websockets/notifications"  # even if plexapi appends the token
        assert "Token" not in url

    def test_https_becomes_wss(self, client):
        client._server.url = lambda path, includeToken=True: f"https://pms.example.com:32400{path}"

        assert client.notification_socket_url().startswith("wss://")


class TestAFuturePlayIsNotAPlay:
    def test_a_play_dated_in_the_future_is_dropped(self):
        """Issue #162: a `viewedAt` years ahead is not when anyone watched. Kept, it would count as
        "after" every delivery when crediting picks, and become a transferred row's true date."""
        import xml.etree.ElementTree as ET

        ahead = int(datetime.now(UTC).timestamp()) + 3750 * 86400
        el = ET.fromstring(f'<Video accountID="1" ratingKey="2" type="movie" viewedAt="{ahead}"/>')

        assert PlexClient._play_event(el) is None

    def test_future_plays_are_dropped_and_warned_once(self, client):

        now = int(datetime.now(UTC).timestamp())
        ahead = now + 3750 * 86400
        rows = (
            f'<Video accountID="1" ratingKey="2" type="movie" viewedAt="{ahead}"/>'
            f'<Video accountID="1" ratingKey="3" type="movie" viewedAt="{ahead + 5}"/>'
            f'<Video accountID="1" ratingKey="4" type="movie" viewedAt="{now - 60}"/>'
        )
        body = f'<MediaContainer size="3" totalSize="3">{rows}</MediaContainer>'
        with (
            captured_messages() as lines,
            patch("shortlist.engine.clients.plex_pms.http_retry.get", return_value=_response(body)),
        ):
            events = client.play_history()
            client.play_history()

        assert [e.rating_key for e in events] == [4]
        assert len(lines) == 1
        assert "2 watch date(s)" in lines[0]


class TestOneTitle:
    LOG = json.loads((Path(__file__).resolve().parents[3] / "fixtures" / "pms_trailer_clip_plays.json").read_text())

    def _server(self, rows: list[dict]):
        videos = "".join(f'<Video title="x" {" ".join(f'{k}="{v}"' for k, v in row.items())}/>' for row in rows)
        return MagicMock(return_value=_response(f'<MediaContainer totalSize="{len(rows)}">{videos}</MediaContainer>'))

    @pytest.mark.parametrize(
        ("recorded", "of", "library"),
        [
            (LOG["film_played_then_deleted"]["its_clip_after_one_play"], "clip", "1"),
            (LOG["show_clip_played_once"], "show", "2"),
        ],
        ids=["film", "show"],
    )
    def test_only_that_titles_plays_are_asked_for_and_returned(self, client, recorded, of, library):
        rating_key = int(recorded[of]["ratingKey"])
        other = {"historyKey": "/h/0", "ratingKey": "99", "type": "movie", "accountID": 1, "viewedAt": 1798317000}
        get = self._server([*recorded["log"], other])

        with patch("shortlist.engine.clients.plex_pms.http_retry.get", get):
            events = client.play_history(rating_key=rating_key)

        assert get.call_args.kwargs["params"]["metadataItemID"] == rating_key
        (play,) = events
        assert (play.plex_account_id, play.section_key) == (1, library)
        assert play.viewed_at.timestamp() == recorded[of]["lastViewedAt"]
