"""The "Stop these emails" link: its signed token, what pressing it does, and the page it opens.

The token names a person and nothing else, and never expires: a link in an old email must still work.
"""

from __future__ import annotations

from typing import Literal

from itsdangerous import BadData, URLSafeSerializer
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.datastructures import State

from shortlist.server.db.models import Event, User
from shortlist.server.services.audit import add_audit

_SALT = "shortlist-email-stop"
_STOPPED = "email.stopped"


def _serializer(secret: str) -> URLSafeSerializer:
    return URLSafeSerializer(secret, salt=_SALT)


def stop_url(state: State, public_url: str, user_id: int) -> str:
    """The link for one person, under the address the owner gave for this Shortlist."""
    return f"{public_url.rstrip('/')}/api/email/stop?t={_serializer(state.session_secret).dumps(user_id)}"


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
        user_id = _serializer(state.session_secret).loads(token)
    except BadData:
        return False
    with state.sessions() as session:
        if change:
            session.execute(text("BEGIN IMMEDIATE"))
        user = session.get(User, user_id)
        if user is None or user.removed_at is not None:
            return False
        if change and user.email_picks is not False:
            user.email_picks = False
            add_audit(session, _STOPPED, "info", user_id=user.id, slug=user.slug)
            session.commit()
    return True


def stopped_themselves(session: Session) -> set[int]:
    """The people who have pressed their link, whatever the owner chose since."""
    rows = session.query(Event.message["user_id"].as_integer()).filter(Event.scope == _STOPPED)
    return {user_id for (user_id,) in rows if user_id is not None}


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
        "ask": "<p>These are the emails about films and shows your Plex server doesn't have.</p>"
        '<form method="post"><button type="submit">Stop the emails</button></form>',
        "done": "<p>Done. You won't get these emails any more.</p><p>The server owner can turn them on again.</p>",
        "bad": "<p>This link doesn't work. Reply to the email and ask instead.</p>",
    }[kind]
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Email from Shortlist</title>'
        f"<style>{_STYLE}</style></head><body><main>{body}</main></body></html>"
    )
