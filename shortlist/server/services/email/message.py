"""The words and markup of the emails: the picks email, with titles ready to watch, titles to request or both, and the
two about a title someone asked for.

Every value that is not written here (names, titles, reasons) is escaped in the HTML, and no header value can
carry a new line.
"""

from __future__ import annotations

import html
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from email import policy
from email.header import Header
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from itertools import zip_longest
from urllib.parse import quote

from shortlist.engine.models import title_and_year, title_with_year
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
#: Longest section heading or button the owner may write.
MAX_SECTION_CHARS = 60
#: What the owner's own words can name beside `USER`: the first title in the email, all of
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
STANDARD_WATCH_BUTTON = "Watch on Plex"
_NUMBERS = ("None", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight")
_BUTTON_COLOR = re.compile(r"#[0-9a-f]{6}", re.IGNORECASE)
#: A phone's mail app that enlarges text it thinks too small does so unevenly: not inside a table. Said on the body
#: and on the card, because some mail apps keep only what is inside the body.
_NO_RESIZE = "-webkit-text-size-adjust:100%;text-size-adjust:100%"
#: On <body> and on the card, because Proton Mail, Yahoo's phone apps and Outlook for Mac drop what <body> says.
_FONT = "font-family:Arial,Helvetica,sans-serif"
#: How wide the card is, in CSS pixels.
_CARD_WIDTH = 560
#: A phone shows a title's `phone_url` instead of its `url`. A mail app that reads no `<style>` shows `url`.
_PHONE_STYLE = (
    "<style>@media (max-width:480px){.computer{display:none!important}.phone{display:inline-block!important}}</style>"
)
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
    #: The IMDb mark, which looks the same everywhere.
    imdb: str = "#f5c518"
    imdb_text: str = "#000000"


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
class Scores:
    """A title's scores out of 10. None is one nobody could say."""

    imdb: float | None = None
    #: The critics' score on Rotten Tomatoes.
    tomatoes: float | None = None


NO_SCORES = Scores()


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
    scores: Scores = NO_SCORES

    @property
    def heading(self) -> str:
        """The title with its year, or as it is when it already ends in one, as Plex's "Bluey (2018)" does."""
        return title_with_year(self.title, self.year)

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

    @property
    def imdb_score(self) -> str:
        """As IMDb writes it, "7.4", or ""."""
        return f"{self.scores.imdb:.1f}" if self.scores.imdb else ""

    @property
    def tomatoes_score(self) -> str:
        """As Rotten Tomatoes writes it, "84%", or ""."""
        return f"{round(self.scores.tomatoes * 10)}%" if self.scores.tomatoes else ""

    @property
    def tomatoes_url(self) -> str:
        """A search for the title, as nothing Shortlist reads says which page is its own. "" without a score."""
        # Without the year Plex puts in some shows' names, which the search would look for too.
        name, _ = title_and_year(self.title, self.year)
        found = f"https://www.rottentomatoes.com/search?search={quote(name, safe='')}"
        return found if self.tomatoes_score else ""


@dataclass(frozen=True)
class Words:
    subject: str
    heading: str
    #: The opening lines, one paragraph per line. How to ask for a title is here, or in `ask_text` when there are
    #: titles ready to watch too.
    intro: str
    button: str
    footer: str
    #: What an inbox shows after the subject, "" to let it show the start of the email.
    inbox_line: str = ""
    #: The owner's own message, one paragraph per line; "" is none.
    note: str = ""
    #: The owner's own last words, under the titles; "" is none.
    closing: str = ""
    #: The owner's words over the titles ready to watch, when they follow `intro`: with nothing to request there is
    #: no part of their own for them.
    intro_more: str = ""
    #: What `{user}` and the rest stand for, filled into the owner's message boxes once each is drawn.
    names: Mapping[str, str] = field(default_factory=dict)
    #: Which of `intro`, `ready_text` and `ask_text` the owner wrote. The standard words are never filled in.
    own: frozenset[str] = frozenset()
    #: Each title says why it was picked, and its genres.
    reasons: bool = True
    genres: bool = True
    #: Each title says whether it is a movie or a show.
    kind_labels: bool = False
    #: Each title says what it is about.
    descriptions: bool = False
    #: Each title says its IMDb and Rotten Tomatoes scores, and links to them.
    scores: bool = True
    #: The button of a title that is ready to watch.
    watch_button: str = STANDARD_WATCH_BUTTON
    #: The two parts' headings and lines. In an email with one part, "" unless the owner wrote a heading.
    ready_heading: str = ""
    ready_text: str = ""
    ask_heading: str = ""
    ask_text: str = ""


@dataclass(frozen=True)
class OwnWords:
    """The owner's words for one of the two emails about a person's own request. "" is the standard ones, or none
    where there are none. The names of `words_for` work in all but ``button``."""

    subject: str = ""
    heading: str = ""
    #: Their own message, at the top.
    note: str = ""
    #: In place of the standard lines that say what happened, and what happens next.
    text: str = ""
    button: str = ""
    closing: str = ""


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


def standard_intro(server_name: str, mode: str, *, overseerr: bool = False, one: bool = False, button: str = "") -> str:
    """Why these titles are here, how to ask for one and what happens then, with the marks `formatting` reads.

    It promises a try, never a title: a Watchlist can be hidden, a limit or a filter can hold a request, and nothing
    may be found.

    Args:
        server_name: What the Plex server calls itself, or "".
        mode: ``requests.watchlist_mode``, which says what adding a title to a Watchlist does.
        overseerr: The button opens Overseerr, which has its own approvals.
        one: It is about a single title.
        button: The owner's own words on the button, "" for the standard ones.
    """
    server = _line(server_name)
    button = _line(button) or standard_button(overseerr)
    tap = f"1. Tap **{button}**."
    why = (
        f"Based on what you watch, you might like {'this one' if one else 'these'}. "
        f"{"It's" if one else "They're"} not on {server or 'your Plex server'} yet."
    )
    get = f"To get {'it' if one else 'one'}"
    approved = "If it's approved, it'll show up in Plex when it's ready."
    if overseerr:
        # Overseerr and Seerr both open their home page after a sign-in, not the title that was asked for
        # (src/components/Login/index.tsx pushes "/").
        return "\n".join(
            (
                why,
                f"**{get}, request it:**",
                tap,
                "2. On the page that opens, tap **Request**.",
                f"If it asks you to sign in, use your Plex account, then come back and tap {button} again. {approved}",
            )
        )
    if mode in ("send_all", "send_suggested"):
        then = f"{server or 'Your Plex server'} will try to get it, and it'll show up in Plex when it's ready."
    else:
        then = f"That asks {server or 'the owner'} for it. {approved}"
    watchlist = f"**{get}, add it to your Plex Watchlist:**"
    return "\n".join((why, watchlist, tap, "2. On that page, tap **Add to Watchlist**.", then))


def standard_headings(asks: int) -> tuple[str, str]:
    """The headings over the titles ready to watch and over ``asks`` titles to request."""
    return "Ready to watch", "Request this one" if asks == 1 else "Request these"


def standard_button(overseerr: bool) -> str:
    """The button of a title to request."""
    return "Request it" if overseerr else "Open in Plex"


def _opening(server_name: str, ready: int, ask: int) -> str:
    """The first line of an email that has titles ready to watch."""
    server = _line(server_name) or "your Plex server"
    if not ask:
        return f"Picked for you, and ready to play on {server}."
    are = "is" if ready == 1 else "are"
    return (
        f"Picked for you. {_number(ready)} {are} ready to play on {server}, and {_number(ask).lower()} you can request."
    )


def _names(titles: Sequence[MailTitle], total: int) -> str:
    """The titles as one short phrase: "A", "A and B", "A, B and C", "A, B and 3 more". ``total`` counts the ones the
    email leaves out too."""
    names = [title.title for title in titles]
    if total > 3:
        names = [*names[:2], f"{total - 2} more"]
    return " and ".join(filter(None, [", ".join(names[:-1]), *names[-1:]]))


def _names_for(name: str, titles: Sequence[MailTitle], today: date | None, total: int = 0) -> dict[str, str]:
    """What each name in braces stands for in this email. ``total`` is how many titles it is about, 0 for the ones it
    shows."""
    known = {USER: name, TITLE: titles[0].title if titles else "", TITLES: _names(titles, total or len(titles))}
    if today:
        known |= {DATE: f"{today:%b} {today.day}", MONTH: f"{today:%B}"}
    return {key: _line(value) for key, value in known.items()}


def _fill(text: str, names: Mapping[str, str], escape: Callable[[str], str] = str) -> str:
    """``text`` with what it names in braces written out, each value through ``escape``. In one pass, so a title or
    a name with braces in it is never filled in itself."""
    if not names:
        return text
    return re.sub("|".join(map(re.escape, names)), lambda found: escape(names[found[0]]), text)


def _filled(text: str, names: Mapping[str, str]) -> str:
    """The owner's one line. A subject that changes with each email also keeps Gmail from joining two of them and
    hiding the end of the second."""
    return _line(_fill(text, names))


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
    ready_heading: str = "",
    ready_button: str = "",
    ask_heading: str = "",
    ask_button: str = "",
    reasons: bool = True,
    genres: bool = True,
) -> Words:
    """The words around ``titles``, which the server lacks, and ``ready``, which it has.

    ``mode`` is ``requests.watchlist_mode``: what happens when they add one. ``overseerr``: they ask there instead.
    ``subject``, ``note``, ``intro``, ``heading`` and ``closing`` are the owner's own, "" for none. ``ready_text``
    is the owner's own words over the titles ready to watch, "" for the standard ones. ``ready_heading``,
    ``ready_button``, ``ask_heading`` and ``ask_button`` are theirs too, "" for the standard words; a heading they
    wrote shows in an email with only one part. ``{user}``, ``{title}``, ``{titles}``, ``{date}`` and ``{month}``
    work in ``subject``, ``inbox_line``, ``heading`` and every message box. ``imdb_links`` False leaves the IMDb and
    Rotten Tomatoes scores and links out. ``kind_labels`` labels each title a movie or a show, in an email that holds
    both. ``descriptions`` says what each title is about, where that is known. ``reasons`` and ``genres`` False leave
    those out. ``standard_words`` False writes nothing where the owner wrote nothing: no opening line, no way to ask
    and no line over the titles ready to watch. ``stop_link``: the footer is a link. ``today`` is the day it is sent.
    ``inbox_line`` is what an inbox shows after the subject, "" for the start of the email.
    """
    both = bool(ready and titles)
    standard = (
        standard_intro(server_name, mode, overseerr=overseerr, one=len(titles) == 1, button=ask_button)
        if standard_words
        else ""
    )
    asked, watch = _paragraphs(intro), _paragraphs(ready_text)
    ask = asked or standard
    every = [*ready, *titles]
    opening = _opening(server_name, len(ready), len(titles)) if ready and standard_words else ""
    names = _names_for(name, every, today)
    written = {
        "intro": not ready and bool(asked),
        "ready_text": both and bool(watch),
        "ask_text": both and bool(asked),
    }
    typed_ready, typed_ask = _line(ready_heading), _line(ask_heading)
    standard_ready, standard_ask = standard_headings(len(titles))
    return Words(
        subject=_filled(subject, names) or subject_for(every, ready=bool(ready)),
        inbox_line=_filled(inbox_line, names),
        note=_paragraphs(note),
        closing=_paragraphs(closing),
        names=names,
        own=frozenset(key for key, theirs in written.items() if theirs),
        descriptions=descriptions,
        reasons=reasons,
        genres=genres,
        # In an email of only movies, or only shows, the label would say the same on every title.
        kind_labels=kind_labels and len({title.media for title in every}) > 1,
        heading=_filled(heading, names) or f"{_line(name)}, want {'this one' if len(every) == 1 else 'any of these'}?",
        intro=opening if ready else ask,
        # With nothing to request there is no part of their own for the owner's words, so they follow the opening.
        intro_more=watch if ready and not titles else "",
        watch_button=_line(ready_button) or STANDARD_WATCH_BUTTON,
        button=_line(ask_button) or standard_button(overseerr),
        scores=imdb_links,
        footer=_footer(stop_link),
        ready_heading=(typed_ready or (standard_ready if both else "")) if ready else "",
        ready_text=(watch or (STANDARD_READY_TEXT if standard_words else "")) if both else "",
        ask_heading=(typed_ask or (standard_ask if both else "")) if titles else "",
        ask_text=ask if both else "",
    )


