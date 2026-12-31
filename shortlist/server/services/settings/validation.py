"""Settings validation shared by the browser API and the assistant: which keys exist, what each may hold, and
the audit diff of a change. No request handling here, so services can use it without importing from `api`."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from shortlist.engine.clients.http_retry import without_url_credentials
from shortlist.engine.clients.mdblist import KNOWN_SOURCES as RATING_SOURCES
from shortlist.engine.clients.search import EXA_SEARCH_TYPES
from shortlist.engine.models import (
    COLD_STARTS,
    LANGUAGE_MODES,
    MAX_MAX_SEEDS,
    MAX_MIN_HISTORY,
    MAX_PAST_COUNT,
    MAX_RECENT_COUNT,
    MAX_REFRESH_DAYS,
    MAX_REQUEST_YEAR,
    MAX_REQUESTS_PER_RUN,
    MAX_ROW_SIZE,
    MAX_SEASON_COUNT,
    MAX_WATCHLIST_WEEKLY,
    MIN_GLOBAL_MAX_SEEDS,
    MIN_MIN_HISTORY,
    MIN_PAST_COUNT,
    MIN_RECENT_COUNT,
    MIN_ROW_SIZE,
    MIN_SEASON_COUNT,
    REQUEST_TARGETS,
    SONARR_MONITOR_MODES,
    WATCHLIST_MODES,
    is_language_code,
)
from shortlist.engine.picking.candidates import SEARCH_PROVIDERS
from shortlist.engine.picking.web_guidance import MAX_INSTRUCTIONS_CHARS
from shortlist.engine.rows.placeholders import refusal
from shortlist.engine.themes.season_names import ROW_LANGUAGES
from shortlist.logging_config import LOG_LEVELS
from shortlist.server.net_guard import BlockedUrl, check_url
from shortlist.server.schedule_defaults import DEFAULT_CRONS
from shortlist.server.scheduler import NEVER_RUNS, crontab_trigger, never_runs
from shortlist.server.services.backup import MAX_BACKUPS_CEILING
from shortlist.server.services.email.message import COUNTS as EMAIL_COUNTS
from shortlist.server.services.email.message import (
    IMAGE_POSITIONS,
    MAX_MESSAGE_CHARS,
    MAX_NOTE_CHARS,
    MAX_SECTION_CHARS,
    MAX_SUBJECT_CHARS,
    STYLES,
)
from shortlist.server.services.email.mix import KINDS as EMAIL_KINDS
from shortlist.server.services.email.providers import PROVIDERS
from shortlist.server.services.email.template import TemplateProblem
from shortlist.server.services.email.template import check as check_template
from shortlist.server.services.email.transport import MAIL_SECURITY, check_mail_host, is_mail_address, is_mail_host
from shortlist.server.services.people import names
from shortlist.server.services.rows.models import MAX_TITLE_CHARS
from shortlist.server.services.trailers.card import MAX_HEADING_CHARS, MAX_LINE_CHARS
from shortlist.server.settings_store import (
    DEFAULTS,
    EMAIL_TEMPLATE_KEYS,
    EMAIL_TEMPLATES,
    KNOWN_KEYS,
    REDACTED_PLACEHOLDER,
    SECRET_KEYS,
    SettingsStore,
)

# What a secret's before/after reads as in the audit trail. The FACT of the change is auditable
# (rule 10); the value never is, in either direction (rule 9).
_AUDIT_SECRET = "<redacted>"
# A blank secret has no value to hide, and the approver needs to know a saved key is being erased.
SECRET_CLEARED = "cleared"

# A few settings hold whole objects (`candidates.sources`). The audit wants the
# fact and the shape of a change, not a second copy of the config, so long values are summarised.
_MAX_AUDIT_VALUE_CHARS = 200


def template_summary(value: object) -> str:
    """The owner's email template for a reader who does not need its text: pages of HTML."""
    return f"{len(str(value or '')):,} characters"


def _audit_value(key: str, value: object) -> object:
    """One settings value as it may be written to the audit log."""
    if key in SECRET_KEYS:
        return _AUDIT_SECRET
    # The log says that it changed and how long it is.
    if key in EMAIL_TEMPLATE_KEYS:
        return template_summary(value)
    if key in FETCHED_URL_KEYS and isinstance(value, str):
        value = without_url_credentials(value)
    text = repr(value)
    return value if len(text) <= _MAX_AUDIT_VALUE_CHARS else f"{text[:_MAX_AUDIT_VALUE_CHARS]}… ({len(text)} chars)"


def audit_change(key: str, old: object, new: object) -> dict[str, object]:
    """The `{from, to}` entry a `settings.change` audit event carries for one key."""
    cleared = key in SECRET_KEYS and new in ("", None)
    return {"from": _audit_value(key, old), "to": SECRET_CLEARED if cleared else _audit_value(key, new)}


#: A stored secret that the current key cannot decrypt. Equal to no value, so saving over it is a change.
_UNREADABLE_SECRET = object()


def stored_value(store: SettingsStore, key: str) -> object:
    """The value a change replaces, without failing on a secret whose `secret.key` has been lost.

    Saving a replacement is how the owner recovers from that, so reading the old one must not stop it.
    """
    if key not in SECRET_KEYS:
        return store.get(key)
    value = store.readable_secret(key)
    return _UNREADABLE_SECRET if value is None else value


