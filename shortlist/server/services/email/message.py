"""The words and markup of the picks email: titles ready to watch, titles to request, or both.

Every value that is not written here (names, titles, reasons) is escaped in the HTML, and no header value can
carry a new line.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from email import policy
from email.header import Header
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid

from shortlist.engine.rows.placeholders import USER
from shortlist.server.services.email import formatting
from shortlist.server.services.email.about import about, brief_reason, reason_parts

_POSTER_PATH = re.compile(r"/[\w.-]+")
_IMDB_ID = re.compile(r"tt\d+")
#: Genres shown under a title.
_GENRES = 2
#: Longest subject, longest way to ask, and longest message or closing line the owner may write.
MAX_SUBJECT_CHARS = 150
MAX_NOTE_CHARS = 600
MAX_MESSAGE_CHARS = 1500
#: What the owner's subject, inbox line and headline can name beside `USER`: the first title in the email, all of
#: them, and the day and the month it is sent.
TITLE, TITLES, DATE, MONTH = "{title}", "{titles}", "{date}", "{month}"
#: How many titles of one kind an email may hold; 0 leaves that kind out.
COUNTS = (0, 1, 2, 3, 5, 8)
_POSTERS = "https://image.tmdb.org/t/p/w154"
#: A bigger one, for the poster of an email that says what each title is about: sharp at 112 wide on a screen with
#: twice the pixels.
_BIG_POSTERS = "https://image.tmdb.org/t/p/w342"
#: A long link or word breaks, or it makes the whole email wider than a phone. `word-break` is for the mail apps
#: that do not read `overflow-wrap:anywhere`.
_WRAP = "overflow-wrap:anywhere;word-break:break-word"
_KIND_WORDS = {"movie": ("film", "films"), "show": ("show", "shows")}
#: What is said over the titles ready to watch, unless the owner wrote their own.
STANDARD_READY_TEXT = "Press play any time."
_NUMBERS = ("None", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight")
_BUTTON_COLOR = re.compile(r"#[0-9a-f]{6}", re.IGNORECASE)
#: A phone's mail app that enlarges text it thinks too small does so unevenly: not inside a table. Said on the body
#: and on the card, because some mail apps keep only what is inside the body.
_NO_RESIZE = "-webkit-text-size-adjust:100%;text-size-adjust:100%"
#: How wide the card is, in CSS pixels.
_CARD_WIDTH = 560
#: A phone shows a title's `phone_url` instead of its `url`. A mail app that reads no `<style>` shows `url`.
_PHONE_STYLE = (
    "<style>@media (max-width:480px){.computer{display:none!important}.phone{display:inline-block!important}}</style>"
)
#: A phone shows the tiles of a table two across, the gap still only between them. A mail app that reads no
#: `<style>` shows as many as fit.
_TILE_CLASS = 'class="tile"'
_TILE_STYLE = (
    "<style>@media (max-width:480px){.tile{width:49%!important;margin-right:2%!important}"
    ".tile:nth-child(even){margin-right:0!important}}</style>"
)
#: The gap between two tiles, as a share of the row. The outer tiles reach the edges of the text.
_TILE_GAP = 2
#: A phone has less room around the text of every email, so two buttons the owner typed fit side by side. A mail
#: app that reads no `<style>` keeps the computer's.
_CARD_CLASS, _PANEL_CLASS, _HEAD_CLASS = 'class="card"', 'class="panel"', 'class="head"'
_ROOM_STYLE = (
    "<style>@media (max-width:480px){.card{padding:20px!important}.panel{padding:16px 16px 2px!important}}</style>"
)
#: An email that says what each title is about is set closer: smaller words and buttons, less room around them, a
#: bigger poster, and both of its parts in a panel. `_CLOSE_ROOM` is the card's padding on a computer and on a
#: phone, under a banner and without one, which sits right over the words.
_CLOSE_ROOM = {True: ("12px 24px 24px", "8px 16px 16px"), False: ("24px", "16px")}
_CLOSE_PANEL = "padding:18px 20px 4px"
_CLOSE_ROOM_STYLE = (
    "<style>@media (max-width:480px){{.card{{padding:{room}!important}}"
    ".panel{{padding:14px 14px 2px!important}}.head{{padding:10px 14px!important}}}}</style>"
)
#: Its poster, on a computer and on a phone. Beside a title on one line, two lines about it and a reason on one,
#: the button ends where the computer's poster does.
_CLOSE_POSTER, _CLOSE_PHONE_POSTER = (106, 159), (80, 120)
_POSTER_GAP = 14
#: On a phone only the title, its genres and the reason sit beside the poster: the line about it and the button go
#: below, at the full width. Those two are in the email twice, and `.computer` hides the first pair on a phone. A
#: mail app that reads no `<style>` shows the computer's layout and never the row below.
_POSTER_CLASS, _BESIDE_CLASS, _BELOW_CLASS = 'class="poster"', 'class="beside"', 'class="below"'
_HIDDEN = "display:none;mso-hide:all"
_POSTER_STYLE = (
    f"<style>@media (max-width:480px){{td.poster{{width:{_CLOSE_PHONE_POSTER[0] + _POSTER_GAP}px!important;"
    "padding-bottom:0!important}"
    f"img.poster,div.poster{{width:{_CLOSE_PHONE_POSTER[0]}px!important;height:{_CLOSE_PHONE_POSTER[1]}px!important}}"
    "td.beside{padding-bottom:0!important}tr.below{display:table-row!important}}</style>"
)
#: The text column of the card, which a picture alone on a line is told to Outlook to be as wide as.
_TEXT_WIDTH = 504


@dataclass(frozen=True)
class Palette:
    """The colours of one style. ``quiet`` is the button of a title to request in an email that has both parts."""

    page: str
    card: str
    heading: str
    text: str
    muted: str
    rule: str
    panel: str
    #: Where a poster would be, for a title that has none.
    blank: str
    button: str
    button_text: str
    quiet: str
    quiet_text: str
    #: The small label that says a title is a movie or a show.
    chip: str = ""
    chip_text: str = ""
    #: What a title is about: brighter than the reason under it.
    about: str = ""
    #: A rule and that label on a panel, where the card's own would not show.
    panel_rule: str = ""
    panel_chip: str = ""
    #: The strip across the top of a panel that holds its heading.
    panel_head: str = ""

    def rule_on(self, surface: str) -> str:
        """The colour of a rule drawn on ``surface``, the card or the panel."""
        return self.panel_rule if surface == self.panel else self.rule


LIGHT, DARK = "light", "dark"
STYLES = {
    LIGHT: Palette(
        page="#f1f1f3",
        card="#ffffff",
        heading="#1a1a1e",
        text="#1a1a1e",
        muted="#55555c",
        rule="#e2e2e6",
        panel="#f4f4f6",
        blank="#d8d8de",
        button="#f5b722",
        button_text="#1a1a1e",
        quiet="#2b2b31",
        quiet_text="#ffffff",
        chip="#e6e6ea",
        chip_text="#3a3a40",
        about="#33333a",
        panel_rule="#e2e2e6",
        panel_chip="#e6e6ea",
        panel_head="#e8e8ec",
    ),
    # The admin app's own surfaces and text (`web/src/index.css`), so the dark email looks like Shortlist.
    DARK: Palette(
        page="#0e0e11",
        card="#161618",
        heading="#f2f0ee",
        text="#f2f0ee",
        muted="#a8a59f",
        rule="#29292e",
        panel="#232328",
        blank="#3a3a40",
        button="#f5b722",
        button_text="#1a1a1e",
        quiet="#45454c",
        quiet_text="#ffffff",
        chip="#2c2c32",
        chip_text="#e6e3de",
        about="#d6d3ce",
        panel_rule="#35353c",
        panel_chip="#38383f",
        panel_head="#303036",
    ),
}


def _luminance(colour: str) -> float:
    """WCAG 2 relative luminance of ``#rrggbb``."""
    parts = (int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5))
    red, green, blue = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(one: str, other: str) -> float:
    """The WCAG 2 contrast ratio of two ``#rrggbb`` colours, from 1 to 21."""
    lighter, darker = sorted((_luminance(one), _luminance(other)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def readable(colour: str, on: str) -> str:
    """``colour``, made lighter or darker by as little as it takes to read as text on ``on`` (4.5 to 1)."""
    end = max("#000000", "#ffffff", key=lambda extreme: contrast(extreme, on))
    start, goal = ([int(value[i : i + 2], 16) for i in (1, 3, 5)] for value in (colour, end))
    for step in range(20):
        mixed = "#" + "".join(f"{round(a + (b - a) * step / 20):02x}" for a, b in zip(start, goal, strict=True))
        if contrast(mixed, on) >= 4.5:
            return mixed
    return end


@dataclass(frozen=True)
class MailImage:
    """The email's own image: a banner across the top, or a logo."""

    data: bytes
    #: ``png`` or ``jpeg``.
    subtype: str
    #: Its size in pixels.
    width: int
    height: int
    #: Changes when the image does, so a browser never shows the one before.
    version: str = ""


#: ``email.image_position``: across the top of the card, or a logo on one side or in the middle.
FULL = "full"
IMAGE_POSITIONS = (FULL, "left", "center", "right")
#: The most room a logo takes, in CSS pixels. A file with more pixels than that is sharper on a phone.
_LOGO_WIDTH, _LOGO_HEIGHT = 240, 80


def shown_size(image: MailImage, position: str) -> tuple[int, int]:
    """The width and height the image is shown at: a banner as wide as the card, a logo never bigger than its
    file or than a logo's room."""
    scale = _CARD_WIDTH / image.width
    if position != FULL:
        scale = min(_LOGO_WIDTH / image.width, _LOGO_HEIGHT / image.height, 1)
    return max(1, round(image.width * scale)), max(1, round(image.height * scale))


@dataclass(frozen=True)
class Design:
    """How the email looks: ``email.style``, ``email.button_color``, and its image and where that sits."""

    style: str = LIGHT
    #: ``#rrggbb``, or "" for the style's own.
    button_color: str = ""
    image: MailImage | None = None
    #: Where the same image is online, which the email then links to. "" puts the image inside the message.
    image_url: str = ""
    image_position: str = FULL
    #: ``email.request_button_color``: the button of a title to request, or "" for the style's own.
    request_button_color: str = ""

    @property
    def own_request_button(self) -> bool:
        return _BUTTON_COLOR.fullmatch(self.request_button_color) is not None

    @property
    def palette(self) -> Palette:
        palette = STYLES.get(self.style, STYLES[LIGHT])
        if _BUTTON_COLOR.fullmatch(self.button_color):
            colour = self.button_color.lower()
            palette = replace(palette, button=colour, button_text=_ink(colour))
        if self.own_request_button:
            colour = self.request_button_color.lower()
            palette = replace(palette, quiet=colour, quiet_text=_ink(colour))
        return palette


def _ink(colour: str) -> str:
    """Black or white, whichever reads better on ``colour``."""
    return max("#000000", "#ffffff", key=lambda text: contrast(colour, text))


class _MailPolicy(policy.EmailPolicy):
    """How two headers are written so that every mail app can read them.

    `List-Unsubscribe` stays on one line: past 78 characters it becomes an encoded word, no link to a mail app. A
    `Subject` with an emoji or an accent is encoded whole. Python encodes only that character, and where such a
    subject wraps, Samsung's Email app shows nothing but its last line.
    """

    def fold(self, name: str, value: str) -> str:
        if name == "Subject" and not value.isascii():
            return f"{name}: {Header(str(value), 'utf-8', header_name=name).encode(linesep=self.linesep)}{self.linesep}"
        return self._for(name).fold(name, value)

    def fold_binary(self, name: str, value: str) -> bytes:
        if name == "Subject" and not value.isascii():
            return self.fold(name, value).encode("ascii")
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
    #: What it is about, as the library or TMDB says it at length; "" when neither does.
    summary: str = ""
    #: The title they watched that led to this one, "" when only ``reason`` says it.
    watched: str = ""

    @property
    def heading(self) -> str:
        return f"{self.title} ({self.year})" if self.year else self.title

    @property
    def poster_url(self) -> str:
        return f"{_POSTERS}{self.poster_path}" if _POSTER_PATH.fullmatch(self.poster_path) else ""

    @property
    def big_poster_url(self) -> str:
        return f"{_BIG_POSTERS}{self.poster_path}" if _POSTER_PATH.fullmatch(self.poster_path) else ""

    @property
    def about(self) -> str:
        """A sentence or two of `summary`."""
        return about(self.summary)

    @property
    def kind(self) -> str:
        return ", ".join(self.genres[:_GENRES])

    @property
    def kind_label(self) -> str:
        return "Movie" if self.media == "movie" else "Show"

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
    #: The link beside the button, "" for none.
    more: str
    footer: str
    #: What an inbox shows after the subject, "" to let it show the start of the email.
    inbox_line: str = ""
    #: The owner's own message, one paragraph per line; "" is none.
    note: str = ""
    #: The owner's own last words, under the titles; "" is none.
    closing: str = ""
    #: Each title says whether it is a movie or a show.
    kind_labels: bool = False
    #: Each title says what it is about.
    descriptions: bool = False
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
    """The owner's words, a line as typed on each line. An empty line between two of them is kept: it is room."""
    return "\n".join(_line(line) for line in value.splitlines()).strip("\n")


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


def _names(titles: Sequence[MailTitle]) -> str:
    """The titles as one short phrase: "A", "A and B", "A, B and C", "A, B and 3 more"."""
    names = [title.title for title in titles]
    if len(names) > 3:
        names = [*names[:2], f"{len(names) - 2} more"]
    return " and ".join(filter(None, [", ".join(names[:-1]), *names[-1:]]))


def _filled(text: str, name: str, titles: Sequence[MailTitle], today: date | None) -> str:
    """The owner's one line with what it names in braces written out. A subject that changes with each email also
    keeps Gmail from joining two of them and hiding the end of the second."""
    known = {USER: name, TITLE: titles[0].title if titles else "", TITLES: _names(titles)}
    if today:
        known |= {DATE: f"{today:%b} {today.day}", MONTH: f"{today:%B}"}
    # In one pass, so a title or a name with braces in it is never filled in itself.
    return _line(re.sub("|".join(map(re.escape, known)), lambda found: known[found[0]], text))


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
    heading: str = "",
    closing: str = "",
    ready_text: str = "",
    imdb_links: bool = True,
    kind_labels: bool = False,
    descriptions: bool = False,
    standard_words: bool = True,
    stop_link: bool = False,
    today: date | None = None,
    inbox_line: str = "",
) -> Words:
    """The words around ``titles``, which the server lacks, and ``ready``, which it has.

    ``mode`` is ``requests.watchlist_mode``: what happens when they add one. ``overseerr``: they ask there instead.
    ``subject``, ``note``, ``intro``, ``heading`` and ``closing`` are the owner's own, "" for none. ``{user}`` in
    ``subject`` and ``heading`` is the person's name. ``ready_text`` is the owner's own words over the titles ready
    to watch, "" for the standard ones. ``imdb_links`` False leaves the link to IMDb out. ``kind_labels``
    labels each title a movie or a show, in an email that holds both. ``descriptions`` says what each title is
    about, where that is known. ``standard_words`` False writes nothing
    where the owner wrote nothing: no opening line, no way to ask and no line over the titles ready to watch.
    ``stop_link``: the footer is a link. ``today`` is the day it is sent. ``inbox_line`` is what an
    inbox shows after the subject, "" for the start of the email. It, ``subject`` and ``heading`` can also hold
    ``{title}``, ``{titles}``, ``{date}`` and ``{month}``.
    """
    both = bool(ready and titles)
    standard = standard_intro(server_name, mode, overseerr=overseerr, with_ready=both) if standard_words else ""
    ask = _paragraphs(intro) or standard
    every = [*ready, *titles]
    watch = _paragraphs(ready_text)
    opening = _opening(server_name, len(ready), len(titles)) if ready and standard_words else ""
    # With nothing to request there is no part of their own for the owner's words, so they follow the opening.
    if watch and ready and not titles:
        opening = f"{opening}\n{watch}".strip()
    parts = (
        {
            "ready_heading": "Ready to watch",
            "ready_text": watch or (STANDARD_READY_TEXT if standard_words else ""),
            "ask_heading": "Request this one" if len(titles) == 1 else "Request these",
            "ask_text": ask,
        }
        if both
        else {}
    )
    return Words(
        subject=_filled(subject, name, every, today) or subject_for(every, ready=bool(ready)),
        inbox_line=_filled(inbox_line, name, every, today),
        note=_paragraphs(note),
        closing=_paragraphs(closing),
        descriptions=descriptions,
        # In an email of only movies, or only shows, the label would say the same on every title.
        kind_labels=kind_labels and len({title.media for title in every}) > 1,
        heading=_filled(heading, name, every, today)
        or f"{_line(name)}, want {'this one' if len(every) == 1 else 'any of these'}?",
        intro=opening if ready else ask,
        button="Request it" if overseerr else "Open in Plex",
        more="More on IMDb" if imdb_links else "",
        footer="Stop these emails" if stop_link else "To stop these emails, reply and ask.",
        **parts,
    )


def _text_titles(
    titles: Sequence[MailTitle], button: str, more: str, labels: bool = False, descriptions: bool = False
) -> list[str]:
    parts = []
    for title in titles:
        kind = ", ".join(filter(None, [title.kind_label if labels else "", title.kind]))
        said = [kind, title.about, brief_reason(title.reason, title.watched)] if descriptions else [kind, title.reason]
        parts += [title.heading, *filter(None, said), f"{button}: {title.url}"]
        parts += [f"{more}: {title.imdb_url}", ""] if title.imdb_url and more else [""]
    return parts


def _text_picture(picture: formatting.Picture) -> str:
    return f"{picture.alt} ({formatting.text_address(picture.to)})" if picture.to else picture.alt


def _text_cell(cell: str) -> str:
    lines = []
    for typed in formatting.cell_lines(cell):
        line, _ = formatting.placed(typed)
        shown = formatting.pictures(line)
        lines.append(" ".join(map(_text_picture, shown)) if shown else formatting.inline_text(line))
    return " ".join(filter(None, lines))


def _text_lines(text: str) -> list[str]:
    """The owner's words for the plain-text part, with a blank line after each paragraph, list, box or table."""
    parts: list[str] = []
    for block in formatting.blocks(text):
        lines = [formatting.inline_text(line) for line in block.lines]
        if block.kind == formatting.SPACE:
            # On top of the empty line that already follows what came before.
            parts += lines
            continue
        if block.kind == formatting.LIST:
            lines = [f"- {line}" for line in lines]
        elif block.kind == formatting.BUTTONS:
            lines = [f"{formatting.inline_text(words)}: {formatting.text_address(to)}" for words, to in block.links]
        elif block.kind == formatting.PICTURES:
            lines = list(filter(None, map(_text_picture, block.pictures)))
        elif block.kind == formatting.TABLE:
            lines = [" | ".join(map(_text_cell, row)) for row in block.rows]
        parts += [*lines, ""] if lines or block.kind == formatting.DIVIDER else []
    return parts


def _text(words: Words, titles: Sequence[MailTitle], ready: Sequence[MailTitle], stop_url: str) -> str:
    parts = [
        *([words.inbox_line, ""] if words.inbox_line else []),
        words.heading,
        "",
        *_text_lines(words.note),
        *_text_lines(words.intro),
    ]
    for heading, text, part, button in (
        (words.ready_heading, words.ready_text, ready, words.watch_button),
        (words.ask_heading, words.ask_text, titles, words.button),
    ):
        if heading:
            parts += [heading.upper(), "", *_text_lines(text)]
        parts += _text_titles(part, button, words.more, words.kind_labels, words.descriptions)
    footer = f"{words.footer}: {stop_url}" if stop_url else words.footer
    return "\n".join([*parts, *_text_lines(words.closing), footer, ""])


_BUTTON_SIZE = "font-size:15px;text-decoration:none;padding:10px 16px"


def _html_button(title: MailTitle, words: str, colour: str, close: bool = False) -> str:
    """A title's button. ``close`` is the smaller one of an email set closer, 32 pixels high."""
    e = html.escape
    size = "font-size:14px;line-height:16px;text-decoration:none;padding:8px 14px" if close else _BUTTON_SIZE
    look = f"{colour};font-weight:600;{size};border-radius:8px;margin-right:14px"
    if not title.phone_url:
        return f'<a href="{e(title.url)}" style="display:inline-block;{look}">{e(words)}</a>'
    # `mso-hide` is for Outlook, which shows a link that is only `display:none`.
    return (
        f'<a class="computer" href="{e(title.url)}" style="display:inline-block;{look}">{e(words)}</a>'
        f'<a class="phone" href="{e(title.phone_url)}" style="display:none;mso-hide:all;{look}">{e(words)}</a>'
    )


@dataclass(frozen=True)
class _Page:
    """What every part of one email's HTML is drawn with."""

    palette: Palette
    poster_src: Callable[[MailTitle], str]
    #: Where "More on IMDb" goes for a title, "" for no link.
    imdb_href: Callable[[MailTitle], str]
    #: The owner chose a colour for the button of a title to request, so it has that colour in every email.
    own_request_button: bool = False
    #: ``Words.kind_labels`` and ``Words.descriptions``.
    kind_labels: bool = False
    descriptions: bool = False

    @property
    def button(self) -> str:
        return f"background:{self.palette.button};color:{self.palette.button_text}"

    @property
    def quiet(self) -> str:
        return f"background:{self.palette.quiet};color:{self.palette.quiet_text}"

    def request(self, both: bool) -> str:
        """The button of a title to request. Without a colour of its own it is the main button, or the quieter
        one in an email that also has titles ready to watch, so the two parts are easy to tell apart."""
        return self.quiet if both or self.own_request_button else self.button


def _html_reason(page: _Page, title: MailTitle) -> str:
    """Why a title is here. Under a line about the title it is the quieter of the two. In a row's own sentence the
    title they watched stands out, upright after words in italics."""
    e = html.escape
    c = page.palette
    if not page.descriptions:
        return (
            f'<div style="font-size:15px;line-height:1.5;color:{c.muted};margin:6px 0 10px;{_WRAP}">'
            f"{e(title.reason)}</div>"
        )
    words, watched = reason_parts(title.reason, title.watched)
    said = (
        f'<span style="font-style:italic">{e(words)}</span> '
        f'<span style="font-weight:600;color:{c.heading}">{e(watched)}</span>'
        if watched
        else e(words)
    )
    return f'<div style="font-size:13px;line-height:1.4;color:{c.muted};margin:6px 0 0;{_WRAP}">{said}</div>'


def _html_close_title(
    page: _Page, title: MailTitle, button: str, more_words: str, colour: str, on_panel: bool, first: bool
) -> str:
    """The rows of one title in an email that says what each is about. The ``first`` of a panel has no rule over
    it: the panel's heading is there."""
    e = html.escape
    c = page.palette
    width, height = _CLOSE_POSTER
    src = page.poster_src(title)
    poster = (
        f'<img {_POSTER_CLASS} src="{e(src)}" alt="" width="{width}" height="{height}" '
        'style="display:block;border-radius:6px">'
        if src
        else f'<div {_POSTER_CLASS} style="width:{width}px;height:{height}px;border-radius:6px;'
        f'background:{c.blank}"></div>'
    )
    chip = (
        f'<span style="display:inline-block;font-size:11px;line-height:16px;font-weight:600;padding:1px 7px;'
        f'border-radius:5px;margin-right:8px;background:{c.panel_chip if on_panel else c.chip};color:{c.chip_text}">'
        f"{title.kind_label}</span>"
        if page.kind_labels
        else ""
    )
    kind = (
        f'<div style="font-size:13px;line-height:18px;color:{c.muted};margin:6px 0 0;{_WRAP}">'
        f"{chip}{e(title.kind)}</div>"
        if chip or title.kind
        else ""
    )
    imdb = page.imdb_href(title) if more_words else ""
    more = (
        f'<a href="{e(imdb)}" style="display:inline-block;color:{c.muted};font-size:14px;line-height:16px;'
        f'padding:8px 0">{e(more_words)}</a>'
        if imdb
        else ""
    )
    go = f"{_html_button(title, button, colour, close=True)}{more}"
    told = title.about
    about_look = f"font-size:14px;line-height:1.45;color:{c.about};{_WRAP}"
    beside = f'<div class="computer" style="margin:8px 0 0;{about_look}">{e(told)}</div>' if told else ""
    below = f'<div style="margin:0 0 12px;{about_look}">{e(told)}</div>' if told else ""
    rule = c.panel_rule if on_panel else c.rule
    cell = "padding:0 0 16px" if on_panel and first else f"padding:16px 0;border-top:1px solid {rule}"
    return (
        f'<tr><td {_POSTER_CLASS} width="{width + _POSTER_GAP}" valign="top" style="{cell}">{poster}</td>'
        f'<td {_BESIDE_CLASS} valign="top" style="{cell}">'
        f'<div style="font-size:16px;line-height:1.25;font-weight:600;color:{c.heading};{_WRAP}">'
        f"{e(title.heading)}</div>{kind}{beside}{_html_reason(page, title)}"
        f'<div class="computer" style="margin:10px 0 0">{go}</div></td></tr>'
        f'<tr {_BELOW_CLASS} style="{_HIDDEN}"><td colspan="2" style="mso-hide:all;padding:10px 0 16px">'
        f"{below}{go}</td></tr>"
    )


def _html_titles(
    page: _Page, titles: Sequence[MailTitle], button: str, more_words: str, colour: str, *, on_panel: bool = False
) -> str:
    """The titles of one part. ``on_panel``: they sit on a panel, under its heading."""
    e = html.escape
    c = page.palette
    rows = []
    for at, title in enumerate(titles):
        if page.descriptions:
            rows.append(_html_close_title(page, title, button, more_words, colour, on_panel, at == 0))
            continue
        rule, chip_colour = (c.panel_rule, c.panel_chip) if on_panel else (c.rule, c.chip)
        src = page.poster_src(title)
        poster = (
            f'<img src="{e(src)}" alt="" width="64" height="96" style="display:block;border-radius:6px">'
            if src
            else f'<div style="width:64px;height:96px;border-radius:6px;background:{c.blank}"></div>'
        )
        chip = (
            f'<span style="display:inline-block;font-size:11px;line-height:16px;font-weight:600;padding:2px 8px;'
            f'border-radius:5px;margin-right:8px;vertical-align:1px;background:{chip_colour};color:{c.chip_text}">'
            f"{title.kind_label}</span>"
            if page.kind_labels
            else ""
        )
        kind = (
            f'<div style="font-size:14px;color:{c.muted};margin:3px 0 0;{_WRAP}">{chip}{e(title.kind)}</div>'
            if chip or title.kind
            else ""
        )
        imdb = page.imdb_href(title) if more_words else ""
        more = (
            f'<a href="{e(imdb)}" style="display:inline-block;color:{c.muted};font-size:15px;'
            f'padding:10px 0">{e(more_words)}</a>'
            if imdb
            else ""
        )
        rows.append(
            f'<tr><td width="80" valign="top" style="padding:16px 0;border-top:1px solid {rule}">{poster}</td>'
            f'<td valign="top" style="padding:16px 0;border-top:1px solid {rule}">'
            f'<div style="font-size:17px;font-weight:600;color:{c.heading};{_WRAP}">{e(title.heading)}</div>{kind}'
            f"{_html_reason(page, title)}{_html_button(title, button, colour)}{more}</td></tr>"
        )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
        f"{''.join(rows)}</table>"
    )


