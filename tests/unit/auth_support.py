"""A bare request with a session cookie, for the auth gate and rate limit tests."""

from __future__ import annotations

from types import SimpleNamespace

from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer

SECRET = "test-secret"


def _request(
    method: str = "GET",
    *,
    account_id: int | None = None,
    owner: int | None = None,
    holds_secrets: bool = False,
    csrf: bool = True,
    bearer: str | None = None,
    valid_token: str | None = None,
):
    headers = {CSRF_HEADER: "1"} if csrf else {}
    if bearer is not None:
        headers["authorization"] = f"Bearer {bearer}"
    cookies = {}
    if account_id is not None:
        cookies[SESSION_COOKIE] = session_serializer(SECRET).dumps({"account_id": account_id, "username": "u"})
    return SimpleNamespace(
        method=method,
        headers=headers,
        cookies=cookies,
        app=SimpleNamespace(
            state=SimpleNamespace(
                session_secret=SECRET,
                owner_account_id=lambda: owner,
                holds_secrets=lambda: holds_secrets or owner is not None,
                # Mirrors main.py: only the one live token verifies.
                verify_api_token=lambda t: valid_token is not None and t == valid_token,
            )
        ),
    )
