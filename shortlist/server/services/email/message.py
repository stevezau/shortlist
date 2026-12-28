"""The words and markup of the picks email: titles ready to watch, titles to request, or both.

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
#: How many titles of one kind an email may hold; 0 leaves that kind out.
COUNTS = (0, 1, 2, 3, 5, 8)
_POSTERS = "https://image.tmdb.org/t/p/w154"
#: A long link or word breaks, or it makes the whole email wider than a phone. `word-break` is for the mail apps
#: that do not read `overflow-wrap:anywhere`.
_WRAP = "overflow-wrap:anywhere;word-break:break-word"
_KIND_WORDS = {"movie": ("film", "films"), "show": ("show", "shows")}
_NUMBERS = ("None", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight")
_AMBER = "background:#f5b722;color:#1a1a1e"
_DARK = "background:#2b2b31;color:#ffffff"
#: A phone shows a title's `phone_url` instead of its `url`. A mail app that reads no `<style>` shows `url`.
_PHONE_STYLE = (
    "<style>@media (max-width:480px){.computer{display:none!important}.phone{display:inline-block!important}}</style>"
)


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
    #: Where the button goes on a phone, when that is not `url`.
    phone_url: str = ""
    #: The title in the library, 0 for one no library holds.
    rating_key: int = 0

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
    #: The opening lines, one paragraph per line. How to ask for a title is here, or in `ask_text` when there are
    #: titles ready to watch too.
    intro: str
    button: str
    #: The link beside the button.
    more: str
    footer: str
    #: The owner's own message, one paragraph per line; "" is none.
    note: str = ""
    #: The button of a title that is ready to watch.
    watch_button: str = "Watch on Plex"
    #: The two parts' headings and lines, "" in an email with one part.
    ready_heading: str = ""
    ready_text: str = ""
    ask_heading: str = ""
    ask_text: str = ""


def watch_url(media: str, slug: str) -> str:
    """The title's public Plex page. On a phone it opens the Plex app; in a browser it never shows a server's copy."""
    return f"https://watch.plex.tv/{'movie' if media == 'movie' else 'show'}/{slug}"


def play_url(machine_id: str, rating_key: int) -> str:
    """The title on this Plex server, in Plex Web."""
    return f"https://app.plex.tv/desktop/#!/server/{machine_id}/details?key=%2Flibrary%2Fmetadata%2F{rating_key}"


def request_url(base: str, media: str, tmdb_id: int) -> str:
    """The title's page in Overseerr, Jellyseerr or Seerr."""
    return f"{base}/{'movie' if media == 'movie' else 'tv'}/{tmdb_id}"


def _line(value: str) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())


def _paragraphs(value: str) -> str:
    return "\n".join(filter(None, (_line(line) for line in value.splitlines())))


def _number(count: int) -> str:
    return _NUMBERS[count] if count < len(_NUMBERS) else str(count)


def subject_for(titles: Sequence[MailTitle], *, ready: bool = False) -> str:
    """``ready``: some of them can be watched now."""
    might = "might like" if ready else "might want"
    if len(titles) == 1:
        return f"A {_KIND_WORDS[titles[0].media][0]} you {might}"
    kinds = {t.media for t in titles}
    noun = _KIND_WORDS[kinds.pop()][1] if len(kinds) == 1 else "films and shows"
    return f"{len(titles)} {noun} you {might}"


