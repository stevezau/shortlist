"""The Tautulli client.

``friendly_names`` goes through a (respx-mocked) HTTP round-trip rather than stubbing ``_cmd``, because
the bug it guards was in the unwrap layer itself: Tautulli's ``get_users`` returns the user list AS the
response ``data`` (``{"response": {"result": "success", "data": [ ...users... ]}}``), whereas
``get_history`` nests another ``{"data": [...]}`` under it. ``_cmd`` unwraps ``data`` once, so for
``get_users`` its return IS the list — an old ``_cmd(...).get("data")`` raised AttributeError, which
``sync_users`` swallowed, and every user fell back to their bare Plex username. A ``_cmd``-stub test
could never catch that; it mocked the wrong shape.
"""

import httpx
import pytest
import respx

from shortlist.engine.clients.tautulli import TautulliClient


def _get_users_response(users: list[dict]) -> httpx.Response:
    """The get_users envelope: the user list sits directly under response.data."""
    return httpx.Response(200, json={"response": {"result": "success", "message": None, "data": users}})


@respx.mock
def test_maps_account_id_to_friendly_name_from_a_list_shaped_data():
    """The list-shaped `data` must be walked directly — the regression was treating it like a dict."""
    respx.get("http://fake/api/v2").mock(
        return_value=_get_users_response(
            [
                {"user_id": "100", "username": "john", "friendly_name": "John"},  # capitalized
                {"user_id": "200", "username": "alice", "friendly_name": "Alice Smith"},  # different
                {"user_id": "300", "username": "bob", "friendly_name": "bob"},  # exact match, still kept
                {"user_id": "400", "username": "eve", "friendly_name": ""},  # empty → dropped
            ]
        )
    )

    names = TautulliClient("http://fake", "fakekey").friendly_names()

    assert names == {100: "John", 200: "Alice Smith", 300: "bob"}  # 400 dropped (empty)


@respx.mock
def test_drops_empty_and_whitespace_friendly_names():
    respx.get("http://fake/api/v2").mock(
        return_value=_get_users_response(
            [
                {"user_id": "100", "username": "john", "friendly_name": "   "},  # whitespace
                {"user_id": "200", "username": "alice", "friendly_name": None},  # None
            ]
        )
    )

    assert TautulliClient("http://fake", "fakekey").friendly_names() == {}


@respx.mock
def test_skips_rows_that_name_no_account():
    """`user_id` 0 is Tautulli's local user; the others are unusable."""
    respx.get("http://fake/api/v2").mock(
        return_value=_get_users_response(
            [
                {"user_id": 0, "friendly_name": "Local"},
                {"user_id": None, "friendly_name": "Nobody"},
                {"user_id": "not-a-number", "friendly_name": "Junk"},
                {"user_id": "100", "friendly_name": "John"},
            ]
        )
    )

    assert TautulliClient("http://fake", "fakekey").friendly_names() == {100: "John"}


class TestTautulliClient:
    @respx.mock
    def test_ping_success(self):
        route = respx.get("http://taut.test/api/v2").mock(
            return_value=httpx.Response(200, json={"response": {"result": "success", "data": {}}})
        )
        assert TautulliClient("http://taut.test", "key").ping() is True
        assert route.calls.last.request.url.params["cmd"] == "status"

    @respx.mock
    def test_api_failure_raises(self):
        respx.get("http://taut.test/api/v2").mock(
            return_value=httpx.Response(200, json={"response": {"result": "error", "message": "bad key"}})
        )
        with pytest.raises(RuntimeError, match="bad key"):
            TautulliClient("http://taut.test", "key").friendly_names()

    @respx.mock
    def test_api_key_never_appears_in_error_messages(self):
        respx.get("http://taut.test/api/v2").mock(return_value=httpx.Response(502))
        with pytest.raises(RuntimeError) as excinfo:
            TautulliClient("http://taut.test", "SUPERSECRETKEY").friendly_names()
        assert "SUPERSECRETKEY" not in str(excinfo.value)
        assert "502" in str(excinfo.value)
