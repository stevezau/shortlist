"""Signing in over a real socket: `patch_smtp`'s fakes stand in for smtplib, which is where this goes wrong."""

from __future__ import annotations

import socketserver
import threading
from collections.abc import Iterator

import pytest

from shortlist.server.services.email import transport


class _HangsUp(socketserver.StreamRequestHandler):
    """Answers as smtp.gmail.com, smtp.mail.yahoo.com and smtp.aol.com do: one refusal, then it closes."""

    refuses = True

    def handle(self) -> None:
        self.wfile.write(b"220 ready\r\n")
        while line := self.rfile.readline():
            if line.upper().startswith(b"EHLO"):
                self.wfile.write(b"250-here\r\n250 AUTH PLAIN LOGIN\r\n")
            elif line.upper().startswith(b"AUTH"):
                if self.refuses:
                    self.wfile.write(b"535 5.7.8 Username and Password not accepted\r\n")
                return


class _Drops(_HangsUp):
    refuses = False


@pytest.fixture
def connect(monkeypatch) -> Iterator:
    monkeypatch.setattr(transport, "check_mail_host", lambda host: None)
    servers = []

    def sign_in(handler: type) -> None:
        server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler)
        servers.append(server)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        transport.connect(
            transport.MailServer(
                host="127.0.0.1",
                port=server.server_address[1],
                security="none",
                username="alex",
                password="abcdabcdabcdabcd",
                refused="The app password was refused.",
            )
        )

    yield sign_in
    for server in servers:
        server.shutdown()
        server.server_close()


def test_a_server_that_hangs_up_after_refusing_is_still_a_refusal(connect):
    with pytest.raises(transport.ServerUnreachable, match=r"The app password was refused\."):
        connect(_HangsUp)


def test_a_line_that_drops_before_an_answer_is_not_called_a_refusal(connect):
    with pytest.raises(transport.ServerUnreachable, match=r"Couldn't connect to the mail server"):
        connect(_Drops)
