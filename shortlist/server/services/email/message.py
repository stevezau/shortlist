"""The words and markup of the missing-picks email.

Every value that is not written here (names, titles, reasons) is escaped in the HTML, and no header value can
carry a new line.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence
from dataclasses import dataclass
from email import policy
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

_POSTER_PATH = re.compile(r"/[\w.-]+")
_IMDB_ID = re.compile(r"tt\d+")
#: Genres shown under a title.
_GENRES = 2
#: Longest subject, and longest message or way to ask, the owner may write.
MAX_SUBJECT_CHARS = 150
MAX_NOTE_CHARS = 600
_POSTERS = "https://image.tmdb.org/t/p/w154"
#: A long link or word breaks, or it makes the whole email wider than a phone. `word-break` is for the mail apps
#: that do not read `overflow-wrap:anywhere`.
_WRAP = "overflow-wrap:anywhere;word-break:break-word"
_KIND_WORDS = {"movie": ("film", "films"), "show": ("show", "shows")}


class _KeepLinkWhole(policy.EmailPolicy):
    """Writes `List-Unsubscribe` on one line: past 78 characters it becomes an encoded word, no link to a mail app."""

    def fold(self, name: str, value: str) -> str:
        return self._for(name).fold(name, value)

    def fold_binary(self, name: str, value: str) -> bytes:
        return self._for(name).fold_binary(name, value)

    def _for(self, name: str) -> policy.EmailPolicy:
        # 998 is the longest line a message may carry.
        length = 998 if name == "List-Unsubscribe" else self.max_line_length
        return policy.default.clone(
            linesep=self.linesep, utf8=self.utf8, cte_type=self.cte_type, max_line_length=length
        )


@dataclass(frozen=True)
class MailTitle:
    title: str
    year: int | None
    media: str  # movie | show
    reason: str
    poster_path: str = ""
    url: str = ""
    genres: tuple[str, ...] = ()
    imdb_id: str = ""

    @property
    def heading(self) -> str:
        return f"{self.title} ({self.year})" if self.year else self.title

    @property
    def poster_url(self) -> str:
        return f"{_POSTERS}{self.poster_path}" if _POSTER_PATH.fullmatch(self.poster_path) else ""

    @property
    def kind(self) -> str:
        return ", ".join(self.genres[:_GENRES])

    @property
    def imdb_url(self) -> str:
        return f"https://www.imdb.com/title/{self.imdb_id}/" if _IMDB_ID.fullmatch(self.imdb_id) else ""


@dataclass(frozen=True)
class Words:
    subject: str
    heading: str
    #: How to ask for a title, one paragraph per line.
    intro: str
    button: str
    #: The link beside the button.
    more: str
    footer: str
    #: The owner's own message, one paragraph per line; "" is none.
    note: str = ""


def watch_url(media: str, slug: str) -> str:
    return f"https://watch.plex.tv/{'movie' if media == 'movie' else 'show'}/{slug}"


def _line(value: str) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def _paragraphs(value: str) -> str:
    return "\n".join(filter(None, (_line(line) for line in value.splitlines())))


def subject_for(titles: Sequence[MailTitle]) -> str:
    if len(titles) == 1:
        return f"A {_KIND_WORDS[titles[0].media][0]} you might want"
    kinds = {t.media for t in titles}
    noun = _KIND_WORDS[kinds.pop()][1] if len(kinds) == 1 else "films and shows"
    return f"{len(titles)} {noun} you might want"


def standard_intro(server_name: str, mode: str) -> str:
    """How to ask for a title and what happens then, one paragraph per line, for one title or several.

    It promises a try, never a title: a Watchlist can be hidden, a limit or a filter can hold a request, and nothing
    may be found.
    """
    server = _line(server_name)
    if mode in ("send_all", "send_suggested"):
        happens = f"{server or 'Your Plex server'} will try to get it, and it'll show up in Plex when it's ready."
    else:
        happens = f"That asks {server or 'the owner'} for it. If it's approved, it'll show up in Plex when it's ready."
    return (
        f"Picked for you, and not on {server or 'your Plex server'} yet.\n"
        f"Tap Open in Plex, then Add to Watchlist. {happens}"
    )


def words_for(
    name: str,
    server_name: str,
    mode: str,
    titles: Sequence[MailTitle],
    *,
    subject: str = "",
    note: str = "",
    intro: str = "",
    stop_link: bool = False,
) -> Words:
    """``mode`` is ``requests.watchlist_mode``: what happens when they add one.

    ``subject``, ``note`` and ``intro`` are the owner's own, "" for none. ``stop_link``: the footer is a link.
    """
    one = len(titles) == 1
    return Words(
        subject=_line(subject) or subject_for(titles),
        note=_paragraphs(note),
        heading=f"{_line(name)}, want {'this one' if one else 'any of these'}?",
        intro=_paragraphs(intro) or standard_intro(server_name, mode),
        button="Open in Plex",
        more="More on IMDb",
        footer="Stop these emails" if stop_link else "To stop these emails, reply and ask.",
    )


def _text(words: Words, titles: Sequence[MailTitle], stop_url: str) -> str:
    parts = [words.heading, ""]
    for line in [*words.note.splitlines(), *words.intro.splitlines()]:
        parts += [line, ""]
    for title in titles:
        parts += [title.heading, *filter(None, [title.kind]), title.reason, f"{words.button}: {title.url}"]
        parts += [f"{words.more}: {title.imdb_url}", ""] if title.imdb_url else [""]
    footer = f"{words.footer}: {stop_url}" if stop_url else words.footer
    return "\n".join([*parts, footer, ""])


def _html(words: Words, titles: Sequence[MailTitle], stop_url: str) -> str:
    e = html.escape
    rows = []
    for title in titles:
        poster = (
            f'<img src="{e(title.poster_url)}" alt="" width="64" height="96" style="display:block;border-radius:6px">'
            if title.poster_url
            else '<div style="width:64px;height:96px;border-radius:6px;background:#d8d8de"></div>'
        )
        kind = (
            f'<div style="font-size:14px;color:#55555c;margin:3px 0 0;{_WRAP}">{e(title.kind)}</div>'
            if title.kind
            else ""
        )
        more = (
            f'<a href="{e(title.imdb_url)}" style="display:inline-block;color:#55555c;font-size:15px;'
            f'padding:10px 0">{e(words.more)}</a>'
            if title.imdb_url
            else ""
        )
        rows.append(
            '<tr><td width="80" valign="top" style="padding:16px 0;border-top:1px solid #e2e2e6">'
            f"{poster}</td>"
            '<td valign="top" style="padding:16px 0;border-top:1px solid #e2e2e6">'
            f'<div style="font-size:17px;font-weight:600;color:#1a1a1e;{_WRAP}">{e(title.heading)}</div>{kind}'
            '<div style="font-size:15px;line-height:1.5;color:#55555c;margin:6px 0 10px;'
            f'{_WRAP}">{e(title.reason)}</div>'
            f'<a href="{e(title.url)}" style="display:inline-block;background:#f5b722;color:#1a1a1e;'
            "font-weight:600;font-size:15px;text-decoration:none;padding:10px 16px;border-radius:8px;"
            'margin-right:14px">'
            f"{e(words.button)}</a>{more}</td></tr>"
        )
    note, intro = (
        "".join(
            f'<p style="font-size:15px;line-height:1.5;margin:0 0 16px;color:{colour};{_WRAP}">{e(line)}</p>'
            for line in text.splitlines()
        )
        for text, colour in ((words.note, "#1a1a1e"), (words.intro, "#55555c"))
    )
    footer = e(words.footer)
    if stop_url:
        footer = f'<a href="{e(stop_url)}" style="color:#55555c">{footer}</a>'
    return (
        '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f"<title>{e(words.subject)}</title></head>"
        '<body style="margin:0;padding:16px;background:#f1f1f3;font-family:Arial,Helvetica,sans-serif">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;border-radius:14px;padding:28px">'
        f'<h1 style="font-size:22px;margin:0 0 16px;color:#1a1a1e;{_WRAP}">{e(words.heading)}</h1>'
        f"{note}{intro}"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
        f"{''.join(rows)}</table>"
        '<p style="font-size:14px;margin:0;padding-top:14px;border-top:1px solid #e2e2e6;color:#55555c">'
        f"{footer}</p></div></body></html>"
    )


def build_message(
    words: Words, titles: Sequence[MailTitle], *, to: str, from_name: str, from_address: str, stop_url: str = ""
) -> EmailMessage:
    """One message with a plain-text part and an HTML part. ``to`` and ``from_address`` are single addresses.

    ``stop_url`` is this person's own link that stops the emails, "" when there is none.
    """
    message = EmailMessage(policy=_KeepLinkWhole())
    message["Subject"] = _line(words.subject)
    message["From"] = formataddr((_line(from_name), from_address))
    message["To"] = to
    message["Date"] = formatdate(localtime=True)
    # The sender's domain, not this machine's name, which `make_msgid` would otherwise put in the header.
    message["Message-ID"] = make_msgid(domain=from_address.rsplit("@", 1)[-1])
    unsubscribe = f"<mailto:{from_address}?subject=Stop>"
    message["List-Unsubscribe"] = f"<{stop_url}>, {unsubscribe}" if stop_url else unsubscribe
    # RFC 8058: one click posts to the link. It is only allowed for an https one.
    if stop_url.startswith("https://"):
        message["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    message.set_content(_text(words, titles, stop_url))
    message.add_alternative(_html(words, titles, stop_url), subtype="html")
    return message