def _placed(place: str) -> tuple[str, str]:
    """What puts a line somewhere other than the left: the attribute for Outlook, the style for every other mail
    app."""
    return ("", "") if place == formatting.LEFT else (f' align="{place}"', f";text-align:{place}")


@dataclass(frozen=True)
class _Words:
    """How the owner's words are drawn in one place."""

    colour: str
    c: Palette
    #: The colour they sit on.
    on: str
    #: The first of a row of buttons has the main button's colour. Otherwise every one is an outline.
    first_solid: bool = True
    #: In an email set closer the buttons are the smaller size its titles' buttons have.
    close: bool = False

    def button(self, at: int) -> str:
        """The look of the button at ``at`` in a row the owner typed."""
        c = self.c
        if at == 0 and self.first_solid:
            fill, edge = f"background:{c.button};color:{c.button_text}", c.button
        else:
            fill, edge = f"background:transparent;color:{c.heading}", c.muted
        # A real border, which every mail app draws, and on every button so that they are one height.
        return f"{fill};border:1px solid {edge}"

    @property
    def link(self) -> str:
        return f"color:{readable(self.c.button, self.on)};font-weight:600;text-decoration:none"

    def line(self, typed: str) -> str:
        return formatting.inline_html(typed, self.link)

    def text(self, typed: str, size: int = 15, margin: str = "0", *, place: str = formatting.LEFT) -> str:
        """One line as a paragraph. A line that is all bold is a name, so it takes the heading's colour."""
        colour = self.c.heading if formatting.wholly_bold(typed) else self.colour
        look = f"font-size:{size}px;line-height:1.5;margin:{margin};color:{colour};{_WRAP}"
        attribute, style = _placed(place)
        return f'<p{attribute} style="{look}{style}">{self.line(typed)}</p>'


