"""The SMTP connection. No error here ever carries an address, a password or the server's own words.

``smtplib``'s exceptions quote recipients and whatever the server replied, so they are turned into fixed
sentences and never chained.
"""

from __future__ import annotations

import ipaddress
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage

from loguru import logger

from shortlist.server.net_guard import BlockedUrl, check_url

MAIL_SECURITY = ("starttls", "tls", "none")
TIMEOUT_S = 30.0

_HOST = re.compile(r"[A-Za-z0-9._-]{1,253}")
_ADDRESS = re.compile(r"[^\s@<>(),;:\"\\\[\]]+@[A-Za-z0-9.-]+\.[A-Za-z0-9-]{2,}")


def is_mail_host(value: str) -> bool:
    value = value.strip()
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return bool(_HOST.fullmatch(value))
    return True


def is_mail_address(value: str) -> bool:
    """One plain address: no display name, no second recipient, nothing that could start a new header.

    ASCII only, because most mail servers take no other, and no encoded word (``=?``), which could unfold into
    a line break."""
    plain = value.isascii() and value.isprintable() and "=?" not in value
    return plain and len(value) <= 254 and bool(_ADDRESS.fullmatch(value))


def check_mail_host(host: str) -> None:
    """The guard other owner-typed hosts get (`net_guard`): private and loopback stay allowed.

    Raises:
        BlockedUrl: for a cloud metadata address, or something that is not a host.
    """
    if not is_mail_host(host):
        raise BlockedUrl("The mail server is not a valid server name.")
    check_url(f"http://[{host}]" if ":" in host else f"http://{host}", what="The mail server")


class MailError(RuntimeError):
    """A plain sentence about why mail could not go."""


class ServerUnreachable(MailError):
    """Nothing can be sent for now, so the pass stops."""


class NotSent(MailError):
    """The server refused this one message, so it certainly did not go."""


@dataclass(frozen=True)
class MailServer:
    host: str
    port: int
    security: str
    username: str = ""
    password: str = field(default="", repr=False)


def connect(server: MailServer) -> smtplib.SMTP:
    """A connected, signed-in session. STARTTLS and TLS verify the certificate and never fall back to plain.

    Raises:
        ServerUnreachable: with a sentence the owner can act on.
    """
    try:
        check_mail_host(server.host)
    except BlockedUrl as e:
        raise ServerUnreachable(str(e)) from None
    smtp: smtplib.SMTP | None = None
    try:
        if server.security == "tls":
            smtp = smtplib.SMTP_SSL(server.host, server.port, timeout=TIMEOUT_S, context=ssl.create_default_context())
        else:
            smtp = smtplib.SMTP(server.host, server.port, timeout=TIMEOUT_S)
        if server.security == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if server.username:
            smtp.login(server.username, server.password)
        return smtp
    except Exception as e:
        if smtp is not None:
            close(smtp)
        logger.warning("email: the mail server could not be used ({})", _kind(e))
        raise ServerUnreachable(_sentence(e)) from None


def _kind(error: Exception) -> str:
    code = getattr(error, "smtp_code", None)
    return f"{type(error).__name__} {code}" if code else type(error).__name__


def _sentence(error: Exception) -> str:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return "The mail server refused the user name or password."
    if isinstance(error, ssl.SSLError):
        return "Couldn't make an encrypted connection to the mail server. Check the port and the encryption."
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return "The mail server doesn't offer what was asked of it. Check the encryption and the user name."
    if isinstance(error, UnicodeError):
        return "The user name and password can only use plain letters, numbers and symbols."
    if isinstance(error, TimeoutError):
        return "The mail server didn't answer in time. Check its name and port."
    return "Couldn't connect to the mail server. Check its name, port and encryption."


def is_alive(smtp: smtplib.SMTP) -> bool:
    """Asked before anything is recorded for the next person, so a dropped connection costs nobody their turn."""
    try:
        return smtp.noop()[0] == 250
    except Exception:
        return False


def send(smtp: smtplib.SMTP, message: EmailMessage) -> None:
    """Hand one message over.

    Raises:
        NotSent: the server refused this recipient or this message.
        ServerUnreachable: the sender was refused, so none can go. Nothing was sent.
        MailError: the connection broke, so it is not known whether this message went.
    """
    try:
        smtp.send_message(message)
    except smtplib.SMTPSenderRefused:
        raise ServerUnreachable("The mail server refused the address the email comes from.") from None
    except (smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError, smtplib.SMTPNotSupportedError, ValueError) as e:
        logger.warning("email: a message was refused ({})", _kind(e))
        raise NotSent("The mail server refused the message.") from None
    except Exception as e:
        logger.warning("email: the connection broke while sending ({})", _kind(e))
        raise MailError("The connection to the mail server broke while sending.") from None


def close(smtp: smtplib.SMTP) -> None:
    try:
        smtp.quit()
    except Exception:
        smtp.close()