def _footer(stop_link: bool) -> str:
    return "Stop these emails" if stop_link else "To stop these emails, reply and ask."


def _rest(titles: Sequence[MailTitle], total: int) -> str:
    """The line about the titles an email does not show, or ""."""
    left = total - len(titles)
    return f"\nThere {'is' if left == 1 else 'are'} {left} more, not listed here." if left else ""


def in_their_words(
    words: Words, own: OwnWords, name: str, titles: Sequence[MailTitle], *, total: int, today: date
) -> Words:
    """``words``, from `asked_words` or `arrived_words`, with what the owner wrote in place of the standard ones.

    Args:
        words: The standard words.
        own: The owner's.
        name: The person.
        titles: The ones the email shows.
        total: How many it is about.
        today: The day it is sent.
    """
    names = _names_for(name, titles, today, total)
    text = _paragraphs(own.text)
    return replace(
        words,
        subject=_filled(own.subject, names) or words.subject,
        heading=_filled(own.heading, names) or words.heading,
        note=_paragraphs(own.note),
        intro=text or words.intro,
        # Their words cannot say that some titles are not listed, so that line stays.
        intro_more=_rest(titles, total).strip() if text else "",
        closing=_paragraphs(own.closing),
        watch_button=_line(own.button) or words.watch_button,
        names=names,
        own=frozenset({"intro"}) if text else frozenset(),
    )


