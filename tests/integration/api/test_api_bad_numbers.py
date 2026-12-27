"""Numbers no request should hold are the caller's mistake, never a 500."""

from __future__ import annotations


def test_a_body_with_nan_is_refused(client):
    response = client.post("/api/collections", content=b'{"size": NaN}', headers={"content-type": "application/json"})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][0] == "body"


def test_an_id_the_database_cannot_hold_is_refused(client):
    response = client.patch(f"/api/collections/{10**24}", json={"name": "a"})

    assert response.status_code == 422
    assert response.json() == {"detail": "That number is too large."}