def _for_outlook(outlook: str, others: str) -> str:
    """``outlook`` for Outlook on Windows, which draws an image at the pixels its attribute says and at its full
    size for a share of the width, and ``others`` for every other mail app."""
    return f"<!--[if mso]>{outlook}<![endif]--><!--[if !mso]><!-->{others}<!--<![endif]-->"


def _html_picture(picture: formatting.Picture, look: str, width: str = "") -> str:
    e = html.escape
    size = f' width="{width}"' if width else ""
    image = f'<img src="{e(picture.src)}" alt="{e(picture.alt)}"{size} style="{look}">'
    return f'<a href="{e(picture.to)}" style="text-decoration:none">{image}</a>' if picture.to else image


def _html_pictures(pictures: Sequence[formatting.Picture], place: str = formatting.LEFT) -> str:
    if len(pictures) == 1:
        # Its own size, and never wider than the text: its real size is not known, and the server never fetches
        # it to find out. A mail app that reads no style reads the attribute, which never makes it wider either.
        look = "display:block;width:auto;max-width:100%;height:auto;border:0;border-radius:8px;margin:0 0 16px"
        if place != formatting.LEFT:
            # A block is moved by the room beside it: on both sides, or only on its left.
            beside = "0 auto 16px" if place == formatting.CENTER else "0 0 16px auto"
            look = look.replace("margin:0 0 16px", f"margin:{beside}")
        return _for_outlook(
            _html_picture(pictures[0], look, str(_TEXT_WIDTH)), _html_picture(pictures[0], look, "100%")
        )
    share = 100 // len(pictures)
    cells = "".join(
        f'<td width="{share}%" valign="top" style="padding:0 {0 if n == len(pictures) - 1 else 8}px 16px 0">'
        f"{_html_picture(picture, 'display:block;width:100%;height:auto;border:0;border-radius:8px', '100%')}</td>"
        for n, picture in enumerate(pictures)
    )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        f'style="border-collapse:collapse;table-layout:fixed"><tr>{cells}</tr></table>'
    )