def asked_words(
    name: str, server_name: str, titles: Sequence[MailTitle], *, total: int, again: bool, stop_link: bool
) -> Words:
    """The email that says their request came in. It promises a try, never a title (`standard_intro`).

    Args:
        name: The person.
        server_name: What the Plex server calls itself, or "".
        titles: The ones the email shows.
        total: How many they asked for.
        again: Another email follows when a title is ready.
        stop_link: The footer is a link.
    """
    one = total == 1
    server = _line(server_name) or "your Plex server"
    intro = (
        f"You added {'this' if one else 'these'} to your Plex Watchlist, so {server} will try to get "
        f"{'it' if one else 'them'}."
    )
    if again:
        intro += f"\nYou'll get another email {"when it's" if one else 'as each one is'} ready to watch."
    return Words(
        subject=f"We got your request: {_line(titles[0].title)}" if one else f"We got your {total} requests",
        heading=f"{_line(name)}, we got your request{'' if one else 's'}",
        intro=intro + _rest(titles, total),
        button="",
        footer=_footer(stop_link),
    )


def arrived_words(name: str, server_name: str, titles: Sequence[MailTitle], *, total: int, stop_link: bool) -> Words:
    """The email that says a title they asked for is ready to watch. The arguments are those of `asked_words`."""
    one = total == 1
    what = f"{_line(titles[0].title)} is" if one else f"{total} titles you wanted are"
    return Words(
        subject=f"{what} ready to watch",
        heading=f"{_line(name)}, {what} ready to watch",
        intro=(
            f"{'It was' if one else 'They were'} on your Plex Watchlist, and {'is' if one else 'are'} now on "
            f"{_line(server_name) or 'your Plex server'}.{_rest(titles, total)}"
        ),
        button="",
        footer=_footer(stop_link),
    )


