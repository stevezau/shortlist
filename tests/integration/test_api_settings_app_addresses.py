"""API contract tests: a Sonarr, Radarr or Overseerr address with a login, or with a ? or # part."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from shortlist.server.assistant.operation_models import AssistantRequestDispatch
from shortlist.server.settings_store import SettingsStore
from tests.integration.test_api_safety_and_writers import _requests_to, _wanted

pytestmark = pytest.mark.integration

_APP_URL_KEYS = ["requests.overseerr.url", "requests.radarr.url", "requests.sonarr.url"]


@pytest.mark.parametrize("key", _APP_URL_KEYS)
def test_a_query_or_fragment_is_refused_at_save(client: TestClient, key: str):
    for url in ("http://192.168.1.60:7878/?apikey=abc", "http://192.168.1.60:7878/#/movies"):
        r = client.put("/api/settings", json={"values": {key: url}})

        assert r.status_code == 422, r.text
        assert "? or #" in r.json()["detail"] and "abc" not in r.json()["detail"]


@pytest.mark.parametrize("key", _APP_URL_KEYS)
def test_an_address_with_a_login_is_saved(client: TestClient, key: str):
    r = client.put("/api/settings", json={"values": {key: "http://someone:secret@192.168.1.60:7878"}})

    assert r.status_code == 200, r.text


def test_a_bad_address_already_stored_does_not_block_saving_the_card(client: TestClient):
    with client.app.state.sessions() as session:
        SettingsStore(session, client.app.state.secrets).set("requests.radarr.url", "http://radarr/?x=1")
        session.commit()

    r = client.put("/api/settings", json={"values": {"requests.radarr.url": "http://radarr/?x=1", "row.size": 12}})

    assert r.status_code == 200, r.text


def test_an_address_with_a_login_sends_and_its_password_stays_out_of_the_record(client: TestClient, monkeypatch):
    monkeypatch.setenv("SHORTLIST_DRY_RUN", "0")
    fake = _requests_to(client, monkeypatch, "http://someone:secret@192.168.1.60:7878")
    row_id = _wanted(client)

    r = client.post("/api/requests/send", json={"ids": [row_id]})

    assert r.status_code == 200, r.text
    assert fake.movie_calls == [(10, False)]
    with client.app.state.sessions() as session:
        claim = session.query(AssistantRequestDispatch).one()
        assert claim.destination == "http://192.168.1.60:7878"
        assert "secret" not in str(claim.request_body)