def settings_diff(store: SettingsStore, values: dict[str, object]) -> dict[str, dict[str, object]]:
    """Old -> new for the keys this PUT actually CHANGES, ready for the audit log.

    The settings form PUTs the whole object, so most keys arrive unchanged — recording those would
    bury the one that moved. Secrets are compared (so a key rotation still registers as a change)
    but never recorded: `_audit_value` replaces both sides before anything reaches the event.

    Must be called BEFORE the writes — afterwards the old value is gone. ``values`` are the ones to be
    stored: redacted placeholders and resets are the caller's to take out first.
    """
    changed: dict[str, dict[str, object]] = {}
    for key, new in values.items():
        old = stored_value(store, key)
        # For an off-able cron, `store.get` folds the DEFAULT in, so an ABSENT row and a STORED
        # blank both read as "" — switching the drift check off for the first time therefore looked
        # like no change at all and audited nothing. That is the one unattended job that writes
        # corrections to Plex and can delete a collection, so "who turned it off, and when" has to
        # be answerable (plex-safety rule 10).
        first_switch_off = key in DEFAULT_CRONS and new == "" and not store.has_row(key)
        if old == new and not first_switch_off:
            continue
        changed[key] = audit_change(key, old, new)
    return changed


def _bounded_int(low: int, high: int):
    """A JSON integer in range: not a float, string or bool that `int()` would quietly convert."""

    def check(value: object) -> str | None:
        if isinstance(value, bool) or not isinstance(value, int):
            return f"must be a whole number between {low} and {high}"
        return None if low <= value <= high else f"must be between {low} and {high}"

    return check


def _bounded_float(low: float, high: float):
    def check(value: object) -> str | None:
        # A real JSON number only: `float()` would quietly take `true` or "7".
        if isinstance(value, bool) or not isinstance(value, int | float):
            return f"must be a number between {low} and {high}"
        return None if low <= value <= high else f"must be between {low} and {high}"

    return check


def _url_without_credentials(value: object) -> str | None:
    """Refuse a URL carrying `user:pass@` — the value must stay safe to store and to publish.

    `searxng.url` is deliberately not a SECRET_KEY: it is returned in the clear so the owner can read
    it back, and it is recorded verbatim in the `settings.change` audit event, which is immutable and
    is exported by the support bundle. A credential in there is unrecoverable. Stripping it inside
    `SearxngClient` protects that client's error strings only — far too late for the stored value.
    """
    # Parse the value the CONSUMERS use, which is the trimmed one (`test_connection` and
    # `make_search_client` both strip). Parsing the raw string instead let a single leading space
    # smuggle a password straight through: `httpx.URL(" http://u:p@h")` sees no authority at all and
    # reports empty credentials, so the check passed and the connection still worked perfectly.
    if not isinstance(value, str):
        return "must be text"
    try:
        parsed = httpx.URL(value.strip())
    except Exception:
        return "must be a valid URL"
    if parsed.username or parsed.password:
        return (
            "must not contain a username or password. Put those in the SearXNG username and "
            "password fields, where they are encrypted"
        )
    return None


def _app_address(value: object) -> str | None:
    """A Sonarr, Radarr or Overseerr address: what `service_destination` can name, so a send can be recorded."""
    if not isinstance(value, str):
        return "must be text"
    try:
        parts = urlsplit(value.strip())
    except ValueError:  # an unclosed IPv6 bracket
        return "must be a valid URL"
    if parts.query or parts.fragment:
        return "must not have a ? or # part. Enter the app's address only, for example http://192.168.1.10:7878"
    return None


def _non_blank_row_template(value: object) -> str | None:
    """The default row's title may not be blank — a blank one collapses onto every other row.

    `render_row_name` returns "" for a blank or whitespace-only template (issue #84 — it no longer
    substitutes a name), so storing one here leaves the default row with no title at all and it stops
    being delivered to anybody. Before that change it silently retitled the row to "✨ Picked for You"
    in every library instead. Either way nothing refused it, which made the failure this guard exists
    to prevent reachable in two ordinary requests.
    """
    if value is not None and not isinstance(value, str):
        return "must be text"
    if not (value or "").strip():
        return "cannot be empty. It is the title of your default row"
    if len(value or "") > MAX_TITLE_CHARS:
        return f"must be at most {MAX_TITLE_CHARS} characters"
    return refusal(value, "global_name")


def _one_of(*allowed: str):
    def check(value: object) -> str | None:
        if str(value) in allowed:
            return None
        blank = ", or leave it blank" if "" in allowed else ""
        return f"must be one of {', '.join(a for a in allowed if a)}{blank}"

    return check


def _one_of_ints(*allowed: int):
    def check(value: object) -> str | None:
        if isinstance(value, bool) or not isinstance(value, int) or value not in allowed:
            return f"must be one of {', '.join(str(a) for a in allowed)}"
        return None

    return check