def _text_titles(words: Words, titles: Sequence[MailTitle], button: str) -> list[str]:
    parts = []
    for title in titles:
        kind = ", ".join(
            filter(None, [title.kind_label if words.kind_labels else "", title.kind if words.genres else ""])
        )
        said = [kind]
        if words.descriptions:
            said.append(title.about)
        if words.reasons:
            said.append(brief_reason(title.reason, title.watched) if words.descriptions else title.reason)
        parts += [title.heading, *filter(None, said), *([f"{button}: {title.url}"] if button else [])]
        if words.scores:
            if title.imdb_url:
                parts.append(f"{' '.join(filter(None, ('IMDb', title.imdb_score)))}: {title.imdb_url}")
            if title.tomatoes_url:
                parts.append(f"Rotten Tomatoes {title.tomatoes_score}: {title.tomatoes_url}")
        parts.append("")
    return parts


def _text_lines(text: str) -> list[str]:
    """The owner's words for the plain-text part, with a blank line after each paragraph or list."""
    parts: list[str] = []
    for block in formatting.blocks(text):
        if block.kind == formatting.LIST:
            lines = [f"- {formatting.inline_text(line)}" for line in block.lines]
        elif block.kind == formatting.STEPS:
            lines = [f"{n}. {formatting.inline_text(line)}" for n, line in enumerate(block.lines, 1)]
        elif block.kind == formatting.BUTTONS:
            lines = [f"{formatting.inline_text(words)}: {formatting.text_address(to)}" for words, to in block.links]
        else:
            lines = [formatting.inline_text(line) for line in block.lines]
        parts += [*lines, ""]
    return parts


def _text_box(words: Words, text: str, own: bool) -> list[str]:
    """One box for the plain-text part. ``own``: the owner wrote it, so what it names is filled in."""
    lines = _text_lines(text)
    return [_fill(line, words.names) for line in lines] if own else lines