def standard_intro(server_name: str, mode: str, *, overseerr: bool = False, with_ready: bool = False) -> str:
    """How to ask for a title and what happens then, one paragraph per line, for one title or several.

    It promises a try, never a title: a Watchlist can be hidden, a limit or a filter can hold a request, and nothing
    may be found.

    Args:
        server_name: What the Plex server calls itself, or "".
        mode: ``requests.watchlist_mode``, which says what adding a title to a Watchlist does.
        overseerr: The button opens Overseerr, which has its own approvals.
        with_ready: Other titles in the email are ready to watch, so its opening line already says who picked these.
    """
    server = _line(server_name)
    approved = "If it's approved, it'll show up in Plex when it's ready."
    if overseerr:
        # Overseerr and Seerr both open their home page after a sign-in, not the title that was asked for
        # (src/components/Login/index.tsx pushes "/").
        ask = (
            "Tap Request it, then Request on the page that opens. If it asks you to sign in, use your Plex account, "
            f"then come back and tap Request it again. {approved}"
        )
    elif mode in ("send_all", "send_suggested"):
        ask = (
            f"Tap Open in Plex, then Add to Watchlist. {server or 'Your Plex server'} will try to get it, and it'll "
            "show up in Plex when it's ready."
        )
    else:
        ask = f"Tap Open in Plex, then Add to Watchlist. That asks {server or 'the owner'} for it. {approved}"
    return ask if with_ready else f"Picked for you, and not on {server or 'your Plex server'} yet.\n{ask}"


def _opening(server_name: str, ready: int, ask: int) -> str:
    """The first line of an email that has titles ready to watch."""
    server = _line(server_name) or "your Plex server"
    if not ask:
        return f"Picked for you, and ready to play on {server}."
    are = "is" if ready == 1 else "are"
    return (
        f"Picked for you. {_number(ready)} {are} ready to play on {server}, and {_number(ask).lower()} you can request."
    )


def words_for(
    name: str,
    server_name: str,
    mode: str,
    titles: Sequence[MailTitle],
    *,
    ready: Sequence[MailTitle] = (),
    overseerr: bool = False,
    subject: str = "",
    note: str = "",
    intro: str = "",
    stop_link: bool = False,
) -> Words:
    """The words around ``titles``, which the server lacks, and ``ready``, which it has.

    ``mode`` is ``requests.watchlist_mode``: what happens when they add one. ``overseerr``: they ask there instead.
    ``subject``, ``note`` and ``intro`` are the owner's own, "" for none. ``stop_link``: the footer is a link.
    """
    both = bool(ready and titles)
    ask = _paragraphs(intro) or standard_intro(server_name, mode, overseerr=overseerr, with_ready=both)
    every = [*ready, *titles]
    parts = (
        {
            "ready_heading": "Ready to watch",
            "ready_text": "Press play any time.",
            "ask_heading": "Request this one" if len(titles) == 1 else "Request these",
            "ask_text": ask,
        }
        if both
        else {}
    )
    return Words(
        subject=_line(subject) or subject_for(every, ready=bool(ready)),
        note=_paragraphs(note),
        heading=f"{_line(name)}, want {'this one' if len(every) == 1 else 'any of these'}?",
        intro=_opening(server_name, len(ready), len(titles)) if ready else ask,
        button="Request it" if overseerr else "Open in Plex",
        more="More on IMDb",
        footer="Stop these emails" if stop_link else "To stop these emails, reply and ask.",
        **parts,
    )


def _text_titles(titles: Sequence[MailTitle], button: str, more: str) -> list[str]:
    parts = []
    for title in titles:
        parts += [title.heading, *filter(None, [title.kind, title.reason]), f"{button}: {title.url}"]
        parts += [f"{more}: {title.imdb_url}", ""] if title.imdb_url else [""]
    return parts


def _text(words: Words, titles: Sequence[MailTitle], ready: Sequence[MailTitle], stop_url: str) -> str:
    parts = [words.heading, ""]
    for line in [*words.note.splitlines(), *words.intro.splitlines()]:
        parts += [line, ""]
    for heading, text, part, button in (
        (words.ready_heading, words.ready_text, ready, words.watch_button),
        (words.ask_heading, words.ask_text, titles, words.button),
    ):
        if heading:
            parts += [heading.upper(), ""]
            for line in text.splitlines():
                parts += [line, ""]
        parts += _text_titles(part, button, words.more)
    footer = f"{words.footer}: {stop_url}" if stop_url else words.footer
    return "\n".join([*parts, footer, ""])