def _text_at_most(limit: int) -> Callable[[object], str | None]:
    """Free text up to ``limit`` characters (no other free-text setting caps its length yet)."""

    def check(value: object) -> str | None:
        if not isinstance(value, str):
            return "must be text"
        if len(value) > limit:
            return f"must be at most {limit} characters"
        return None

    return check


def _is_bool(value: object) -> str | None:
    # A non-empty STRING is truthy in Python, so "false" would have switched paused_all ON while the
    # UI read it as off. Only real booleans are accepted.
    return None if isinstance(value, bool) else "must be true or false"


def _is_text(value: object) -> str | None:
    return None if isinstance(value, str) else "must be text"


def _text_list(value: object) -> str | None:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return "must be a list of text values"
    return None


def _short_ids(value: object) -> str | None:
    if _text_list(value) or len(value) > 20 or any(len(item) > 40 for item in value):
        return "must be a list of at most 20 ids of at most 40 characters"
    return None


def _is_object(value: object) -> str | None:
    return None if isinstance(value, dict) else "must be an object"


def _display_language(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", value):
        return None
    return "must be a language and region code, such as de-DE or pt-BR"


def _cron(value: object) -> str | None:
    """A schedule the scheduler can read. None resets it; blank is "off" or "the built-in time" by key."""
    if value is None:
        return None
    if isinstance(value, str):
        if not value.strip():
            return None
        try:
            crontab_trigger(value.strip())
        except ValueError:
            pass
        else:
            return NEVER_RUNS if never_runs(value.strip()) else None
    return "must be a five-field cron schedule such as 0 4 * * *, or empty"


def _block_list(value: object) -> str | None:
    """TMDB ids, each bare or with its media type. Reached only by API/config today (there is no UI for it),
    which is exactly why it needs validating."""

    def valid(entry: object) -> bool:
        if isinstance(entry, dict):
            if set(entry) != {"tmdb_id", "media_type"} or entry["media_type"] not in ("movie", "show"):
                return False
            entry = entry["tmdb_id"]
        return isinstance(entry, int) and not isinstance(entry, bool)

    if not isinstance(value, list) or not all(valid(entry) for entry in value):
        return 'must be a list of TMDB ids, each a whole number or {"tmdb_id": 1, "media_type": "movie" or "show"}'
    return None


_MAX_PREFERRED_LANGUAGES = 50


def _language_codes(value: object) -> str | None:
    """A list of ISO 639-1 language codes, as TMDB reports `original_language`.

    Two letters is the whole shape TMDB uses, so anything else is a typo that would silently classify
    every title as "other" and quietly raise the bar on the entire library. An EMPTY list is legal and
    meaningful — in "only" mode it means "request nothing" — so this checks the shape, not the length.
    """
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return "must be a list of language codes"
    # Capped to match the per-row column's own `max_length=50`. Unbounded, this is a setting an owner
    # can store megabytes into, and it is read on every run — the ceiling is cheaper than the audit.
    if len(value) > _MAX_PREFERRED_LANGUAGES:
        return f"too many languages (max {_MAX_PREFERRED_LANGUAGES})"
    # A code TMDB never reports would leave "only" mode silently requesting nothing.
    bad = [v for v in value if not is_language_code(v)]
    # Only the first few are echoed: the message goes back in an error body, and repeating a large
    # rejected list there just amplifies whatever was sent. The remainder is COUNTED, or an owner
    # fixes the five they were shown and is rejected again for values the message implied were fine.
    if not bad:
        return None
    more = f" (+{len(bad) - 5} more)" if len(bad) > 5 else ""
    return f"not ISO 639-1 language codes: {bad[:5]}{more} (two letters, e.g. 'en', 'ja')"


def _optional_bounded_float(low: float, high: float):
    """A number in range, or None — where None is a MEANING, not an omission.

    `requests.min_rating_other` uses this: None means "follow min_rating + 1.5", which is the shipped
    default precisely so no fixed number of ours is imposed on anyone's server.
    """
    inner = _bounded_float(low, high)

    def check(value: object) -> str | None:
        return None if value is None else inner(value)

    return check


def _hold_exception_rating(value: object) -> str | None:
    """The rating a hold exception needs: None is off, else above 0 and at most 10.

    A bar of 0 would send every match, which is the same as having no hold, so it is refused.
    """
    if value is None:
        return None
    problem = _bounded_float(0.0, 10.0)(value)
    if problem is None and value == 0:
        return "must be above 0 and at most 10, or empty to turn the exception off"
    return problem


_MAX_HOLD_TAGS = 50
_MAX_TAG_NAME = 200


def _genre_ids(kind: str, known: frozenset[int]):
    """TMDB genre ids of one kind, each once: the settings page offers only TMDB's fixed list."""

    def check(value: object) -> str | None:
        if not isinstance(value, list) or not all(type(v) is int for v in value):
            return f"must be a list of TMDB {kind} genre ids"
        if len(set(value)) != len(value):
            return "lists a genre twice"
        unknown = [v for v in value if v not in known]
        return f"unknown TMDB {kind} genre id(s) {unknown}" if unknown else None

    return check


def _tmdb_names(noun: str):
    """``{"<TMDB id>": "<its name>"}``, as the settings page's TMDB tag or company search returns them.

    The name is stored beside the id so the page can show it without asking TMDB again; the run matches
    on the id alone.
    """

    def check(value: object) -> str | None:
        if not isinstance(value, dict):
            return f"must map TMDB {noun} ids to their names"
        if len(value) > _MAX_HOLD_TAGS:
            return f"too many {noun}s (max {_MAX_HOLD_TAGS})"
        for item_id, name in value.items():
            if not (isinstance(item_id, str) and item_id.isascii() and item_id.isdigit() and int(item_id) > 0):
                return f"{item_id!r} is not a TMDB {noun} id"
            if not isinstance(name, str) or not name.strip() or len(name) > _MAX_TAG_NAME:
                return f"{noun} {item_id} needs a name of 1-{_MAX_TAG_NAME} characters"
        return None

    return check


def _movie_genre_ids(value: object) -> str | None:
    from shortlist.engine.themes.themes import MOVIE_GENRE_IDS

    return _genre_ids("movie", MOVIE_GENRE_IDS)(value)


def _show_genre_ids(value: object) -> str | None:
    # A movie genre id is refused here even where it looks plausible (Action 28, Sci-Fi 878): shows carry
    # TMDB's TV ids instead, so it would match no show, ever, while reading as a pick.
    from shortlist.engine.requests.holds import SHOW_GENRE_IDS

    return _genre_ids("TV", SHOW_GENRE_IDS)(value)


_tmdb_tags = _tmdb_names("tag")
_tmdb_companies = _tmdb_names("company")


def _known_sources(value: object) -> str | None:
    from shortlist.engine.picking.candidates import KNOWN_SOURCES

    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return "must be a list of source names"
    unknown = [v for v in value if v not in KNOWN_SOURCES]
    return f"unknown source(s) {unknown}; valid: {sorted(KNOWN_SOURCES)}" if unknown else None


def _notify_events(value: object) -> str | None:
    from shortlist.server.services.notify import EVENTS

    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return "must be a list of event names"
    unknown = [v for v in value if v not in EVENTS]
    return f"unknown event(s) {unknown}; valid: {list(EVENTS)}" if unknown else None


#: RFC 7230 `token`: the characters an HTTP header name may contain.
_HEADER_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")


def _header_name(value: object) -> str | None:
    # Blank means "send no header", and is how the owner stops sending one without removing the webhook.
    if not isinstance(value, str) or (value and not _HEADER_NAME.fullmatch(value)):
        return "must be a header name such as Authorization or X-Api-Key (letters, digits and dashes)"
    return None


#: h11's own rule for a header value: printable ASCII, with spaces or tabs only between words.
_HEADER_VALUE = re.compile(r"[\x21-\x7e]+(?:[ \t]+[\x21-\x7e]+)*")


def _header_value(value: object) -> str | None:
    # Anything h11 refuses fails every send at 3am, and its error quotes the value back in an escaped form.
    # Empty clears it. The redacted placeholder is left to the write loop, which keeps the stored value.
    if isinstance(value, str) and (value in ("", REDACTED_PLACEHOLDER) or _HEADER_VALUE.fullmatch(value)):
        return None
    return "must be printable text with no leading or trailing spaces, e.g. Bearer abc123"


def _header_text(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 120 or not all(c.isprintable() for c in value):
        return "must be one line of at most 120 characters"
    return None


def _mail_server(value: object) -> str | None:
    if not isinstance(value, str) or (value and not is_mail_host(value)):
        return "must be a server name or IP address, without http:// or a port"
    return None


def _mail_address(value: object) -> str | None:
    if not isinstance(value, str) or (value and not is_mail_address(value)):
        return "must be one email address, such as movies@example.com"
    return None


def _one_line(longest: int) -> Callable[[object], str | None]:
    def check(value: object) -> str | None:
        if not isinstance(value, str) or len(value) > longest or "\n" in value or "\r" in value:
            return f"must be one line of at most {longest} characters"
        return None

    return check


def _text_up_to(longest: int) -> Callable[[object], str | None]:
    def check(value: object) -> str | None:
        if not isinstance(value, str) or len(value) > longest:
            return f"must be at most {longest} characters"
        return None

    return check


def _button_color(value: object) -> str | None:
    if not isinstance(value, str) or (value and not re.fullmatch(r"#[0-9a-fA-F]{6}", value)):
        return "must be a colour such as #d92b40, or empty for the standard one"
    return None


def _public_url(value: object) -> str | None:
    message = "must be an http or https address such as https://films.example.com, with no user name, ? or #"
    if not isinstance(value, str):
        return message
    url = value.strip()
    if not url:
        return None
    # It goes into an email header between <>, where a space, comma or quote would end or split the link.
    if len(url) > 500 or not url.isascii() or not url.isprintable() or any(c in url for c in ' <>",?#\\'):
        return message
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises for a port that is not a number in range
    except ValueError:
        return message
    if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
        return message
    return None


def _https_url(value: object) -> str | None:
    # A mail app may refuse a picture that is not https.
    if isinstance(value, str) and value.strip() and not value.strip().lower().startswith("https://"):
        return "must be an https address such as https://example.com/banner.jpg"
    return _public_url(value)


#: The wizard has a handful of steps; this only refuses nonsense.
_MAX_SETUP_STEP = 100

#: Settings that are free text, checked for type only.
_TEXT_KEYS = (
    "curator.agent_model",
    "curator.image_model",
    "curator.model",
    "curator.openai_base_url",
    "notify.webhook.url",
    "plex.url",
    "requests.radarr.root_folder",
    "requests.sonarr.root_folder",
    "requests.tag",
    "searxng.username",
    "tautulli.url",
)


def _email_template(email: str) -> Callable[[object], str | None]:
    """``email`` is the one it is for, as `EMAIL_TEMPLATES` names them."""
    name = EMAIL_TEMPLATES[email].name

    def wrong(value: object) -> str | None:
        if not isinstance(value, str):
            return "Enter the template as text."
        if not value.strip():
            return None
        try:
            check_template(value, email)
        except TemplateProblem as problem:
            if not name:
                return str(problem)
            line = f", line {problem.line}" if problem.line else ""
            return f"“{name}” template{line}: {problem.message}"
        return None

    return wrong


# Values the UI already constrains are checked here too: any other client can send anything, and a bad value
# reaches the engine. Every key in KNOWN_KEYS has an entry (a test holds it to that). A later entry replaces
# an earlier one.
VALIDATORS = {
    **dict.fromkeys(SECRET_KEYS, _is_text),
    **dict.fromkeys(_TEXT_KEYS, _is_text),
    **dict.fromkeys(DEFAULT_CRONS, _cron),
    # A stored value outside this range is ignored and the default kept (`services/backup.py`).
    "backup.max_keep": _bounded_int(1, MAX_BACKUPS_CEILING),
    "notifications.dismissed": _text_list,
    "dashboard.guide_hidden": _short_ids,
    "notify.webhook.enabled": _is_bool,
    "privacy.hide_shared_from_disabled": _is_bool,
    "users.auto_enable": _is_bool,
    "requests.auto_user_tag": _is_bool,
    "requests.display_language": _display_language,
    "rows.manage_shelf_order": _is_bool,
    "rows.suggest_enabled": _is_bool,
    "library.similarity": _is_bool,
    "library.ai_search": _is_bool,
    "setup.completed": _is_bool,
    "setup.state": _is_object,
    "setup.step": _bounded_int(0, _MAX_SETUP_STEP),
    "notify.webhook.events": _notify_events,
    "notify.webhook.auth_header_name": _header_name,
    "notify.webhook.auth_header_value": _header_value,
    # `candidates_pre_rank` is derived from this ceiling (2x), so the pool always clears the largest
    # legal row with headroom (a flat number equal to the ceiling would leave none).
    "row.size": _bounded_int(MIN_ROW_SIZE, MAX_ROW_SIZE),
    "row.language": _one_of(*ROW_LANGUAGES),
    "row.user_name": _one_of(*names.CHOICES),
    "runs.retention": _bounded_int(0, 24),  # months; 0 = keep forever
    "events.retention": _bounded_int(0, 24),  # months; 0 = keep forever (the default)
    "sync.watch_full_days": _bounded_int(1, 90),
    # The FLOOR (minimum seconds) between plex.tv writes. 0 = fire as fast as plex.tv accepts; the
    # client backs off adaptively on 429 (rule 6), so 0 is safe, not an "off switch" like it once was.
    "plextv.throttle_s": _bounded_float(0.0, 60.0),
    "plex.timeout_s": _bounded_int(5, 300),  # per-PMS-call timeout; read unguarded in build_context
    "run.concurrency": _bounded_int(1, 16),  # 1 = sequential; writes stay serial regardless
    "paused_all": _is_bool,
    "requests.enabled": _is_bool,
    "requests.target": _one_of(*REQUEST_TARGETS),
    "requests.watchlist_mode": _one_of(*WATCHLIST_MODES),
    "requests.watchlist_weekly": _bounded_int(1, MAX_WATCHLIST_WEEKLY),
    "trailers.clip_heading": _one_line(MAX_HEADING_CHARS),
    "trailers.clip_line": _one_line(MAX_LINE_CHARS),
    "email.enabled": _is_bool,
    "email.provider": _one_of("", *PROVIDERS),
    "email.server": _mail_server,
    "email.port": _bounded_int(1, 65535),
    "email.security": _one_of(*MAIL_SECURITY),
    "email.username": _header_text,
    "email.from_name": _header_text,
    "email.from_address": _mail_address,
    "email.when": _one_of("weekly", "fortnightly", "monthly", "custom"),
    "email.subject": _one_line(MAX_SUBJECT_CHARS),
    "email.note": _text_up_to(MAX_MESSAGE_CHARS),
    "email.standard_words": _is_bool,
    "email.ready_text": _text_up_to(MAX_NOTE_CHARS),
    "email.intro": _text_up_to(MAX_NOTE_CHARS),
    "email.public_url": _public_url,
    "email.style": _one_of(*STYLES),
    "email.button_color": _button_color,
    "email.request_button_color": _button_color,
    "email.imdb_links": _is_bool,
    "email.image_position": _one_of(*IMAGE_POSITIONS),
    "email.image_url": _https_url,
    "email.heading": _one_line(MAX_SUBJECT_CHARS),
    "email.inbox_line": _one_line(MAX_SUBJECT_CHARS),
    "email.closing": _text_up_to(MAX_MESSAGE_CHARS),
    "email.template_mode": _one_of("standard", "own"),
    "email.template": _email_template("picks"),
    "email.request_in": _one_of("plex", "overseerr"),
    "email.overseerr_url": _public_url,
    "email.day": _bounded_int(0, 6),
    "email.audience": _one_of("nobody", "chosen", "everyone"),
    "email.user_name": _one_of(*names.CHOICES),
    "email.count": _one_of_ints(*EMAIL_COUNTS),
    "email.ready_count": _one_of_ints(*EMAIL_COUNTS),
    "email.media": _one_of(*EMAIL_KINDS),
    "email.kind_labels": _is_bool,
    "email.descriptions": _is_bool,
    "email.one_of_each": _is_bool,
    "email.reasons": _is_bool,
    "email.genres": _is_bool,
    "email.ready_heading": _one_line(MAX_SECTION_CHARS),
    "email.ready_button": _one_line(MAX_SECTION_CHARS),
    "email.ask_heading": _one_line(MAX_SECTION_CHARS),
    "email.ask_button": _one_line(MAX_SECTION_CHARS),
    "email.skip_quiet": _is_bool,
    "email.on_request": _is_bool,
    "email.on_ready": _is_bool,
    **{
        f"email.{kind}_{name}": check
        for kind in ("asked", "arrived")
        for name, check in (
            ("subject", _one_line(MAX_SUBJECT_CHARS)),
            ("heading", _one_line(MAX_SUBJECT_CHARS)),
            ("note", _text_up_to(MAX_MESSAGE_CHARS)),
            ("text", _text_up_to(MAX_NOTE_CHARS)),
            ("closing", _text_up_to(MAX_MESSAGE_CHARS)),
            ("template_mode", _one_of("standard", "own")),
            ("template", _email_template(kind)),
        )
    },
    "email.arrived_button": _one_line(MAX_SECTION_CHARS),
    "requests.auto_send": _is_bool,
    "requests.hold_genres": _movie_genre_ids,
    "requests.hold_tags": _tmdb_tags,
    "requests.hold_except_companies": _tmdb_companies,
    "requests.hold_except_min_rating": _hold_exception_rating,
    "requests.hold_show_genres": _show_genre_ids,
    "requests.hold_show_tags": _tmdb_tags,
    "requests.hold_show_except_companies": _tmdb_companies,
    "requests.hold_show_except_min_rating": _hold_exception_rating,
    "candidates.sources": _known_sources,
    "llm_web.search_provider": _one_of(*SEARCH_PROVIDERS),
    "llm_web.instructions": _text_at_most(MAX_INSTRUCTIONS_CHARS),
    # Validated here as well as clamped in the client: a typo saved through the API would otherwise
    # be a 400 from Exa on every seed of every run, and the owner would see an empty row, not a bad
    # setting. The client's fallback is the second line of defence, for a value written before this.
    "exa.search_type": _one_of(*EXA_SEARCH_TYPES),
    "requests.overseerr.url": _app_address,
    "requests.radarr.url": _app_address,
    "requests.sonarr.url": _app_address,
    "searxng.url": _url_without_credentials,
    "recommendations.watched_pct": _bounded_float(0.0, 1.0),
    "recommendations.genre_avoidance": _bounded_float(0.0, 1.0),
    "recommendations.franchise": _bounded_float(0.0, 1.0),
    "recommendations.cast": _bounded_float(0.0, 1.0),
    # Bounded, and not only for tidiness. `ContextBuilder.build` consumes this with a bare
    # `float()`, so an unvalidated "30s" wedges every run and every context-building job with
    # no way back except editing the DB — and the sweep sleeps this PER CANDIDATE while holding
    # the Plex writer lock, so a large value stalls the run and everything queued behind it.
    "plex.orphan_confirm_delay_s": _bounded_float(0.0, 300.0),
    # Refresh cadence in days. 0 = frozen; the ceiling is a validation bound, not a behaviour cap —
    # a monthly or
    # quarterly row is a legitimate thing to want.
    "recommendations.refresh_days": _bounded_int(0, MAX_REFRESH_DAYS),
    "recommendations.idle_hold_days": _bounded_int(0, MAX_REFRESH_DAYS),
    "recommendations.recency": _bounded_float(-1.0, 1.0),
    "recommendations.recent_count": _bounded_int(MIN_RECENT_COUNT, MAX_RECENT_COUNT),
    "recommendations.favourite_count": _bounded_int(MIN_PAST_COUNT, MAX_PAST_COUNT),
    "recommendations.older_count": _bounded_int(MIN_PAST_COUNT, MAX_PAST_COUNT),
    "recommendations.older_lookback_years": _one_of_ints(0, 1, 3, 5),
    "recommendations.max_seeds": _bounded_int(MIN_GLOBAL_MAX_SEEDS, MAX_MAX_SEEDS),
    "recommendations.rating_source": _one_of(*RATING_SOURCES),
    # Floor of 1, not 0: at 0 nobody is ever cold, which silently disables the whole cold-start path
    # (and with it the "skip" setting below) in a way no owner would connect to this number.
    "recommendations.min_history": _bounded_int(MIN_MIN_HISTORY, MAX_MIN_HISTORY),
    "recommendations.cold_start": _one_of(*COLD_STARTS),
    "recommendations.blocked_shared_seeds": _block_list,
    "recommendations.use_plex_ratings": _is_bool,
    # Ceiling of 6 (three stars), not 10: at 10 every rated title counts as disliked and every rating
    # anyone has ever given stops seeding, which is a setting whose only use is to break the feature.
    "recommendations.dislike_threshold": _bounded_float(0.0, 6.0),
    # Above 1 only affects READ-ONLY jobs — Plex writers stay exclusive whatever this says.
    "jobs.max_parallel_readonly": _bounded_int(1, 8),
    "privacy.group_labels": _one_of("auto", "off"),
    "log.level": _one_of(*LOG_LEVELS),
    "curator.provider": _one_of("anthropic", "openai", "openai_compatible", "google", "plan", "none"),
    "requests.rating_source": _one_of(*RATING_SOURCES),
    "requests.min_rating": _bounded_float(0.0, 10.0),
    "requests.auto_min_rating": _bounded_float(0.0, 10.0),
    "requests.language_mode": _one_of(*LANGUAGE_MODES),
    "requests.preferred_languages": _language_codes,
    # Optional on purpose: None is "follow min_rating + 1.5", not "unset". See `_optional_bounded_float`.
    "requests.min_rating_other": _optional_bounded_float(0.0, 10.0),
    "requests.min_votes": _bounded_int(0, 1_000_000),
    "requests.min_demand": _bounded_int(1, 1000),
    "requests.auto_min_demand": _bounded_int(1, 1000),
    "requests.min_year": _bounded_int(0, MAX_REQUEST_YEAR),
    "requests.max_year": _bounded_int(0, MAX_REQUEST_YEAR),
    "requests.max_per_run": _bounded_int(0, MAX_REQUESTS_PER_RUN),
    "requests.overseerr.request_as_user_id": _bounded_int(0, 1_000_000),
    "requests.radarr.quality_profile_id": _bounded_int(0, 1_000_000),
    "requests.sonarr.quality_profile_id": _bounded_int(0, 1_000_000),
    # Sonarr 400s the whole add on a value outside its enum, so the typo is refused here rather than
    # discovered a fortnight later as a request that never arrived.
    "requests.sonarr.monitor": _one_of(*SONARR_MONITOR_MODES),
    "requests.season_count": _bounded_int(MIN_SEASON_COUNT, MAX_SEASON_COUNT),
    "row.name_template": _non_blank_row_template,
}


def _sent_back(key: str, value: object, stored: Mapping[str, object]) -> bool:
    """Whether ``value`` is exactly what the store holds (same type too: `True == 1`)."""
    return key in stored and type(stored[key]) is type(value) and stored[key] == value


def validate_values(
    values: dict[str, object], *, stored: Mapping[str, object] | None = None, unnamed: Collection[str] = ()
) -> None:
    """Raise 422 naming every value a setting may not hold.

    ``stored`` is what is already saved. A value sent back unchanged is accepted, so a client that echoes the
    whole settings object can still save over one bad value an older version let in. A key in ``unnamed`` is left
    off its problem, for a page that shows the sentence as it is.
    """
    held = stored or {}
    problems = [
        problem if key in unnamed else f"{key}: {problem}"
        for key, value in values.items()
        if not _sent_back(key, value, held) and (problem := _check(key, value))
    ]
    if problems:
        raise HTTPException(status_code=422, detail="; ".join(sorted(problems)))


def _check(key: str, value: object) -> str | None:
    validator = VALIDATORS.get(key)
    return validator(value) if validator else None


# Settings whose value the SERVER later fetches. Guarded as they are SAVED rather than at each
# consumer: one place to keep right, and a blocked address never reaches the store. The value names it in an error.
FETCHED_URL_KEYS = {
    "plex.url": "The Plex address",
    "tautulli.url": "The Tautulli address",
    "requests.overseerr.url": "The Overseerr address",
    "requests.radarr.url": "The Radarr address",
    "requests.sonarr.url": "The Sonarr address",
    "curator.openai_base_url": "The AI server address",
    "searxng.url": "The SearXNG address",  # fetched by the Test button and by the llm_web source on every run
    # POSTed to by `notify.send` for every event the owner chose, and by the Send-a-test button. Being an
    # outbound alert rather than an integration does not change what it is: a URL the server fetches
    # because the owner typed it.
    "notify.webhook.url": "The webhook address",
    # NB: `curator_models` fetches a server URL WITHOUT saving it, so it checks the URL itself.
    # Anything else that fetches a caller-supplied URL without going through `PUT /settings` must
    # do the same — this list is not the only door.
}


def reject_blocked_urls(values: dict[str, object]) -> None:
    """Refuse a URL the server must not fetch on the owner's behalf (SSRF — see `net_guard`).

    Narrow on purpose: private and loopback addresses stay ALLOWED, because `192.168.1.50:32400`,
    `http://plex:32400` and `http://localhost:11434` are the normal configuration for a self-hosted
    app. Only non-HTTP schemes and the cloud metadata addresses are refused.
    """
    mail = values.get("email.server")
    if isinstance(mail, str) and mail.strip():
        try:
            check_mail_host(mail.strip())
        except BlockedUrl as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    for key, name in FETCHED_URL_KEYS.items():
        value = values.get(key)
        if not value or not isinstance(value, str) or not value.strip():
            continue  # blank clears the setting — nothing to fetch
        # `notify.webhook.url` is the first key that is BOTH a fetched URL and a secret, so the
        # redacted sentinel now reaches this guard. It means "leave the stored value alone", exactly
        # as it does in the write loop — checking it as an address would
        # 422 the whole settings save every time anyone pressed Save with a webhook configured.
        if key in SECRET_KEYS and value == REDACTED_PLACEHOLDER:
            continue
        try:
            check_url(value, what=name)
        except BlockedUrl as e:
            raise HTTPException(status_code=422, detail=str(e)) from e


_PLAIN_NUMBER = re.compile(r"[0-9]+")
_ONE_A_WEEK = "An email goes once a week at most. Choose one day a week, or dates 7 days or more apart."


def _at_most_weekly(cron: str) -> bool:
    """Whether a cron leaves at least a week between two days it fires: one time, on one weekday or on dates 7 days
    apart. The web's `isAtMostWeekly`, in `web/src/lib/cron.ts`."""
    try:
        crontab_trigger(cron)
    except ValueError:
        return False
    minute, hour, day, _month, weekday = cron.split()
    if not (_PLAIN_NUMBER.fullmatch(minute) and _PLAIN_NUMBER.fullmatch(hour)):
        return False
    if weekday != "*":
        return day == "*" and re.fullmatch(r"[0-9]|[A-Za-z]{3}", weekday) is not None
    if not re.fullmatch(r"[0-9]+(,[0-9]+)*", day):
        return False
    dates = sorted({int(date) for date in day.split(",")})
    # The shortest month has 28 days.
    return all(later - date >= 7 for date, later in zip(dates, [*dates[1:], dates[0] + 28], strict=True))


def _refuse_email_more_than_weekly(store: SettingsStore, values: Mapping[str, object], resets: tuple[str, ...]) -> None:
    """422 for a change that leaves a custom email schedule firing more than once a week. A change that moves
    neither setting passes, so saved values can always be sent back."""
    keys = ("email.when", "email.send_cron")
    if not set(keys) & (set(values) | set(resets)):
        return
    saved = [store.get(key) for key in keys]
    after = []
    for key, held in zip(keys, saved, strict=True):
        # None resets a schedule, as naming it in `resets` does.
        if key in resets or (key in values and values[key] is None):
            after.append(DEFAULT_CRONS.get(key, DEFAULTS.get(key)))
        else:
            after.append(values.get(key, held))
    when, cron = after
    cron = str(cron or "").strip()
    # A blank one never sends, under "custom".
    if after != saved and when == "custom" and cron and not _at_most_weekly(cron):
        raise HTTPException(status_code=422, detail=f"email.send_cron: {_ONE_A_WEEK}")


def check_settings_change(
    store: SettingsStore, values: Mapping[str, object], resets: tuple[str, ...] = ()
) -> dict[str, object]:
    """Refuse a change that may not be saved, and return its values as they will be stored.

    Writes nothing and does no network I/O, so it can run inside a transaction. A caller that accepts addresses
    must also call `reject_blocked_urls` on the result, outside one.

    Raises:
        HTTPException: 422 for an unknown key, a key both set and reset, or a value a setting may not hold.
    """
    unknown = (set(values) | set(resets)) - KNOWN_KEYS
    if unknown:
        raise HTTPException(status_code=422, detail=f"unknown settings: {sorted(unknown)}")
    if set(values) & set(resets):
        raise HTTPException(status_code=422, detail="A setting cannot be assigned and reset in the same change.")
    stored = {key: store.get(key) for key in values if key not in SECRET_KEYS and store.has_row(key)}
    validate_values(dict(values), stored=stored, unnamed=EMAIL_TEMPLATE_KEYS)
    _refuse_email_more_than_weekly(store, values, resets)
    address = values.get("plex.url")
    if isinstance(address, str) and not address.strip() and str(store.get("plex.url") or "").strip():
        raise HTTPException(status_code=422, detail="Enter your Plex server's address.")
    checked = {
        key: value.strip() if key in FETCHED_URL_KEYS and isinstance(value, str) else value
        for key, value in values.items()
    }
    if isinstance(public_url := checked.get("email.public_url"), str):
        # Copied from the address bar it ends in the page it was copied from, and every stop link would open that.
        checked["email.public_url"] = re.sub(r"(?<!/)/settings(/[^/]*)?/*$", "", public_url.strip()).rstrip("/")
    if isinstance(overseerr_url := checked.get("email.overseerr_url"), str):
        # The same, for the pages Overseerr opens on: each title's page is added to the end. Not its /requests page,
        # which can as well be the folder a proxy serves it from.
        page = r"(?<!/)/(login|discover(/[^/]+)*|(movie|tv)/\d+)?/*$"
        checked["email.overseerr_url"] = re.sub(page, "", overseerr_url.strip()).rstrip("/")
    return checked