def _text(words: Words, titles: Sequence[MailTitle], ready: Sequence[MailTitle], stop_url: str) -> str:
    parts = [
        *([words.inbox_line, ""] if words.inbox_line else []),
        words.heading,
        "",
        *_text_box(words, words.note, True),
        *_text_box(words, words.intro, "intro" in words.own),
        *_text_box(words, words.intro_more, True),
    ]
    for heading, key, text, part, button in (
        (words.ready_heading, "ready_text", words.ready_text, ready, words.watch_button),
        (words.ask_heading, "ask_text", words.ask_text, titles, words.button),
    ):
        if heading:
            parts += [heading.upper(), "", *_text_box(words, text, key in words.own)]
        parts += _text_titles(words, part, button)
    footer = f"{words.footer}: {stop_url}" if stop_url else words.footer
    return "\n".join([*parts, *_text_box(words, words.closing, True), footer, ""])


_BUTTON_SIZE = "font-size:15px;text-decoration:none;padding:10px 16px"


def _html_button(title: MailTitle, words: str, colour: str, close: bool = False) -> str:
    """A title's button, "" when it has no words. ``close`` is the smaller one of an email set closer, 32 pixels
    high."""
    if not words:
        return ""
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
    words: Words
    poster_src: Callable[[MailTitle], str]
    #: A title's page on IMDb, "" for no link.
    imdb_href: Callable[[MailTitle], str]
    #: The owner chose a colour for the button of a title to request, so it has that colour in every email.
    own_request_button: bool = False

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
    if not page.words.reasons:
        return ""
    e = html.escape
    c = page.palette
    if not page.words.descriptions:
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


def _html_poster(page: _Page, title: MailTitle) -> str:
    """A title's poster, or a blank of its size. In an email set closer it is bigger, and a phone shrinks it."""
    close = page.words.descriptions
    width, height = _CLOSE_POSTER if close else (64, 96)
    mark = f"{_POSTER_CLASS} " if close else ""
    src = page.poster_src(title)
    if not src:
        look = f"width:{width}px;height:{height}px;border-radius:6px;background:{page.palette.blank}"
        return f'<div {mark}style="{look}"></div>'
    size = f'width="{width}" height="{height}"'
    return f'<img {mark}src="{html.escape(src)}" alt="" {size} style="display:block;border-radius:6px">'


def _html_kind(page: _Page, title: MailTitle, on_panel: bool) -> str:
    """The line that says whether a title is a movie or a show, and its genres. "" when both are left out."""
    c = page.palette
    close = page.words.descriptions
    chip = ""
    if page.words.kind_labels:
        look = "padding:1px 7px;border-radius:5px;margin-right:8px"
        if not close:
            look = "padding:2px 8px;border-radius:5px;margin-right:8px;vertical-align:1px"
        chip = (
            f'<span style="display:inline-block;font-size:11px;line-height:16px;font-weight:600;{look};'
            f'background:{c.panel_chip if on_panel else c.chip};color:{c.chip_text}">{title.kind_label}</span>'
        )
    genres = title.kind if page.words.genres else ""
    if not (chip or genres):
        return ""
    size, margin = ("13px;line-height:18px", "6px") if close else ("14px", "3px")
    look = f"font-size:{size};color:{c.muted};margin:{margin} 0 0;{_WRAP}"
    return f'<div style="{look}">{chip}{html.escape(genres)}</div>'


def _html_scores(page: _Page, title: MailTitle) -> str:
    """A title's IMDb and Rotten Tomatoes scores, each a link. The marks are text: many mail apps show no picture until
    asked, and Gmail never shows an SVG."""
    e = html.escape
    look = f"color:{page.palette.heading};font-weight:600;text-decoration:none"
    links = []
    if imdb := page.imdb_href(title):
        c = page.palette
        mark = f"background:{c.imdb};color:{c.imdb_text};font-size:12px;border-radius:4px;padding:3px 6px"
        score = f"&nbsp; {title.imdb_score}" if title.imdb_score else ""
        links.append(f'<a href="{e(imdb)}" style="{look}"><span style="{mark}">IMDb</span>{score}</a>')
    if title.tomatoes_url:
        links.append(
            f'<a href="{e(title.tomatoes_url)}" title="Rotten Tomatoes" style="{look}">'
            f"&#127813;&nbsp;{title.tomatoes_score}</a>"
        )
    return "&nbsp;&nbsp; ".join(links)


def _html_actions(page: _Page, title: MailTitle, button: str, colour: str) -> str:
    """A title's button, then its scores, which go under it together where they do not fit beside it."""
    close = page.words.descriptions
    drawn = _html_button(title, button, colour, close)
    links = _html_scores(page, title) if page.words.scores else ""
    if not links:
        return drawn
    size = "font-size:14px;line-height:16px;padding:8px 0" if close else "font-size:15px;padding:10px 0"
    return f'{drawn}<span style="display:inline-block;white-space:nowrap;{size}">{links}</span>'