def _html_buttons(
    links: Sequence[tuple[str, str]], words: _Words, *, small: bool = False, place: str = formatting.LEFT
) -> str:
    """A line of nothing but links, as buttons like a title's. Each has room under it, so a row that wraps on a
    phone does not touch. ``small`` is for a cell of a table, where two columns of them must fit a phone.

    Their padding is a pixel less than a title's button has, which their border makes up: both are one size."""
    e = html.escape
    if small:
        size, padding, right, under = "14px", "8px 10px", 8, 6
    elif words.close:
        size, padding, right, under = "14px;line-height:16px", "7px 13px", 10, 8
    else:
        size, padding, right, under = "15px", "9px 15px", 10, 8

    def margin(at: int) -> str:
        if place == formatting.CENTER:
            # The same room on both sides, or the row would sit off centre.
            return f"0 {right // 2}px {under}px"
        if place == formatting.RIGHT:
            # The room is on the left of all but the first, so the last one reaches the edge.
            return f"0 0 {under}px {right if at else 0}px"
        # The last one has no room beside it, or it would not fit a narrow tile, or two would not fit a phone.
        return f"0 {0 if at == len(links) - 1 else right}px {under}px 0"

    row = "".join(
        f'<a href="{e(to)}" style="display:inline-block;{words.button(n)};font-weight:600;'
        f'font-size:{size};text-decoration:none;padding:{padding};border-radius:8px;margin:{margin(n)}">'
        f"{formatting.inline_html(label, '')}</a>"
        for n, (label, to) in enumerate(links)
    )
    look = f"margin:{'6px 0 2px' if small else '0 0 8px'}"
    attribute, style = _placed(place)
    return f'<div{attribute} style="{look}{style}">{row}</div>'