def _html_button(title: MailTitle, words: str, colour: str) -> str:
    e = html.escape
    look = (
        f"{colour};font-weight:600;font-size:15px;text-decoration:none;padding:10px 16px;border-radius:8px;"
        "margin-right:14px"
    )
    if not title.phone_url:
        return f'<a href="{e(title.url)}" style="display:inline-block;{look}">{e(words)}</a>'
    # `mso-hide` is for Outlook, which shows a link that is only `display:none`.
    return (
        f'<a class="computer" href="{e(title.url)}" style="display:inline-block;{look}">{e(words)}</a>'
        f'<a class="phone" href="{e(title.phone_url)}" style="display:none;mso-hide:all;{look}">{e(words)}</a>'
    )


def _html_titles(titles: Sequence[MailTitle], button: str, more_words: str, colour: str) -> str:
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
            f'padding:10px 0">{e(more_words)}</a>'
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
            f"{_html_button(title, button, colour)}{more}</td></tr>"
        )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
        f"{''.join(rows)}</table>"
    )


def _html_lines(text: str, colour: str) -> str:
    return "".join(
        f'<p style="font-size:15px;line-height:1.5;margin:0 0 16px;color:{colour};{_WRAP}">{html.escape(line)}</p>'
        for line in text.splitlines()
    )


def _html_heading(text: str) -> str:
    return f'<h2 style="font-size:18px;margin:0 0 6px;color:#1a1a1e">{html.escape(text)}</h2>'


def _html_parts(words: Words, titles: Sequence[MailTitle], ready: Sequence[MailTitle]) -> str:
    watch = _html_titles(ready, words.watch_button, words.more, _AMBER)
    if not words.ask_heading:
        return watch if ready else _html_titles(titles, words.button, words.more, _AMBER)
    ask = _html_titles(titles, words.button, words.more, _DARK)
    return (
        f"{_html_heading(words.ready_heading)}{_html_lines(words.ready_text, '#55555c')}{watch}"
        '<div style="background:#f4f4f6;border-radius:12px;padding:20px 20px 4px;margin:8px 0 24px">'
        f"{_html_heading(words.ask_heading)}{_html_lines(words.ask_text, '#55555c')}{ask}</div>"
    )


def _html(words: Words, titles: Sequence[MailTitle], ready: Sequence[MailTitle], stop_url: str) -> str:
    e = html.escape
    footer = e(words.footer)
    if stop_url:
        footer = f'<a href="{e(stop_url)}" style="color:#55555c">{footer}</a>'
    style = _PHONE_STYLE if any(title.phone_url for title in ready) else ""
    return (
        '<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
        f"<title>{e(words.subject)}</title>{style}</head>"
        '<body style="margin:0;padding:16px;background:#f1f1f3;font-family:Arial,Helvetica,sans-serif">'
        '<div style="max-width:560px;margin:0 auto;background:#ffffff;border-radius:14px;padding:28px">'
        f'<h1 style="font-size:22px;margin:0 0 16px;color:#1a1a1e;{_WRAP}">{e(words.heading)}</h1>'
        f"{_html_lines(words.note, '#1a1a1e')}{_html_lines(words.intro, '#55555c')}"
        f"{_html_parts(words, titles, ready)}"
        '<p style="font-size:14px;margin:0;padding-top:14px;border-top:1px solid #e2e2e6;color:#55555c">'
        f"{footer}</p></div></body></html>"
    )


def build_message(
    words: Words,
    titles: Sequence[MailTitle],
    *,
    ready: Sequence[MailTitle] = (),
    to: str,
    from_name: str,
    from_address: str,
    stop_url: str = "",
) -> EmailMessage:
    """One message with a plain-text part and an HTML part. ``to`` and ``from_address`` are single addresses.

    ``titles`` and ``ready`` are the ones ``words`` was made for. ``stop_url`` is this person's own link that stops
    the emails, "" when there is none.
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
    message.set_content(_text(words, titles, ready, stop_url))
    message.add_alternative(_html(words, titles, ready, stop_url), subtype="html")
    return message