def _html_close_title(page: _Page, title: MailTitle, button: str, colour: str, on_panel: bool, first: bool) -> str:
    """The rows of one title in an email that says what each is about. The ``first`` of a panel has no rule over
    it: the panel's heading is there."""
    e = html.escape
    c = page.palette
    go = _html_actions(page, title, button, colour)
    told = title.about
    about_look = f"font-size:14px;line-height:1.45;color:{c.about};{_WRAP}"
    beside = f'<div class="computer" style="margin:8px 0 0;{about_look}">{e(told)}</div>' if told else ""
    below = f'<div style="margin:0 0 12px;{about_look}">{e(told)}</div>' if told else ""
    rule = c.panel_rule if on_panel else c.rule
    cell = "padding:0 0 16px" if on_panel and first else f"padding:16px 0;border-top:1px solid {rule}"
    return (
        f'<tr><td {_POSTER_CLASS} width="{_CLOSE_POSTER[0] + _POSTER_GAP}" valign="top" style="{cell}">'
        f"{_html_poster(page, title)}</td>"
        f'<td {_BESIDE_CLASS} valign="top" style="{cell}">'
        f'<div style="font-size:16px;line-height:1.25;font-weight:600;color:{c.heading};{_WRAP}">'
        f"{e(title.heading)}</div>{_html_kind(page, title, on_panel)}{beside}{_html_reason(page, title)}"
        f'<div class="computer" style="margin:10px 0 0">{go}</div></td></tr>'
        f'<tr {_BELOW_CLASS} style="{_HIDDEN}"><td colspan="2" style="mso-hide:all;padding:10px 0 16px">'
        f"{below}{go}</td></tr>"
    )


def _html_titles(page: _Page, titles: Sequence[MailTitle], button: str, colour: str, *, on_panel: bool = False) -> str:
    """The titles of one part. ``on_panel``: they sit on a panel, under its heading."""
    c = page.palette
    rows = []
    for at, title in enumerate(titles):
        if page.words.descriptions:
            rows.append(_html_close_title(page, title, button, colour, on_panel, at == 0))
            continue
        go = _html_actions(page, title, button, colour)
        if not page.words.reasons:
            # The reason's margins are what keep the button off the lines above it.
            go = f'<div style="margin:10px 0 0">{go}</div>'
        cell = f"padding:16px 0;border-top:1px solid {c.panel_rule if on_panel else c.rule}"
        rows.append(
            f'<tr><td width="80" valign="top" style="{cell}">{_html_poster(page, title)}</td>'
            f'<td valign="top" style="{cell}">'
            f'<div style="font-size:17px;font-weight:600;color:{c.heading};{_WRAP}">{html.escape(title.heading)}</div>'
            f"{_html_kind(page, title, on_panel)}{_html_reason(page, title)}{go}</td></tr>"
        )
    return (
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse">'
        f"{''.join(rows)}</table>"
    )


@dataclass(frozen=True)
class _Words:
    """How the owner's words are drawn in one place."""

    c: Palette
    #: The colour they sit on.
    on: str
    #: The first of a row of buttons has the main button's colour. Otherwise every one is an outline.
    first_solid: bool = True
    #: In an email set closer the buttons are the smaller size its titles' buttons have.
    close: bool = False
    #: A link has the colour of the words around it, and is underlined to show it is one.
    plain_links: bool = False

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
        if self.plain_links:
            return "color:inherit;text-decoration:underline"
        return f"color:{readable(self.c.button, self.on)};font-weight:600;text-decoration:none"

    def line(self, typed: str) -> str:
        return formatting.inline_html(typed, self.link)


def _for_outlook(outlook: str, others: str) -> str:
    """``outlook`` for Outlook on Windows, which draws an image at the pixels its attribute says and at its full
    size for a share of the width, and ``others`` for every other mail app."""
    return f"<!--[if mso]>{outlook}<![endif]--><!--[if !mso]><!-->{others}<!--<![endif]-->"


def _html_buttons(links: Sequence[tuple[str, str]], words: _Words) -> str:
    """A line of nothing but links, as buttons like a title's. Each has room under it, so a row that wraps on a
    phone does not touch.

    Their padding is a pixel less than a title's button has, which their border makes up: both are one size."""
    e = html.escape
    size, padding = ("14px;line-height:16px", "7px 13px") if words.close else ("15px", "9px 15px")
    row = "".join(
        f'<a href="{e(to)}" style="display:inline-block;{words.button(n)};font-weight:600;'
        f"font-size:{size};text-decoration:none;padding:{padding};border-radius:8px;"
        # The last one has no room beside it, or two would not fit a phone.
        f'margin:0 {0 if n == len(links) - 1 else 10}px 8px 0">'
        f"{formatting.inline_html(label, '')}</a>"
        for n, (label, to) in enumerate(links)
    )
    return f'<div style="margin:0 0 8px">{row}</div>'