def _html_cell(cell: str, words: _Words) -> str:
    """What one cell of a table holds: a picture as wide as the cell, a row of buttons, or a line of words, per
    line. A line between arrows sits where they point, as outside a table."""
    parts = []
    for typed in formatting.cell_lines(cell):
        line, place = formatting.placed(typed)
        shown = formatting.pictures(line)
        if len(shown) == 1:
            look = "display:block;width:100%;height:auto;border:0;border-radius:6px;margin:0 0 8px"
            parts.append(_html_picture(shown[0], look, "100%"))
        elif links := formatting.only_links(line):
            # Only words reach both edges.
            parts.append(
                _html_buttons(links, words, small=True, place=place.replace(formatting.JUSTIFY, formatting.LEFT))
            )
        else:
            parts.append(words.text(line, 14, place=place))
    return "".join(parts)


def _html_table(block: formatting.Block, words: _Words, above: str = "0") -> str:
    """A table with a header, or tiles. ``above``: the room over tiles, which a heading leaves too little of."""
    c = words.c
    columns = len(block.rows[0])
    if block.header:
        rows = []
        for n, row in enumerate(block.rows):
            tag, edge = ("th", "") if n == 0 else ("td", f"border-top:1px solid {c.rule_on(words.on)};")
            inside = replace(words, colour=c.heading) if n == 0 else words
            rows.append(
                "<tr>"
                + "".join(
                    # A column on the left keeps its room on the right. Any other has the same on both sides.
                    f'<{tag} align="{side}" valign="top" style="{edge}padding:8px '
                    f"{'12px 8px 0' if side == formatting.LEFT else f'6px;text-align:{side}'};font-weight:"
                    f'{600 if n == 0 else 400}">{_html_cell(cell, inside)}</{tag}>'
                    for cell, side in zip(row, block.align, strict=True)
                )
                + "</tr>"
            )
        return (
            '<table width="100%" cellpadding="0" cellspacing="0" '
            f'style="border-collapse:collapse;table-layout:fixed;margin:0 0 16px">{"".join(rows)}</table>'
        )
    # Tiles. Each is a box that sits beside the next while there is room, so a phone shows fewer across. Outlook
    # draws no such box side by side, so it is given a table of its own to put them in.
    tile = c.card if words.on == c.panel else c.panel
    inside = replace(words, on=tile)
    width = (100 - _TILE_GAP * (columns - 1)) / columns
    rows = []
    for row in block.rows:
        cells = [cell for cell in row if cell]
        between = f'<!--[if mso]></td><td width="{100 // columns}%" valign="top"><![endif]-->'
        tiles = between.join(
            f'<div {_TILE_CLASS} style="display:inline-block;vertical-align:top;box-sizing:border-box;'
            f"width:{width:g}%;min-width:{130 if columns < 4 else 108}px;max-width:100%;"
            f"margin:0 {0 if n == len(cells) - 1 else _TILE_GAP}% 8px 0;padding:12px;background:{tile};"
            f'border-radius:8px">{_html_cell(cell, inside)}</div>'
            for n, cell in enumerate(cells)
        )
        # `font-size:0` takes away the gap a mail app leaves between two boxes on one line.
        rows.append(
            '<div style="font-size:0"><!--[if mso]><table role="presentation" width="100%"><tr>'
            f'<td width="{100 // columns}%" valign="top"><![endif]-->{tiles}'
            "<!--[if mso]></td></tr></table><![endif]--></div>"
        )
    return f'<div style="margin:{above} 0 8px">{"".join(rows)}</div>'


