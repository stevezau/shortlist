"""The "Stop these emails" link: its signed token, what pressing it does, and the page it opens.

The token names a Plex account and nothing else, and never expires: a link in an old email must still work, also
after starting over with a new database.
"""

from __future__ import annotations

from typing import Literal

from itsdangerous import BadData, URLSafeSerializer
from sqlalchemy import text
from starlette.datastructures import State

from shortlist.server.db.models import User, utcnow
from shortlist.server.services.audit import add_audit

_SALT = "shortlist-email-stop"
#: Where the link points. The access log leaves out its query, because the token never expires.
STOP_PATH = "/api/email/stop"


def _serializer(secret: str) -> URLSafeSerializer:
    return URLSafeSerializer(secret, salt=_SALT)


def stop_url(state: State, public_url: str, account_id: int) -> str:
    """The link for one person, under the address the owner gave for this Shortlist."""
    return f"{public_url.rstrip('/')}{STOP_PATH}?t={_serializer(state.session_secret).dumps(account_id)}"


def stop_emails(state: State, token: str, *, change: bool) -> bool:
    """Whether the link names someone, and with ``change`` switch their email off.

    Args:
        state: The app's state.
        token: The ``t`` of the link.
        change: False only looks, because mail scanners open links.

    Returns:
        False for a bad token and for a person who is unknown or removed.
    """
    try:
        account_id = _serializer(state.session_secret).loads(token)
    except BadData:
        return False
    with state.sessions() as session:
        if change:
            session.execute(text("BEGIN IMMEDIATE"))
        user = session.query(User).filter_by(plex_account_id=account_id).one_or_none()
        if user is None or user.removed_at is not None:
            return False
        # Kept even when the owner had already switched them off, so the owner knows before switching them on again.
        if change and (user.email_picks is not False or user.email_stopped_at is None):
            user.email_picks = False
            user.email_stopped_at = utcnow()
            add_audit(session, "email.stopped", "info", user_id=user.id, slug=user.slug)
            session.commit()
    return True


_STYLE = (
    ":root{color-scheme:light dark}"
    "body{margin:0;padding:24px 16px;font:16px/1.5 Arial,Helvetica,sans-serif;background:#f1f1f3;color:#1a1a1e}"
    "main{max-width:420px;margin:0 auto;padding:28px;border-radius:14px;background:#fff;text-align:center}"
    "p{margin:0 0 16px}p:last-child{margin:0}"
    "button{font:inherit;font-weight:600;min-height:44px;padding:10px 20px;border:0;border-radius:8px;"
    "background:#f5b722;color:#1a1a1e;cursor:pointer}"
    "@media (prefers-color-scheme:dark){body{background:#111114;color:#ececf0}main{background:#1d1d22}}"
)


def page(kind: Literal["ask", "done", "bad"]) -> str:
    """The whole page. Its form has no action, so it posts to the link it was opened with, behind any base path."""
    body = {
        "ask": "<p>Stop the emails about films and shows that aren't on the Plex server yet?</p>"
        '<form method="post"><button type="submit">Stop the emails</button></form>',
        "done": "<p>Done. You won't get these emails any more.</p><p>The server owner can turn them on again.</p>",
        "bad": "<p>This link doesn't work. Reply to the email and ask instead.</p>",
    }[kind]
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Email from Shortlist</title>'
        f"<style>{_STYLE}</style></head><body><main>{body}</main></body></html>"
    )
