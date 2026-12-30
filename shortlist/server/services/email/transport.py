"""The SMTP connection. No error here ever carries an address, a password, a token or the server's own words.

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


#: The most addresses one person's email goes to, and what is put between them when they are kept.
MAX_ADDRESSES = 5
_BETWEEN = "; "


def split_addresses(value: str) -> list[str]:
    """What an owner typed as one person's addresses, apart: separated by ``;`` or ``,``, without the empty parts
    and without an address a second time, whatever its capitals. Nothing here says a part is an address."""
    parts: dict[str, str] = {}
    for part in re.split(r"[;,]", value):
        if part.strip():
            parts.setdefault(part.strip().casefold(), part.strip())
    return list(parts.values())


def joined_addresses(value: str) -> str | None:
    """``value`` as it is kept: its addresses with ``; `` between them. None unless there are one to five, each
    one plain address (`is_mail_address`), in no more characters than one address may have."""
    parts = split_addresses(value)
    kept = _BETWEEN.join(parts)
    if not 0 < len(parts) <= MAX_ADDRESSES or len(kept) > 254 or not all(map(is_mail_address, parts)):
        return None
    return kept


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


class NoSignIn(ServerUnreachable):
    """The server takes mail without a user name and password, and offers no way to give them."""


class NotSent(MailError):
    """The server refused this one message, so it certainly did not go."""


@dataclass(frozen=True)
class MailServer:
    host: str
    port: int
    security: str
    username: str = ""
    password: str = field(default="", repr=False)
    #: What to say when it refuses the sign-in.
    refused: str = "The mail server refused the user name or password."
    #: An OAuth access token to sign in with in place of the password.
    access_token: str = field(default="", repr=False)


class Connection:
    """A signed-in session."""

    def __init__(self, smtp: smtplib.SMTP) -> None:
        self._smtp = smtp

    def is_alive(self) -> bool:
        """Asked before anything is recorded for the next person, so a dropped connection costs nobody their turn."""
        try:
            return self._smtp.noop()[0] == 250
        except Exception:
            return False

    def send(self, message: EmailMessage) -> bool:
        """Hand one message over.

        Returns:
            Whether the server took it but refused one or more of its addresses.

        Raises:
            NotSent: the server refused every recipient, or this message.
            ServerUnreachable: the sender was refused, so none can go. Nothing was sent.
            MailError: the connection broke, so it is not known whether this message went.
        """
        try:
            # With several addresses the message goes if the server takes any of them, and it names the rest.
            refused = self._smtp.send_message(message)
            if refused:
                logger.warning("email: a message went, without {} of its addresses the server refused", len(refused))
            return bool(refused)
        except smtplib.SMTPSenderRefused:
            raise ServerUnreachable("The mail server refused the address the email comes from.") from None
        except (
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPDataError,
            smtplib.SMTPNotSupportedError,
            ValueError,
        ) as e:
            logger.warning("email: a message was refused ({})", _kind(e))
            raise NotSent("The mail server refused the message.") from None
        except Exception as e:
            logger.warning("email: the connection broke while sending ({})", _kind(e))
            raise MailError("The connection to the mail server broke while sending.") from None

    def close(self) -> None:
        try:
            self._smtp.quit()
        except Exception:
            self._smtp.close()


def connect(server: MailServer) -> Connection:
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
        if server.access_token:
            _sign_in_with_token(smtp, server)
        elif server.username:
            _sign_in_with_password(smtp, server)
        return Connection(smtp)
    except Exception as e:
        if smtp is not None:
            Connection(smtp).close()
        logger.warning("email: the mail server could not be used ({})", _kind(e))
        failed = NoSignIn if isinstance(e, smtplib.SMTPNotSupportedError) and server.username else ServerUnreachable
        raise failed(_sentence(e, server)) from None


def _sign_in_with_password(smtp: smtplib.SMTP, server: MailServer) -> None:
    """`login`, keeping a refusal that the server follows by hanging up.

    `login` tries each way to sign in that the server offers. Gmail, Yahoo and AOL close the connection after refusing
    the first, so the second fails with a dropped connection and the refusal is lost.
    """
    refusals: list[smtplib.SMTPAuthenticationError] = []
    auth = smtp.auth

    def noting_refusals(*args, **kwargs):
        try:
            return auth(*args, **kwargs)
        except smtplib.SMTPAuthenticationError as e:
            refusals.append(e)
            raise

    smtp.auth = noting_refusals  # type: ignore[method-assign]
    try:
        smtp.login(server.username, server.password)
    except smtplib.SMTPServerDisconnected:
        if refusals:
            raise refusals[-1] from None
        raise


def _sign_in_with_token(smtp: smtplib.SMTP, server: MailServer) -> None:
    """XOAUTH2: https://learn.microsoft.com/exchange/client-developer/legacy-protocols/how-to-authenticate-an-imap-pop-smtp-application-by-using-oauth"""

    def answer(challenge: bytes | None = None) -> str:
        # A refusal arrives first as a challenge, and the real error only follows an empty answer to it.
        return "" if challenge else f"user={server.username}\x01auth=Bearer {server.access_token}\x01\x01"

    smtp.ehlo_or_helo_if_needed()  # `auth`, unlike `login`, does not greet the server again after STARTTLS
    smtp.auth("XOAUTH2", answer)


def _kind(error: Exception) -> str:
    code = getattr(error, "smtp_code", None)
    return f"{type(error).__name__} {code}" if code else type(error).__name__


def _sentence(error: Exception, server: MailServer) -> str:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return server.refused
    if isinstance(error, ssl.SSLCertVerificationError):
        return (
            "Shortlist doesn't trust the mail server's certificate. "
            "Check the server's name, or give it a certificate from a public authority."
        )
    if isinstance(error, ssl.SSLError):
        return "Couldn't make an encrypted connection to the mail server. Check the port and the encryption."
    if isinstance(error, smtplib.SMTPNotSupportedError):
        return "The mail server doesn't offer what was asked of it. Check the encryption and the user name."
    if isinstance(error, UnicodeError):
        return "The user name and password can only use plain letters, numbers and symbols."
    if isinstance(error, TimeoutError):
        return "The mail server didn't answer in time. Check its name and port."
    return "Couldn't connect to the mail server. Check its name, port and encryption."