def _html_lines(text: str, colour: str, c: Palette, on: str, first_solid: bool = True, *, close: bool = False) -> str:
    """The owner's words, or the standard ones, as HTML.

    Args:
        text: One paragraph per line, with the formatting `formatting` reads.
        colour: The colour of the words.
        c: The email's colours.
        on: The colour the words sit on, ``c.card`` or ``c.panel``.
        first_solid: The first of a row of buttons is the main button. False draws every one as an outline.
        close: The email is set closer, so its buttons are the smaller size.
    """
    words = _Words(colour, c, on, first_solid, close)
    look = f"font-size:15px;line-height:1.5;margin:0 0 16px;color:{colour};{_WRAP}"
    # A box is told from what it sits on, and its links are readable on the box itself.
    boxed = replace(words, on=c.card if on == c.panel else c.panel)

    parts = []
    headed = False
    for block in formatting.blocks(text):
        # A heading leaves less under it than the email's own leave over a list of titles.
        headed, was_headed = block.kind == formatting.HEADING, headed
        if block.kind == formatting.LIST:
            items = "".join(f'<li style="margin:0 0 4px">{words.line(line)}</li>' for line in block.lines)
            parts.append(f'<ul style="{look};padding:0 0 0 22px">{items}</ul>')
        elif block.kind == formatting.HEADING:
            # As the email's own headings, with room above it unless it opens the message.
            above = "8px" if parts else "0"
            middle = _placed(block.place)
            parts.append(
                f'<h2{middle[0]} style="font-size:18px;margin:{above} 0 6px;color:{c.heading};{_WRAP}{middle[1]}">'
                f"{words.line(block.lines[0])}</h2>"
            )
        elif block.kind == formatting.BOX:
            inside = "".join(boxed.text(line, margin=f"{4 if n else 0}px 0 0") for n, line in enumerate(block.lines))
            parts.append(
                f'<div style="background:{boxed.on};border-left:3px solid {c.button};border-radius:8px;'
                f'padding:14px 18px;margin:0 0 16px">{inside}</div>'
            )
        elif block.kind == formatting.DIVIDER:
            # Not empty, or Outlook draws no line at all.
            parts.append(
                f'<div style="border-top:1px solid {c.rule_on(on)};margin:4px 0 16px;font-size:0;line-height:0">'
                "&nbsp;</div>"
            )
        elif block.kind == formatting.BUTTONS:
            parts.append(_html_buttons(block.links, words, place=block.place))
        elif block.kind == formatting.SPACE:
            # A line of the text's height for each empty line. Outlook gives a box no height unless something is
            # in it, so the height is a line's and not a margin.
            room = round(15 * 1.5) * len(block.lines)
            parts.append(f'<div style="height:{room}px;line-height:{room}px;font-size:1px">&nbsp;</div>')
        elif block.kind == formatting.PICTURES:
            parts.append(_html_pictures(block.pictures, block.place))
        elif block.kind == formatting.TABLE:
            parts.append(_html_table(block, words, "10px" if was_headed else "0"))
        else:
            middle = _placed(block.place)
            parts.append(f'<p{middle[0]} style="{look}{middle[1]}">{words.line(block.lines[0])}</p>')
    return "".join(parts)


