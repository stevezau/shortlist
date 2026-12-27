"""The words and markup of the missing-picks email.

Every value that is not written here (names, titles, reasons) is escaped in the HTML, and no header value can
carry a new line.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

_POSTER_PATH = re.compile(r"/[\w.-]+")
_POSTERS = "https://image.tmdb.org/t/p/w154"
_KIND_WORDS = {"movie": ("film", "films"), "show": ("show", "shows")}


@dataclass(frozen=True)
class MailTitle:
    title: str
    year: int | None
    media: str  # movie | show
    reason: str
    poster_path: str = ""
    url: str = ""

    @property
    def heading(self) -> str:
        return f"{self.title} ({self.year})" if self.year else self.title

    @property
    def poster_url(self) -> str:
        return f"{_POSTERS}{self.poster_path}" if _POSTER_PATH.fullmatch(self.poster_path) else ""


@dataclass(frozen=True)
class Words:
    subject: str
    heading: str
    intro: str
    button: str
    footer: str


def watch_url(media: str, slug: str) -> str:
    return f"https://watch.plex.tv/{'movie' if media == 'movie' else 'show'}/{slug}"


def _line(value: str) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def subject_for(titles: Sequence[MailTitle]) -> str:
    if len(titles) == 1:
        return f"A {_KIND_WORDS[titles[0].media][0]} you might want"
    kinds = {t.media for t in titles}
    noun = _KIND_WORDS[kinds.pop()][1] if len(kinds) == 1 else "films and shows"
    return f"{len(titles)} {noun} you might want"


def words_for(name: str, server_name: str, mode: str, titles: Sequence[MailTitle]) -> Words:
    """``mode`` is ``requests.watchlist_mode``: what happens when they add one."""
    server = _line(server_name) or "your Plex server"
    one = len(titles) == 1
    happens = f"goes to {server} as a request" if mode == "wait" else "is requested for you"
    return Words(
        subject=subject_for(titles),
        heading=f"{_line(name)}, want {'this one' if one else 'any of these'}?",
        intro=(
            f"{_line(server_name) or 'Your Plex server'} doesn't have {'it' if one else 'these'} yet. "
            f"Open {'it' if one else 'one'} and add it to your Plex Watchlist, and it {happens}."
        ),
        button="Open in Plex",
        footer="To stop these emails, reply and ask.",
    )


def _text(words: Words, titles: Sequence[MailTitle]) -> str:
    parts = [words.heading, "", words.intro, ""]
    for title in titles:
        parts += [title.heading, title.reason, f"{words.button}: {title.url}", ""]
    return "\n".join([*parts, words.footer, ""])


def _html(words: Words, titles: Sequence[MailTitle]) -> str:
    e = html.escape
    rows = []
    for title in titles:
        poster = (
            f'<img src="{e(title.poster_url)}" alt="" width="64" height="96" style="display:block;border-radius:6px">'
            if title.poster_url
            else '<div style="width:64px;height:96px;border-radius:6px;background:#d8d8de"></div>'
        )
        rows.append(
            '<tr><td width="80" valign="top" style="padding:16px 0;border-top:1px solid #e2e2e6">'
            f"{poster}</td>"
            '<td valign="top" style="padding:16px 0;border-top:1px solid #e2e2e6">'
            f'<div style="font-size:17px;font-weight:600;color:#1a1a1e">{e(title.heading)}</div>'
            f'<div style="font-size:15px;line-height:1.5;color:#55555c;margin:6px 0 10px">{e(title.reason)}</div>'
            f'<a href="{e(title.url)}" style="display:inline-block;background:#f5b722;color:#1a1a1e;'
            'font-weight:600;font-size:15px;text-decoration:none;padding:10px 16px;border-radius:8px">'
            f"{e(words.button)}</a></td></tr>"
        )
    return (
        '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f"<title>{e(words.subject)}</title></head>"
        '<body style="margin:0;padding:16px;background:#f1f1f3;font-family:Arial,Helvetica,sans-serif">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;border-radius:14px;padding:28px">'
        f'<h1 style="font-size:22px;margin:0 0 16px;color:#1a1a1e">{e(words.heading)}</h1>'
        f'<p style="font-size:15px;line-height:1.5;margin:0 0 16px;color:#55555c">{e(words.intro)}</p>'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
        f"{''.join(rows)}</table>"
        '<p style="font-size:14px;margin:0;padding-top:14px;border-top:1px solid #e2e2e6;color:#55555c">'
        f"{e(words.footer)}</p></div></body></html>"
    )


def build_message(
    words: Words, titles: Sequence[MailTitle], *, to: str, from_name: str, from_address: str
) -> EmailMessage:
    """One message with a plain-text part and an HTML part. ``to`` and ``from_address`` are single addresses."""
    message = EmailMessage()
    message["Subject"] = _line(words.subject)
    message["From"] = formataddr((_line(from_name), from_address))
    message["To"] = to
    message["Date"] = formatdate(localtime=True)
    # The sender's domain, not this machine's name, which `make_msgid` would otherwise put in the header.
    message["Message-ID"] = make_msgid(domain=from_address.rsplit("@", 1)[-1])
    message["List-Unsubscribe"] = f"<mailto:{from_address}?subject=Stop>"
    message.set_content(_text(words, titles))
    message.add_alternative(_html(words, titles), subtype="html")
    return message
