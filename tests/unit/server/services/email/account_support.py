"""A fake mail server for connecting an account: both kinds of SMTP, and both ways of signing in."""

from __future__ import annotations

import base64
import json
import smtplib

from shortlist.server.services.email import transport


class Server:
    """What the fake mail server saw, and how it should answer."""

    def __init__(self):
        self.password = "abcdefghijklmnop"
        self.token = "access-1"
        self.offers_sign_in = True
        self.opened: list[tuple[str, int, str]] = []
        self.logins: list[tuple[str, str]] = []
        self.answers: list[str] = []
        self.sent: list = []
        self.on_send = lambda message: None


def patch_smtp(monkeypatch, server: Server) -> Server:
    def kind(security: str):
        class _Smtp:
            def __init__(self, host, port, timeout=None, **kwargs):
                server.opened.append((host, port, security))

            def starttls(self, context=None):
                server.opened[-1] = (*server.opened[-1][:2], "starttls")

            def ehlo_or_helo_if_needed(self):
                pass

            def login(self, username, password):
                if not server.offers_sign_in:
                    raise smtplib.SMTPNotSupportedError("SMTP AUTH extension not supported by server.")
                server.logins.append((username, password))
                if password != server.password:
                    raise smtplib.SMTPAuthenticationError(535, f"no for {username} {password}".encode())

            def auth(self, mechanism, authobject):
                assert mechanism == "XOAUTH2"
                said = authobject()
                server.answers.append(said)
                if f"auth=Bearer {server.token}\x01" not in said:
                    server.answers.append(authobject(b'{"status":"401"}'))
                    raise smtplib.SMTPAuthenticationError(535, said.encode())

            def noop(self):
                return (250, b"ok")

            def send_message(self, message):
                server.on_send(message)
                server.sent.append(message)

            def quit(self):
                pass

            close = quit

        return _Smtp

    monkeypatch.setattr(transport.smtplib, "SMTP", kind("none"))
    monkeypatch.setattr(transport.smtplib, "SMTP_SSL", kind("tls"))
    # The real guard resolves the host name.
    monkeypatch.setattr(transport, "check_mail_host", lambda host: None)
    return server


def id_token(**claims) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"header.{body}.signature"