def _html_heading(text: str, colour: str, *, alone: bool = False) -> str:
    """One of the email's own headings. ``alone``: no words follow it, so it leaves their room over the titles."""
    return f'<h2 style="font-size:18px;margin:0 0 {16 if alone else 6}px;color:{colour}">{html.escape(text)}</h2>'


def _html_panel(page: _Page, heading: str, text: str, titles: str, under: int) -> str:
    """One part of an email set closer: its heading on a strip across the top of a panel, then the owner's words
    about it and its titles."""
    c = page.palette
    strip = f"padding:11px 20px;background:{c.panel_head};border-bottom:1px solid {c.panel_rule}"
    return (
        f'<div style="background:{c.panel};border-radius:12px;overflow:hidden;margin:0 0 {under}px">'
        f'<h2 {_HEAD_CLASS} style="font-size:18px;line-height:1.3;margin:0;{strip};border-radius:12px 12px 0 0;'
        f'color:{c.heading}">{html.escape(heading)}</h2><div {_PANEL_CLASS} style="{_CLOSE_PANEL}">'
        f"{_html_lines(text, c.muted, c, c.panel, close=True)}{titles}</div></div>"
    )


def _html_parts(page: _Page, words: Words, titles: Sequence[MailTitle], ready: Sequence[MailTitle]) -> str:
    c = page.palette
    both = bool(words.ask_heading)
    # An email of one part has no headings, so its titles sit on the card with no panel around them.
    watch = _html_titles(page, ready, words.watch_button, words.more, page.button, on_panel=both and page.descriptions)
    if not both:
        return watch if ready else _html_titles(page, titles, words.button, words.more, page.request(both=False))
    ask = _html_titles(page, titles, words.button, words.more, page.request(both=True), on_panel=True)
    if page.descriptions:
        return (
            f"{_html_panel(page, words.ready_heading, words.ready_text, watch, 16)}"
            f"{_html_panel(page, words.ask_heading, words.ask_text, ask, 20)}"
        )
    return (
        f"{_html_heading(words.ready_heading, c.heading, alone=not words.ready_text)}"
        f"{_html_lines(words.ready_text, c.muted, c, c.card)}{watch}"
        f'<div {_PANEL_CLASS} style="background:{c.panel};border-radius:12px;padding:20px 20px 4px;margin:8px 0 24px">'
        f"{_html_heading(words.ask_heading, c.heading, alone=not words.ask_text)}"
        f"{_html_lines(words.ask_text, c.muted, c, c.panel)}{ask}</div>"
    )


def _html_inbox_line(text: str) -> str:
    """The line for an inbox, which the opened email hides. The blanks after it keep the inbox from going on with the
    start of the email."""
    if not text:
        return ""
    blanks = "&#847;&zwnj;&nbsp;" * 80
    return f'<div style="{_HIDDEN};max-height:0;overflow:hidden">{html.escape(text)}{blanks}</div>'