def _html_lines(
    text: str,
    colour: str,
    c: Palette,
    on: str,
    first_solid: bool = True,
    *,
    close: bool = False,
    plain_links: bool = False,
) -> str:
    """The owner's words, or the standard ones, as HTML.

    Args:
        text: One paragraph per line, with the formatting `formatting` reads.
        colour: The colour of the words.
        c: The email's colours.
        on: The colour the words sit on, ``c.card`` or ``c.panel``.
        first_solid: The first of a row of buttons is the main button. False draws every one as an outline.
        close: The email is set closer, so its buttons are the smaller size.
        plain_links: A link has the colour of the words around it.
    """
    words = _Words(c, on, first_solid, close, plain_links)
    look = f"font-size:15px;line-height:1.5;margin:0 0 16px;color:{colour};{_WRAP}"

    parts = []
    every = formatting.blocks(text)
    for block, after in zip_longest(every, every[1:]):
        if block.kind in (formatting.LIST, formatting.STEPS):
            items = "".join(f'<li style="margin:0 0 4px">{words.line(line)}</li>' for line in block.lines)
            tag = "ol" if block.kind == formatting.STEPS else "ul"
            parts.append(f'<{tag} style="{look};padding:0 0 0 22px">{items}</{tag}>')
        elif block.kind == formatting.HEADING:
            # As the email's own headings, with room above it unless it opens the message.
            above = "8px" if parts else "0"
            parts.append(
                f'<h2 style="font-size:18px;margin:{above} 0 6px;color:{c.heading};{_WRAP}">'
                f"{words.line(block.lines[0])}</h2>"
            )
        elif block.kind == formatting.BUTTONS:
            parts.append(_html_buttons(block.links, words))
        else:
            # What leads into numbered steps sits close over them.
            close_to = after is not None and after.kind == formatting.STEPS
            style = look.replace("margin:0 0 16px", "margin:0 0 6px") if close_to else look
            parts.append(f'<p style="{style}">{words.line(block.lines[0])}</p>')
    return "".join(parts)


def _html_box(
    words: Words,
    box: str,
    colour: str,
    c: Palette,
    on: str,
    *,
    close: bool = False,
    plain_links: bool = False,
) -> str:
    """`_html_lines` for one box of ``words``: "note", "intro" (with `Words.intro_more`), "ready_text", "ask_text" or
    "closing". What a box names is filled in once it is drawn when the owner wrote it, so a name or a title is never
    read as formatting."""
    if box == "intro":
        texts = [(words.intro, "intro" in words.own), (words.intro_more, True)]
    else:
        texts = [(getattr(words, box), box in ("note", "closing") or box in words.own)]
    drawn = ""
    for text, own in texts:
        # Under the titles nothing competes with their buttons, so a button typed there is an outline.
        lines = _html_lines(text, colour, c, on, box != "closing", close=close, plain_links=plain_links)
        drawn += _fill(lines, words.names, html.escape) if own else lines
    return drawn


def box_for_template(words: Words, box: str, design: Design) -> str:
    """One box of the owner's words, or of the standard ones, as HTML for the owner's own template.

    Its words, headings and links take the colour of the template around it, and a row of buttons is drawn with the
    design's button colour.

    Args:
        words: The words of one email.
        box: "note", "intro" (with `Words.intro_more`), "ready_text", "ask_text" or "closing".
        design: Where the button colour comes from.

    Returns:
        The HTML, already escaped, or "" for an empty box.
    """
    c = replace(design.palette, heading="inherit", muted="currentColor")
    return _html_box(words, box, "inherit", c, design.palette.card, plain_links=True)


def _html_heading(text: str, colour: str, *, alone: bool = False) -> str:
    """One of the email's own headings. ``alone``: no words follow it, so it leaves their room over the titles."""
    return f'<h2 style="font-size:18px;margin:0 0 {16 if alone else 6}px;color:{colour}">{html.escape(text)}</h2>'


def _html_panel(page: _Page, heading: str, text: str, titles: str, under: int) -> str:
    """One part of an email set closer: its heading on a strip across the top of a panel, then the words about it,
    already drawn, and its titles."""
    c = page.palette
    strip = f"padding:11px 20px;background:{c.panel_head};border-bottom:1px solid {c.panel_rule}"
    return (
        f'<div style="background:{c.panel};border-radius:12px;overflow:hidden;margin:0 0 {under}px">'
        f'<h2 {_HEAD_CLASS} style="font-size:18px;line-height:1.3;margin:0;{strip};border-radius:12px 12px 0 0;'
        f'color:{c.heading}">{html.escape(heading)}</h2><div {_PANEL_CLASS} style="{_CLOSE_PANEL}">'
        f"{text}{titles}</div></div>"
    )


def _html_parts(page: _Page, titles: Sequence[MailTitle], ready: Sequence[MailTitle]) -> str:
    c = page.palette
    words = page.words
    both = bool(ready and titles)
    # An email of one part has no panel around its titles: they sit on the card, under the owner's heading if any.
    watch = _html_titles(page, ready, words.watch_button, page.button, on_panel=both and words.descriptions)
    if not both:
        heading = words.ready_heading if ready else words.ask_heading
        own = _html_heading(heading, c.heading, alone=True) if heading else ""
        return own + (watch if ready else _html_titles(page, titles, words.button, page.request(both=False)))
    ask = _html_titles(page, titles, words.button, page.request(both=True), on_panel=True)

    def box(key: str, on: str) -> str:
        return _html_box(words, key, c.muted, c, on, close=words.descriptions)

    if words.descriptions:
        return (
            f"{_html_panel(page, words.ready_heading, box('ready_text', c.panel), watch, 16)}"
            f"{_html_panel(page, words.ask_heading, box('ask_text', c.panel), ask, 20)}"
        )
    return (
        f"{_html_heading(words.ready_heading, c.heading, alone=not words.ready_text)}"
        f"{box('ready_text', c.card)}{watch}"
        f'<div {_PANEL_CLASS} style="background:{c.panel};border-radius:12px;padding:20px 20px 4px;margin:8px 0 24px">'
        f"{_html_heading(words.ask_heading, c.heading, alone=not words.ask_text)}"
        f"{box('ask_text', c.panel)}{ask}</div>"
    )


def html_inbox_line(text: str) -> str:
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
        words,
        poster_src or (lambda title: title.big_poster_url if words.descriptions else title.poster_url),
        imdb_href or (lambda title: title.imdb_url),
        look.own_request_button,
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
        f"{_html_box(words, 'note', c.text, c, c.card, close=close)}"
        f"{_html_box(words, 'intro', c.muted, c, c.card, close=close)}"
        f"{_html_parts(page, titles, ready)}"
        f"{_html_box(words, 'closing', c.muted, c, c.card, close=close)}"
        f'<p style="font-size:14px;margin:0;padding-top:14px;border-top:1px solid {c.rule};color:{c.muted}">'
        f"{footer}</p>"
    )
    if words.descriptions:
        style += _POSTER_STYLE
    card = f"max-width:{_CARD_WIDTH}px;margin:0 auto;background:{c.card};border-radius:14px;{_FONT};{_NO_RESIZE}"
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
        f'<body style="margin:0;padding:16px;background:{c.page};{_FONT};{_NO_RESIZE}">'
        f"{html_inbox_line(words.inbox_line)}{body}</body></html>"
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
    html_part: Callable[[str], str | None] | None = None,
) -> EmailMessage:
    """One message with a plain-text part and an HTML part. ``from_address`` is a single address. ``to`` is one too,
    or several the caller has checked, with commas between.

    ``titles`` and ``ready`` are the ones ``words`` was made for. ``stop_url`` is this person's own link that stops
    the emails, "" when there is none. ``design`` is how it looks, None for the light style. Its
    image travels inside the message, so no mail app has to fetch it from this server.

    ``html_part`` draws the HTML in place of `html_for`, given where the image is read from ("" for none), or
    answers None to leave it to `html_for`. The plain-text part and the headers are the same either way.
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
    cid = f"cid:{picture[1:-1]}" if picture else ""
    page = html_part(linked or cid) if html_part else None
    if page is None:
        page = html_for(
            words,
            titles,
            ready,
            stop_url=stop_url,
            design=design,
            image_src=linked or cid,
            image_alt=from_name,
        )
    message.add_alternative(page, subtype="html")
    # A template of the owner's own may leave the image out, and it must not travel as a loose attachment then.
    if image and picture and cid in page:
        message.get_payload()[1].add_related(
            image.data, "image", image.subtype, cid=picture, disposition="inline", filename=f"image.{image.subtype}"
        )
    return message