def _html_image(image: MailImage, position: str, src: str, alt: str) -> str:
    """The email's image. A banner fills the card's width; a logo sits in a table cell, whose ``align`` every mail
    app follows. Both say their size, or Outlook draws the file at its full size."""
    e = html.escape
    width, height = shown_size(image, position)
    source = f'<img src="{e(src)}" alt="{e(_line(alt))}" '
    if position == FULL:
        # The image's own corners are rounded because not every mail app clips to the card's. As wide as the card
        # by its attribute too, for a mail app that reads no style: pixels there would make a phone's page wider.
        look = 'style="display:block;width:100%;height:auto;border-radius:14px 14px 0 0">'
        return _for_outlook(f'{source}width="{width}" height="{height}" {look}', f'{source}width="100%" {look}')
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
        f'<tr><td align="{position}" style="padding:0 0 16px">{source}width="{width}" height="{height}" '
        'style="border:0;max-width:100%;height:auto;vertical-align:top"></td></tr></table>'
    )


def html_for(
    words: Words,
    titles: Sequence[MailTitle],
    ready: Sequence[MailTitle] = (),
    *,
    stop_url: str = "",
    design: Design | None = None,
    image_src: str = "",
    image_alt: str = "",
    poster_src: Callable[[MailTitle], str] | None = None,
    imdb_href: Callable[[MailTitle], str] | None = None,
) -> str:
    """The HTML of one email.

    Args:
        words: The words around the titles.
        titles: The titles to request.
        ready: The titles ready to watch.
        stop_url: This person's link that stops the emails, or "".
        design: How it looks. None is the light style.
        image_src: Where the design's image is read from: a ``cid:`` address in a message, a web address on a
            page. "" leaves it out.
        image_alt: What the image says to somebody who cannot see it.
        poster_src: Where a title's poster is read from, or "" for none. None reads `MailTitle.poster_url`.
        imdb_href: Where a title's link to IMDb goes, or "" for none. None is `MailTitle.imdb_url`, which a
            message always uses. A page that looks nothing up draws the link with an address of its own.
    """
    e = html.escape
    look = design or Design()
    c = look.palette
    page = _Page(
        c,
        poster_src or (lambda title: title.big_poster_url if words.descriptions else title.poster_url),
        imdb_href or (lambda title: title.imdb_url),
        look.own_request_button,
        words.kind_labels,
        words.descriptions,
    )
    footer = e(words.footer)
    if stop_url:
        footer = f'<a href="{e(stop_url)}" style="color:{c.muted}">{footer}</a>'
    close = words.descriptions
    # A mail app that turns light emails dark on its own is told this one already is.
    scheme = (
        '<meta name="color-scheme" content="dark"><meta name="supported-color-schemes" content="dark">'
        if look.style == DARK
        else ""
    )
    image = _html_image(look.image, look.image_position, image_src, image_alt) if look.image and image_src else ""
    banner = look.image_position == FULL
    room, phone_room = _CLOSE_ROOM[bool(image and banner)] if close else ("28px", "")
    # With a line about each title, what `.computer` hides on a phone is more than a button.
    style = _CLOSE_ROOM_STYLE.format(room=phone_room) + _PHONE_STYLE if close else _ROOM_STYLE
    if not close and any(title.phone_url for title in ready):
        style += _PHONE_STYLE
    headline = "font-size:21px;line-height:1.2;margin:0 0 10px" if close else "font-size:22px;margin:0 0 16px"
    body = (
        f"{'' if banner else image}"
        f'<h1 style="{headline};color:{c.heading};{_WRAP}">{e(words.heading)}</h1>'
        f"{_html_lines(words.note, c.text, c, c.card, close=close)}"
        f"{_html_lines(words.intro, c.muted, c, c.card, close=close)}"
        f"{_html_parts(page, words, titles, ready)}"
        # Under the titles nothing competes with their buttons, so a button typed there is an outline.
        f"{_html_lines(words.closing, c.muted, c, c.card, first_solid=False, close=close)}"
        f'<p style="font-size:14px;margin:0;padding-top:14px;border-top:1px solid {c.rule};color:{c.muted}">'
        f"{footer}</p>"
    )
    if _TILE_CLASS in body:
        style += _TILE_STYLE
    if words.descriptions:
        style += _POSTER_STYLE
    card = f"max-width:{_CARD_WIDTH}px;margin:0 auto;background:{c.card};border-radius:14px;{_NO_RESIZE}"
    if image and banner:
        body = (
            f'<div style="{card};overflow:hidden">{image}<div {_CARD_CLASS} style="padding:{room}">{body}</div></div>'
        )
    else:
        body = f'<div {_CARD_CLASS} style="{card};padding:{room}">{body}</div>'
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"{scheme}<title>{e(words.subject)}</title>{style}</head>"
        f'<body style="margin:0;padding:16px;background:{c.page};font-family:Arial,Helvetica,sans-serif;'
        f'{_NO_RESIZE}">'
        f"{_html_inbox_line(words.inbox_line)}{body}</body></html>"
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
    design: Design | None = None,
) -> EmailMessage:
    """One message with a plain-text part and an HTML part. ``from_address`` is a single address. ``to`` is one too,
    or several the caller has checked, with commas between.

    ``titles`` and ``ready`` are the ones ``words`` was made for. ``stop_url`` is this person's own link that stops
    the emails, "" when there is none. ``design`` is how it looks, None for the light style. Its
    image travels inside the message, so no mail app has to fetch it from this server.
    """
    message = EmailMessage(policy=_MailPolicy())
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
    domain = from_address.rsplit("@", 1)[-1]
    image = design.image if design else None
    linked = design.image_url if image and design else ""
    picture = make_msgid(domain=domain) if image and not linked else ""
    message.add_alternative(
        html_for(
            words,
            titles,
            ready,
            stop_url=stop_url,
            design=design,
            image_src=linked or (f"cid:{picture[1:-1]}" if picture else ""),
            image_alt=from_name,
        ),
        subtype="html",
    )
    if image and picture:
        message.get_payload()[1].add_related(
            image.data, "image", image.subtype, cid=picture, disposition="inline", filename=f"image.{image.subtype}"
        )
    return message
