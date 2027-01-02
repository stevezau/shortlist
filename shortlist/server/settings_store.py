"""Typed access to the settings table; env vars are one-time seeds migrated on first boot.

`PLEX_URL`-style env vars are read ONCE into the DB and thereafter
ignored — the DB is the source of truth. Infrastructure vars (PORT, TZ, PUID/PGID,
APP_BASE_PATH) stay live and are never persisted.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any, NamedTuple

from cryptography.fernet import InvalidToken
from loguru import logger
from sqlalchemy.orm import Session

from shortlist.engine.models import DEFAULT_DISPLAY_LANGUAGE
from shortlist.engine.themes.season_names import DEFAULT_ROW_LANGUAGE
from shortlist.server.db.models import Setting
from shortlist.server.schedule_defaults import DEFAULT_CRONS as _DEFAULT_CRONS

#: The one provider account that may sign in (`sso_store`). Private: only connect and disconnect write it.
SSO_CONNECTION_KEY = "sso.connection"

#: Where AI assistants reach this server. Private: saving it opens `/mcp`, so only the owner's browser may, through
#: its own endpoint (`assistant/routes.py`).
ASSISTANT_ADDRESS_KEY = "assistant.address"

#: The company whose AI plan the owner signed in to (`plans/connection.py`), except ChatGPT. Holds no secret.
PLAN_CONNECTION_KEY = "plans.program"

#: The newest error id the owner cleared from the Errors tab. Errors at or below it are hidden, never deleted.
ERRORS_CLEARED_KEY = "errors.cleared_through_id"

DEFAULTS: dict[str, Any] = {
    "plex.url": "",
    # Seconds between the two independent "is this row really unlabelled?" reads the sweep takes
    # before DELETING an orphan — the engine's one irreversible write. 30s is long enough to outlast
    # the transient miss this guards against (a PMS mid library-index rebuild) and costs nothing on a
    # healthy server, where no row ever reaches the second read. 0 restores back-to-back confirms.
    "plex.orphan_confirm_delay_s": 30.0,
    "tautulli.url": "",
    "tmdb.apikey": "",
    "curator.provider": "none",
    "curator.model": "",
    # The model for AI agent rows. "" = `curator.model`.
    "curator.agent_model": "",
    # The model that draws AI posters. "" = the provider's built-in one (`poster_service`).
    "curator.image_model": "",
    # Any server speaking the OpenAI API (llama.cpp, LM Studio, vLLM, LocalAI, OpenRouter): its
    # root, usually ending in /v1. Used only when curator.provider is openai_compatible.
    "curator.openai_base_url": "",
    "row.name_template": "✨ {library_name} Picked for You",  # {library_name} -> each library's own name
    "row.size": 15,
    "row.user_name": "shortlist",  # what {user} is in row names: as `email.user_name`
    "row.language": DEFAULT_ROW_LANGUAGE,  # what the seasons are called, and what AI names a row in
    # Requests (Sonarr/Radarr): ask for picks the library doesn't have yet. Off by default and
    # gated so it can never balloon a library — a title must clear BOTH thresholds, and only the
    # top N per run are ever requested. API keys live in SECRET_KEYS below (encrypted at rest).
    "requests.enabled": False,
    # Titles on people's Plex Watchlists that the server does not have (`services/requests/watchlists.py`).
    "requests.watchlist_mode": "off",
    "requests.watchlist_weekly": 5,
    # The missing-picks email (`services/email`). Off, and to nobody, until the owner chooses otherwise.
    "email.enabled": False,
    "email.server": "",
    "email.port": 587,
    "email.security": "starttls",  # starttls | tls | none
    # A `services/email/providers` id. "" with a saved `email.server` is a hand-typed one.
    "email.provider": "",
    "email.username": "",
    "email.from_name": "",
    "email.from_address": "",
    "email.when": "weekly",  # weekly | fortnightly | monthly (the first) | custom (`email.send_cron` alone)
    "email.day": 4,  # Monday is 0
    "email.audience": "nobody",  # nobody | chosen | everyone
    "email.user_name": "username",  # username | shortlist (`services/people/names`); `users.shown_name` beats both
    "email.count": 3,  # titles the server lacks; 0 leaves them out
    "email.ready_count": 0,  # titles from their own rows, ready to watch; 0 leaves them out
    "email.request_in": "plex",  # plex | overseerr: where the button of a title the server lacks goes
    "email.overseerr_url": "",  # where people open Overseerr; `requests.overseerr.url` is often a local address
    "email.one_of_each": False,  # with both kinds, a part of two or more holds a movie and a show
    "email.reasons": True,  # each title says why it was picked
    "email.genres": True,  # each title says its genres
    "email.ready_heading": "",  # the owner's words for the two headings and buttons; "" is the standard ones
    "email.ready_button": "",
    "email.ask_heading": "",
    "email.ask_button": "",
    "email.skip_quiet": False,  # leave out whoever watched nothing since their last email
    "email.descriptions": False,  # each title says what it is about, in a sentence or two
    "email.kind_labels": False,  # each title says whether it is a movie or a show, in an email that holds both
    "email.media": "both",  # both | movie | show: the kinds of title an email holds
    "email.subject": "",  # {user} is the person's name; "" writes the subject from the titles
    "email.note": "",  # the owner's own message, above the standard words
    "email.standard_words": True,  # False writes nothing for a box left empty, and no opening line
    "email.ready_text": "",  # the owner's words over the titles ready to watch; "" is the standard words
    "email.intro": "",  # how to ask for a title, in the owner's words; "" is the standard words
    "email.public_url": "",  # where this Shortlist is reached from outside; "" leaves the stop link out
    "email.style": "light",  # light | dark
    "email.button_color": "",  # #rrggbb; "" is the style's own
    "email.request_button_color": "",  # #rrggbb, for the button of a title to request; "" is the style's own
    "email.imdb_links": True,  # each title has its IMDb and Rotten Tomatoes scores, and links to them
    "email.image_position": "full",  # full (a banner) | left | center | right (a logo)
    "email.image_url": "",  # where the image is online; "" puts it inside each message
    "email.heading": "",  # the owner's own headline, where {user} is the person's name; "" is the standard one
    "email.inbox_line": "",  # what an inbox shows after the subject; "" leaves it to the start of the email
    "email.closing": "",  # the owner's own last words, under the titles
    "email.template_mode": "standard",  # standard | own: which look the email has
    "email.template": "",  # the owner's own HTML template (`services/email/template.py`)
    # Emails about a title someone added to their Watchlist (`services/email/news.py`), sent whatever `enabled` says.
    "email.on_request": False,
    "email.on_ready": False,
    # What each of the two says, "asked" when the request came in and "arrived" when it is ready to watch
    # (`services/email/request_emails.py`). "" is the standard words.
    "email.asked_subject": "",
    "email.asked_heading": "",
    "email.asked_note": "",
    "email.asked_text": "",
    "email.asked_closing": "",
    "email.asked_template_mode": "standard",
    "email.asked_template": "",
    "email.arrived_subject": "",
    "email.arrived_heading": "",
    "email.arrived_note": "",
    "email.arrived_text": "",
    "email.arrived_button": "",  # "" is `email.ready_button`, or the standard one
    "email.arrived_closing": "",
    "email.arrived_template_mode": "standard",
    "email.arrived_template": "",
    # The two lines the clip shows; "" is the standard one (`services/trailers/card.py`).
    "trailers.clip_heading": "",
    "trailers.clip_line": "",
    # The weekly check that offers changes to the rows (`services/suggestions`).
    "rows.suggest_enabled": True,
    # WHERE a request is filed. "arr" posts to Radarr/Sonarr directly (the original route, and still
    # the default so no existing install changes behaviour). "overseerr" hands the title to
    # Overseerr/Jellyseerr and lets IT drive the download apps — its quality profile, its root
    # folder, its approval. The two are exclusive; see `build_requests`.
    "requests.target": "arr",
    "requests.overseerr.url": "",
    # Which Overseerr account the request is filed as. 0 = the API key's own (admin) account, which
    # normally auto-approves. Point it at an account without auto-approve to get a second approval
    # gate inside Overseerr. Shortlist never creates the account — it is chosen from the ones there.
    "requests.overseerr.request_as_user_id": 0,
    "requests.radarr.url": "",
    "requests.radarr.quality_profile_id": 0,
    "requests.radarr.root_folder": "",
    "requests.sonarr.url": "",
    "requests.sonarr.quality_profile_id": 0,
    "requests.sonarr.root_folder": "",
    # How much of a show Sonarr monitors when Shortlist adds it — Sonarr's own Add Series "Monitor"
    # choice, passed through. "all" is Sonarr's default.
    "requests.sonarr.monitor": "all",
    "requests.season_count": 1,
    "requests.rating_source": "tmdb",  # tmdb (no setup) | imdb | trakt | tomatoes | metacritic (via MDBList)
    "requests.min_rating": 7.0,  # rating floor on the chosen source
    # How the request gate treats a title's original language. "any" is what every build before this
    # setting did and stays the default, so an upgrade changes nothing until an owner picks otherwise.
    "requests.language_mode": "any",  # any | prefer | only
    "requests.preferred_languages": ["en"],  # ISO 639-1 codes; the value "any" mode simply never reads
    # None = follow `requests.min_rating` + 1.5 (engine `OTHER_LANGUAGE_BAR_GAP`). Deliberately not a
    # number: a fixed default would encode OUR taste, where following the owner's own floor tracks
    # theirs — a permissive 6.0 server starts at 7.5 and a strict 8.0 one at 9.5.
    "requests.min_rating_other": None,
    "requests.min_votes": 100,  # vote-count floor on the chosen source
    "requests.min_demand": 1,  # a title must be wanted by at least this many distinct people
    "requests.min_year": 0,  # 0 = no lower bound; else only titles from >= this year (shows: first-air year)
    "requests.max_year": 0,  # 0 = no upper bound; else only titles from <= this year (shows: first-air year)
    "requests.max_per_run": 5,  # hard cap on titles auto-requested per run, total
    # Hybrid tier: titles clearing these higher bars auto-send; the rest queue for manual approval.
    "requests.auto_send": True,  # False = fully manual (every qualifying title waits for approval)
    # TMDB movie genre ids / tag ids ({"id": name}) never requested automatically: they wait in the inbox.
    # Unprefixed because they predate the show picks: they are, and stay, the MOVIE picks.
    "requests.hold_genres": [],
    "requests.hold_tags": {},
    # ...unless made by one of these TMDB companies ({"id": name}) or rated at least this (None = off).
    "requests.hold_except_companies": {},
    "requests.hold_except_min_rating": None,
    # The same four for shows, with TMDB's TV genre ids. Empty by default, so an upgrade holds no show.
    "requests.hold_show_genres": [],
    "requests.hold_show_tags": {},
    "requests.hold_show_except_companies": {},
    "requests.hold_show_except_min_rating": None,
    "requests.auto_min_demand": 3,  # auto-send only titles wanted by at least this many people
    "requests.auto_min_rating": 8.0,  # ...and rated at least this high on the chosen source
    "requests.tag": "shortlist",  # tag applied to every title Shortlist adds ("" = no tag)
    # Also tag each request with the WANTING PERSON'S slug, so the owner can tell in Sonarr/Radarr
    # who a title was added for. Off by default; a row may override it either way.
    "requests.auto_user_tag": False,
    "requests.display_language": DEFAULT_DISPLAY_LANGUAGE,  # what request cards are shown in; matches nothing
    # (per-row schedules replaced the old global `schedule.cron` — each row carries its own cron on
    # the collections table; see Collection.schedule and shortlist/server/scheduler.py)
    # Master switch for Shortlist touching the Recommended-shelf ORDER. False -> never reorder the
    # shelf (a co-managing tool like agregarr/Kometa owns the order). Default on.
    "rows.manage_shelf_order": True,
    # How many months of run history to keep. After each run, anything older is auto-pruned (runs +
    # per-user traces are deleted; picks are kept so the dashboard's lifetime metrics survive).
    # 0 = keep everything forever.
    "runs.retention": 3,
    # How many months of the audit trail (`events`) to keep. 0 = forever, and that is the default:
    # "what changed on whose share at 03:31" (plex-safety rule 10) is the one record an operator may
    # want long after the run detail around it is gone.
    "events.retention": 0,
    # How often, in days, a watch sync also runs the dead-library sweep: dropping cached watches of libraries
    # removed from Plex. It acts on one answer from the server, so it stays rare. It gates nothing else: every
    # sync reads each library in full (issue #108), so un-watches and pick credit follow the next sync.
    "sync.watch_full_days": 7,
    # (the schedulable crons are added below, derived from schedule_defaults.DEFAULT_CRONS)
    "backup.max_keep": 10,  # how many backups to retain
    # How many read-only jobs may run at once. Jobs that WRITE to Plex/plex.tv are always exclusive
    # and never overlap a run — share-filter writes are read-modify-write merges, so two at once lose
    # one of them (plex-safety rule 3). Dial to 1 if a PMS complains about the concurrency.
    "jobs.max_parallel_readonly": 3,
    # Notification ids the owner dismissed. Each id encodes its state (run id / version), so the same
    # alert stays hidden but a new failure or a newer release surfaces again. Capped to the newest 100.
    "notifications.dismissed": [],
    # Ids of the "Get more from Shortlist" items the owner hid on the Dashboard.
    "dashboard.guide_hidden": [],
    # The newest error the owner cleared from Activity, Errors (services/audit.py). 0 = nothing cleared.
    ERRORS_CLEARED_KEY: 0,
    # Send the bell's alerts to a webhook as well. Opt-in, off by default: an unasked-for outbound
    # POST from a self-hosted tool is not a default anyone should inherit. The address itself is a
    # SECRET_KEY below: it is a bearer token in a URL.
    "notify.webhook.enabled": False,
    "notify.webhook.url": "",
    # Which events go out (services/notify.py EVENTS). The default is what an owner cannot see before
    # their next login: a run that failed for someone or everyone, and a live privacy exposure.
    "notify.webhook.events": ["run.partial", "run.failed", "privacy.exposure"],
    # An optional header sent with every POST, for receivers that authenticate (ntfy, Gotify, n8n).
    # Sent only when the value is set; the value is a SECRET_KEY.
    "notify.webhook.auth_header_name": "Authorization",
    "notify.webhook.auth_header_value": "",
    # Which candidate sources feed recommendations (engine/picking/candidates.py). More = wider recall.
    "candidates.sources": ["tmdb_similar", "tmdb_discover", "library_similar"],
    # Work out on this server which titles in the libraries are alike (`library_similar`). Off makes no vectors;
    # the searchable copy of the libraries is kept either way.
    "library.similarity": True,
    # The owner's AI reads each search of the Library page first. It is sent what was typed, so it is theirs to turn on.
    "library.ai_search": False,
    # Which backend the web-search (llm_web) source searches with. Exactly one, always:
    #   'native'  — the curator provider's own web-search tool (Claude/GPT/Gemini only)
    #   'exa'     — the hosted Exa search API
    #   'searxng' — the owner's own SearXNG instance. Self-hosted metasearch: no vendor account, key
    #               or per-search bill, though it still FORWARDS each query to real engines
    #               (Google/Brave/DDG), so it is not an air-gapped path.
    #   'keenable' — the hosted Keenable search API. Snippets only, like SearXNG, so it needs a curator.
    #               Works with no key at a rate-limited public endpoint; `keenable.apikey` is optional.
    #               Keenable logs the query and IP either way (docs.keenable.ai/data-privacy).
    # Either external works with every provider and is the only kind a local Ollama model can use.
    # Only native or one external provider: a union of both ('auto') was dropped because owners could
    # not tell what it was doing. Migration 0063 pins existing installs to what they were really using.
    "llm_web.search_provider": "native",
    # Owner's own guidance for AI web search (#138). It REPLACES the built-in guidance on every row without
    # its own instructions, and rows set to "add" append theirs after it. "" = the built-in wording.
    "llm_web.instructions": "",
    # Self-hosted SearXNG for the llm_web source. Its JSON API must be enabled — a stock instance
    # ships `search.formats: [html]` and answers `format=json` with a 403. Username/password are for
    # a reverse proxy in front of it (SearXNG itself has no auth); the password is a SECRET_KEY.
    "searxng.url": "",
    "searxng.username": "",
    # How hard Exa works on each search, and what it costs. Measured on two seeds: `deep-lite` found 47
    # and 36 TMDB-resolvable titles for $0.012 a search, where `auto` found 13 and 8 for $0.007 — and
    # once returned nothing at all from 26k characters of page text. `deep-lite` is the default despite
    # costing more because the cheap modes are erratic, and every search is cached 7 days and shared
    # across the whole roster.
    "exa.search_type": "deep-lite",
    # Cap on already-finished titles in a row, as a fraction: 0.0 = all fresh (default), 1.0 = no
    # filtering, in between = at most that share of the row may be things already watched. Per-row.
    "recommendations.watched_pct": 0.0,
    # The REFRESH CADENCE in days, not a nightly shuffle: 0 = never refresh once built (a frozen,
    # pinned row), 1 = rebuild every night, N = every N days. On a refresh night the strongest
    # ~two-thirds stay and the weakest third is swapped for new picks; on every other night the row is
    # reused unchanged (no re-curation, no Plex write). Per-row overridable.
    #
    # 8 rather than 7 because 8 is exactly what the old `recommendations.freshness` default of 0.5
    # resolved to, and migration 0065 must not shift the cadence of a server that never set it.
    "recommendations.refresh_days": 8,
    # The other half of the cadence: how long a row may wait when the person it belongs to has
    # watched NOTHING since it was last built. 0 (the default, and every existing install) = off, so
    # a row rebuilds on its cadence whatever they have been doing. Set to N and a row due tonight is
    # held instead — no re-pick, no Plex write — until either they watch something or the row turns
    # N days old, whichever comes first. Per-row overridable.
    #
    # The ceiling is what makes this a hold rather than a freeze, and it is not optional: the row
    # nobody watches is the one that most needs to look different next time they open Plex, so
    # "inactive" must never mean "frozen for ever" (issue #109). It saves Plex writes, not AI tokens
    # — the candidate gather runs above the refresh decision on every path, at every cadence.
    "recommendations.idle_hold_days": 0,
    # How much a title's RELEASE DATE counts when ranking it: 0.0 = ignore age, 1.0 = every ~8 years
    # of age halves a title's weight. A weight, never a filter — an old title is only asked to be a
    # better match. Distinct from the cadence above, which is HOW OFTEN a row rebuilds, not which
    # titles win when it does.
    # 0.5 = "leans towards recent releases", the phrasing the UI uses for this value. NOT 0.0:
    # age-blind is not neutral, it is the status quo, and the status quo is a pool of mostly-old
    # candidates deciding the row. This default applies to EVERY install, existing servers
    # included — the pin migrations were dropped deliberately (owner decision, 2026-08-11), because
    # a default that means one thing on a new server and another on an old one is two products.
    # Nothing is rewritten at upgrade: a row adopts it on its next refresh night.
    "recommendations.recency": 0.5,
    # OFF for everyone, including existing installs. `recency` above is seeded to 0.5 on purpose;
    # that was a deliberate product call and is not a precedent for turning a new signal on for
    # people who never asked for it.
    "recommendations.genre_avoidance": 0.0,
    # Both OFF by default, like genre_avoidance above and for the same reason.
    "recommendations.franchise": 0.0,
    "recommendations.cast": 0.0,
    # How many of a person's most recent watches the web-search source searches per row (one cached
    # Exa search each). Row-overridable. Fewer = tighter/cheaper; the DbCache dedups shared titles.
    "recommendations.recent_count": 10,
    # The history mix (#152): how many long-time favourites and older watches the web search looks up on top
    # of the recent ones. 0 = none, which is how it behaved before. Row- and person-overridable.
    "recommendations.favourite_count": 0,
    "recommendations.older_count": 0,
    # Older watches must be newer than this many years; 0 = any time. Server level only.
    "recommendations.older_lookback_years": 0,
    # How many watched titles SEED a row — what every source searches from, not just the web one.
    # Row-overridable, and the row is where a deliberately narrow value belongs: the floor here is 5
    # because a server-wide 1 or 2 would starve every movies-and-TV row of one of its media types.
    "recommendations.max_seeds": 30,
    # Which service's score a row ordered by "Highest rated" sorts on. "tmdb" needs no setup and is
    # already on every candidate; the rest come from MDBList (one cached lookup per title, shared by
    # every row and user) and need `requests.mdblist.apikey` — without it, ordering falls back to TMDB.
    "recommendations.rating_source": "tmdb",
    # How many watched titles someone needs before Shortlist recommends FROM their taste rather than
    # falling back to the server's top-rated titles. Was welded to the engine default (10) and
    # unreachable; owners of small or new servers legitimately want it lower.
    "recommendations.min_history": 10,
    # What someone below that threshold gets: "popular" (a row of the server's highest-rated titles)
    # or "skip" (no row at all, and any row they already have is removed). Row-overridable — a
    # `{top_seed}` row is the one most worth skipping, since it has no seed to name itself after.
    # Default "popular" is the pre-1.1 behaviour, so upgrading never silently removes a row.
    "recommendations.cold_start": "popular",
    # TMDB ids that must never seed a SHARED row. Separate from each person's own blocked seeds on
    # purpose: a shared row is public, so letting one person's block reshape what everyone sees would
    # make an individual preference into a server-wide edit nobody else can see or undo.
    "recommendations.blocked_shared_seeds": [],
    # When on (default), a title someone rated low in Plex stops being used to find similar things
    # for them. It rides on the watched read the sync already makes, so it costs nothing, and a title
    # nobody rated is untouched — which on a real server is 99.7% of watches. Deliberately NOT
    # row-overridable: a rating is a fact about a person, not about one of their rows.
    "recommendations.use_plex_ratings": True,
    # The 0..10 Plex rating at or below which that happens. 2 = one star, which is also where a
    # thumbs-down lands. Capped at 6 by the validator: above three stars "disliked" stops being a
    # fair reading, and 10 would suppress every rated title at once.
    "recommendations.dislike_threshold": 2.0,
    # When on (default), disabling a user hides EVERY shared row from them too (even public "Popular on
    # this server" rows), so a disabled user sees nothing from Shortlist. Off = disabled users still see
    # public shared rows like any other account with library access.
    "privacy.hide_shared_from_disabled": True,
    # Off: someone who joins the Plex server waits for the owner to switch them on. On: they are saved switched
    # on. Only people not saved yet are affected.
    "users.auto_enable": False,
    # "auto": private rows carry group labels and share filters are trimmed to a few group excludes. "off" stops
    # claims, backfill and trim, and the merge re-adds every person's exclude. Switching it queues a privacy sync.
    "privacy.group_labels": "auto",
    # How long (seconds) to wait on a single PMS call before giving up and retrying. Reads are near-
    # instant on a LAN, but rebuilding a big library's collection (a TV row on a large server) legitimately
    # takes 15-20s+, so too low a value times those out and forces a wasteful retry. 20 proved too tight
    # for large TV libraries (a large production server, 2026-07-20: legit writes at 19.9s, many ERR at
    # 20.0s then retried); 45 gives headroom while still failing a truly-stalled call. Raise it if big
    # writes still time out. Advanced.
    "plex.timeout_s": 45,
    "plextv.throttle_s": 0.0,  # FLOOR between plex.tv writes; 0 = as fast as plex.tv accepts (adaptive 429 backoff)
    # How many users a run processes concurrently. Only their reads + AI curation overlap; every Plex
    # and plex.tv write stays strictly serial. 1 = fully sequential; higher = faster big runs at the
    # cost of more concurrent load on Plex + the AI provider. 4 is a safe default.
    "run.concurrency": 4,
    # Console/file log verbosity for the container. DEBUG (the default, so `docker logs` narrates a
    # run in full out of the box) surfaces per-source candidate counts, AI request/response with
    # tokens+latency, HTTP call timing, cache hits and throttle waits; TRACE adds the full prompts;
    # INFO trims to the stage narration. Live-changeable in Settings → Diagnostics.
    "log.level": "DEBUG",
    "paused_all": False,  # The pause-all switch: stop all scheduled + manual runs without disabling users
    "setup.completed": False,
    "setup.step": 0,
    "setup.state": {},
    # Support Mode's expiry, as an ISO timestamp ("" = off). The diagnostics surface refuses every
    # tool until this is in the future, and it lapses on its own.
    #
    # Listed here for the DEFAULT and for documentation only — it is also in PRIVATE_KEYS, which
    # keeps it out of `KNOWN_KEYS` and therefore out of `PUT /api/settings`. Without that, the mode
    # was settable as an ordinary setting: a write of a far-future timestamp switched every tool on
    # with no `support.enable` event and no 24h lapse, defeating both halves of the boundary. A
    # settings restore or a stray Settings-page save could do it by accident.
    "support.enabled_until": "",
}

# Every schedulable cron ships BLANK, meaning "use the built-in default". The expressions themselves
# live in exactly one place — `schedule_defaults.DEFAULT_CRONS` — and are NOT copied here: a second copy is
# what let the drift check be documented as off-by-default for months while it ran nightly. Deriving
# the keys also means a cron added there is automatically accepted by `PUT /api/settings`, whose
# allowlist is built from this dict.
#
# The scheduler resolves a cron from the stored value, never through these defaults, because a stored blank
# and an absent row must stay distinguishable: for the schedules in `scheduler._OFF_ABLE` a stored blank
# means OFF, while an absent row means the built-in time. So the effective schedule is
# `scheduler.effective_cron`, not this default.
DEFAULTS.update({key: "" for key in _DEFAULT_CRONS})

# Secrets are stored Fernet-encrypted under these keys (never in the clear, never logged).
SECRET_KEYS = {
    "plex.token",
    "email.password",
    "email.microsoft",  # the Microsoft sign-in: refresh token, address, when (`services/email/microsoft`)
    "chatgpt.connection",  # the ChatGPT plan's token set, as JSON (`services/chatgpt/tokens`)
    "tautulli.apikey",
    "tmdb.apikey",  # was the ONE api key stored in the clear — and returned unredacted by all_public()
    "curator.api_key",
    "requests.overseerr.apikey",
    "requests.radarr.apikey",
    "requests.sonarr.apikey",
    "requests.mdblist.apikey",  # MDBList key for IMDb/Trakt/RT/Metacritic rating gating
    "trakt.client_id",
    "exa.apikey",  # Exa web-search API key for the llm_web source
    "searxng.password",  # reverse-proxy password guarding a self-hosted SearXNG
    "keenable.apikey",  # optional Keenable web-search API key for the llm_web source
    "api.token",  # our own programmatic API token (encrypted at rest so the owner can reveal it)
    # A Discord/Slack webhook address IS a bearer token — anyone holding the URL can post to that
    # channel — so it is encrypted at rest and redacted on read like any other credential, even
    # though it looks like a mere address.
    "notify.webhook.url",
    # A bearer token or API key for the webhook's receiver.
    "notify.webhook.auth_header_value",
    "sso.client_secret",
}

#: What the watchlist read remembers between passes: who could not be read and what it already filed.
WATCHLIST_STATE_KEY = "watchlists.state"

#: Whether the Titles to ask for row is on, its folder and libraries, and what the last pass did (`services/trailers`).
TRAILERS_STATE_KEY = "trailers.state"

#: When each person was last sent a missing-picks email, so none goes twice (`services/email/sender.py`).
EMAIL_STATE_KEY = "email.state"

#: Earlier versions of ``email.template``, newest first, as ``{saved_at, template}``.
EMAIL_TEMPLATE_VERSIONS_KEY = "email.template_versions"


class EmailTemplateKeys(NamedTuple):
    """The settings of one email's own template."""

    mode: str
    template: str
    versions: str
    #: What a refused save calls the email. The picks email's mistakes are named by line alone.
    name: str = ""


#: The owner's own templates, by which email each is for (`services/email/sender.py`, `request_emails.py`).
EMAIL_TEMPLATES = {
    "picks": EmailTemplateKeys("email.template_mode", "email.template", EMAIL_TEMPLATE_VERSIONS_KEY),
    "asked": EmailTemplateKeys(
        "email.asked_template_mode",
        "email.asked_template",
        "email.asked_template_versions",
        "We got your request",
    ),
    "arrived": EmailTemplateKeys(
        "email.arrived_template_mode",
        "email.arrived_template",
        "email.arrived_template_versions",
        "Ready to watch",
    ),
}
#: The settings that hold a whole template: pages of HTML, which a log or an assistant is not shown.
EMAIL_TEMPLATE_KEYS = frozenset(keys.template for keys in EMAIL_TEMPLATES.values())

#: The names the owner gave the built-in seasons, by slug (`services/themes/season_catalogue.py`).
SEASON_NAMES_KEY = "seasons.names"

#: When the owner last ran a real uninstall. While it is set and no row is switched on, a privacy sync adds no
#: group exclude back into the filters the uninstall restored.
UNINSTALLED_AT_KEY = "uninstall.started_at"

#: True from just before a share-filter write until the flush that makes Plex apply it (`db.adapters.DbFlushDebt`).
FILTER_FLUSH_OWED_KEY = "privacy.filter_flush_owed"

#: ``{"on": n, "off": n}``: the new people `services.people.new_person` saved and no `person.joined` check has read.
PEOPLE_JOINED_KEY = "notify.webhook.people_joined"

# Keys stored server-side but NEVER returned by all_public() and never writable via the generic
# settings PUT — they are managed only through their own dedicated endpoints (here: the API token and
# its metadata). `api.token` is ALSO in SECRET_KEYS so it's encrypted at rest; being private keeps it
# out of the general settings response and the PUT allowlist regardless.
# `api.token_hash`/`api.token_hint` are tombstones: an earlier hash-only version persisted them as
# NON-secret keys. They're also deleted on boot (see LEGACY_KEYS).
PRIVATE_KEYS = {
    EMAIL_STATE_KEY,
    # Written by a save of a template, read by `GET /api/email/template`. Ten templates would swamp every settings
    # answer.
    *(keys.versions for keys in EMAIL_TEMPLATES.values()),
    # Only the Microsoft sign-in writes it (`api/email.py`).
    "email.microsoft",
    # The ChatGPT plan (`services/chatgpt`): consent and which account is signed in must never come from a
    # generic settings write or an assistant.
    "chatgpt.connection",
    "chatgpt.client",
    "chatgpt.host_id",
    "chatgpt.model",
    # Every other company's plan (`services/plans`), for the same reason.
    PLAN_CONNECTION_KEY,
    FILTER_FLUSH_OWED_KEY,
    WATCHLIST_STATE_KEY,
    TRAILERS_STATE_KEY,
    # Only the seasons API writes it: it checks that no other season or row has the name.
    SEASON_NAMES_KEY,
    "api.token",
    "api.token_created_at",
    "api.token_hash",
    "api.token_hint",
    UNINSTALLED_AT_KEY,
    # Not a secret, but must never be writable through the generic settings PUT: it is Support Mode's
    # own gate, and the whole point is that switching it on is audited and self-reversing. Its three
    # dedicated endpoints (`/support/status|enable|disable`) are the only way in.
    "support.enabled_until",
    # The playback listener's own health. Facts it observes about itself, not preferences anyone sets:
    # `watch.stream_down_since` is what raises a NON-dismissable alert, so a settings write that could
    # clear it would be a way to silence exactly the warning that must not be silenceable.
    "watch.stream_connected_at",
    "watch.stream_down_since",
    # Which release notes the owner has closed (`whats_new.py`). Only the dialog's own endpoint moves
    # it, and only forwards: a generic write could mark a release read before anyone saw it.
    "app.release_notes_seen",
    # The newest error cleared from the Errors tab. Only its own endpoint moves it, and only up: a generic
    # write could hide errors nobody has seen.
    ERRORS_CLEARED_KEY,
    # What the webhook sender remembers so it does not repeat itself (services/notify.py). A generic
    # write could re-arm or silence an alert, so nothing but the sender moves them.
    "notify.webhook.privacy_sent_at",
    "notify.webhook.requests_seen",
    PEOPLE_JOINED_KEY,
    "notify.webhook.update_sent",
    # Single sign-on (`api/sso.py`). These decide who may sign in, so a generic write must never reach them.
    "sso.name",
    "sso.issuer",
    "sso.client_id",
    "sso.client_secret",
    SSO_CONNECTION_KEY,
    ASSISTANT_ADDRESS_KEY,
    # Bookkeeping the sync and the first boot keep for themselves (`services/watching/sync.py`,
    # `services/watching/events.py`, `seed_from_env`).
    "report.watch_synced_at",
    "report.watch_full_at",
    "setup.env_seeded",
    "sync.history_cursor",
}

#: Every key the settings API accepts and the catalogue must describe.
KNOWN_KEYS = (set(DEFAULTS) | SECRET_KEYS) - PRIVATE_KEYS

#: What a client is shown in place of a stored secret, and sends back to mean "leave it as it is".
REDACTED_PLACEHOLDER = "•••••"

# Dropped keys purged from the settings table on boot, so stale rows don't linger.
#
# A dropped secret stays listed here even after a migration deletes it: a database restored from an older
# backup still carries the row, and the retired credential should not stay in it.
LEGACY_KEYS = {
    "api.token_hash",
    "api.token_hint",
    # Dropped with issue #108: every sync reads each library in full, so there was nothing left for
    # it to switch off. Its `false` path bypassed the cache entirely, which also stopped
    # `watched_titles` being refreshed — the user page's watched list went stale while the setting
    # read like it was making reads MORE thorough.
    "sync.watch_incremental",
    "requests.omdb.apikey",
    "staleness_runs",
    "agregarr.url",
    "agregarr.apikey",
    # Shelf placement lives on each row (`Collection.hub_anchor`).
    "rows.hub_anchor",
    # Migration 0129 moved its value to `curator.openai_base_url`.
    "curator.ollama_url",
    # Written by earlier releases' user sync and read by nothing.
    "report.users_synced_at",
}

ENV_SEEDS = {
    "PLEX_URL": "plex.url",
    "PLEX_TOKEN": "plex.token",
    "TAUTULLI_URL": "tautulli.url",
    "TAUTULLI_APIKEY": "tautulli.apikey",
    "TMDB_APIKEY": "tmdb.apikey",
    "LOG_LEVEL": "log.level",
}


_UNSET = object()

# A Fernet token is base64url(0x80 || timestamp(8) || IV(16) || ciphertext || HMAC(32)), so the
# smallest possible one decodes to 57 bytes and every one starts with the version byte 0x80.
# Cryptography's spec: https://github.com/fernet/spec/blob/master/Spec.md
_FERNET_VERSION_BYTE = 0x80
_FERNET_MIN_BYTES = 57


class UnreadableSecret(InvalidToken):
    """A stored credential this `secret.key` cannot decrypt. The app answers 409 naming the setting."""

    def __init__(self, key: str) -> None:
        super().__init__(f"The saved {key} can't be read with this secret.key. Enter it again in Settings.")
        self.key = key


def _looks_like_fernet_token(value: str) -> bool:
    """Whether `value` is SHAPED like a Fernet token, regardless of which key would decrypt it.

    This is the only way to tell "encrypted with a key we have lost" from "never encrypted at all":
    both raise an identical, message-less `InvalidToken` when decryption is attempted, so the
    exception carries no information to branch on. Getting that wrong overwrote real credentials
    (see `encrypt_plaintext_secrets`). Shape is checked instead, and it is checked conservatively —
    a false "yes" only means a plaintext value is left alone and reported, while a false "no" would
    destroy a credential.
    """
    try:
        raw = base64.urlsafe_b64decode(value.encode())
    except Exception:  # not even base64url — a bare API key, so genuinely plaintext
        return False
    return len(raw) >= _FERNET_MIN_BYTES and raw[0] == _FERNET_VERSION_BYTE


#: The ``curator.provider`` value for the AI plan the owner signed in to (`services/plans`).
PLAN_PROVIDER = "plan"
#: What belongs to one AI provider. A plan has its own model and needs no key or address.
_PROVIDER_ONLY_KEYS = ("curator.model", "curator.agent_model", "curator.api_key", "curator.openai_base_url")


def put_plan_in_use(store: SettingsStore) -> None:
    """Make the signed-in plan the AI, in the caller's transaction."""
    store.set_in_transaction("curator.provider", PLAN_PROVIDER)
    for key in _PROVIDER_ONLY_KEYS:
        store.set_in_transaction(key, "")


class DetachedSettings:
    """`SettingsStore.get` for code that goes on to call the network: each read has its own session.

    A store built on an open session holds that database connection for as long as the call takes.
    """

    def __init__(self, sessions: Callable[[], Session], secret_box=None, *, state=None):
        """``state`` is the app's, for a caller that may need the AI plan."""
        self._sessions = sessions
        self._secrets = secret_box
        self.state = state

    def get(self, key: str, default: Any = None) -> Any:
        """`SettingsStore.get`."""
        with self._sessions() as session:
            return SettingsStore(session, self._secrets).get(key, default)


class SettingsStore:
    def __init__(self, session: Session, secret_box=None):
        self._session = session
        self._secrets = secret_box

    @property
    def secret_box(self):
        """The box this store reads secrets with, for a helper that needs a store of its own."""
        return self._secrets

    @staticmethod
    def _unwrap(row: Setting, key: str) -> Any:
        """The stored value, or `_UNSET` when the row is not the `{"v": ...}` shape every write uses.

        A row that is somehow not that shape — a hand-edited database, a half-written migration, a
        future format — must read as "unset" and fall back, not raise. This is read during boot (the
        scheduler resolves every cron here), so an exception is a crash loop rather than one broken
        setting; and `all_public()` backs the whole Settings page, where one bad row used to mean a
        500 recoverable only by hand-editing SQLite.
        """
        if not isinstance(row.value, dict) or "v" not in row.value:
            logger.warning("setting {!r} has an unreadable value — using the default", key)
            return _UNSET
        return row.value["v"]

    def _require_box(self, key: str) -> None:
        """A secret key may only be read or written through a store that can encrypt it.

        Without this the crypto silently short-circuits and `set("plex.token", …)` writes the owner's
        token to the DB in the clear (plex-safety rule 9). Failing loudly is the only safe direction:
        a caller that reached a SECRET_KEY without a box is wired wrong, not merely unlucky.
        """
        if key in SECRET_KEYS and self._secrets is None:
            raise RuntimeError(f"settings key {key!r} is a secret. SettingsStore needs a SecretBox to read or write it")

    def get(self, key: str, default: Any = None) -> Any:
        """The effective value, secrets decrypted.

        Raises:
            UnreadableSecret: a stored credential was encrypted with another `secret.key`.
        """
        self._require_box(key)
        row = self._session.get(Setting, key)
        if row is None:
            return DEFAULTS.get(key, default)
        value = self._unwrap(row, key)
        if value is _UNSET:
            return DEFAULTS.get(key, default)
        if key in SECRET_KEYS and value:
            try:
                return self._secrets.decrypt(value)
            except InvalidToken as e:
                raise UnreadableSecret(key) from e
        return value

    def readable_secret(self, key: str) -> str | None:
        """A stored secret, "" when none is stored, or None when this secret.key cannot decrypt it.

        For callers that replace or only show a credential, so a lost `/config/secret.key` does not stop the
        owner saving a new one. Anything that acts on the credential uses `get`, which raises: read as "not
        configured", an unreadable key would let a run treat a service it cannot reach as one with nothing in it.
        """
        try:
            return self.get(key, "")
        except UnreadableSecret:
            return None

    def has_secret(self, key: str) -> bool:
        """Whether a credential is stored, readable or not. Never decrypts, so it needs no SecretBox."""
        return bool(self.stored(key))

    def stored(self, key: str) -> Any:
        """What was written for a non-secret key, or None when nothing readable was.

        Unlike `get`, `DEFAULTS` are not folded in, so an absent row and a stored blank stay apart.
        """
        row = self._session.get(Setting, key)
        value = _UNSET if row is None else self._unwrap(row, key)
        return None if value is _UNSET else value

    def has_row(self, key: str) -> bool:
        """Whether this key has been written, as opposed to falling back to its default.

        For an off-able cron an absent row means "run at the built-in default" and a stored blank means off,
        and `get` returns "" for both.
        """
        return self._session.get(Setting, key) is not None

    def set(self, key: str, value: Any) -> None:
        """Write and commit one value, preserving the existing convenience API."""
        self.set_in_transaction(key, value)
        self._session.commit()

    def set_in_transaction(self, key: str, value: Any) -> None:
        """Write and flush a value; the caller owns the transaction and its consequences.

        Raises:
            KeyError: the key is declared nowhere: it would be stored, but `all_public` would never serve it and
                the declared catalogue would not list it.
        """
        if key not in DEFAULTS and key not in SECRET_KEYS and key not in PRIVATE_KEYS:
            raise KeyError(f"settings key {key!r} is not declared in settings_store")
        self._require_box(key)
        if key in SECRET_KEYS and value:
            value = self._secrets.encrypt(str(value))
        row = self._session.get(Setting, key)
        if row is None:
            self._session.add(Setting(key=key, value={"v": value}))
        else:
            row.value = {"v": value}
        self._session.flush()

    def unset_in_transaction(self, key: str) -> bool:
        """Restore inheritance without committing other changes in the caller's session."""
        row = self._session.get(Setting, key)
        if row is None:
            return False
        self._session.delete(row)
        self._session.flush()
        return True

    def all_public(self) -> dict[str, Any]:
        """Every key in `KNOWN_KEYS`, a stored secret shown redacted (UI contract).

        An allow list, so a row nothing declares (bookkeeping, a retired credential) is never served. Secret
        rows are not decrypted, only their truthiness decides the redaction, so a store with no SecretBox
        can call this.
        """
        out = {k: v for k, v in DEFAULTS.items() if k in KNOWN_KEYS}
        for row in self._session.query(Setting).filter(Setting.key.in_(KNOWN_KEYS)).all():
            value = self._unwrap(row, row.key)
            if value is _UNSET:
                continue  # leave the default in place
            out[row.key] = (REDACTED_PLACEHOLDER if value else "") if row.key in SECRET_KEYS else value
        return out

    def _stored_secret(self, key: str) -> tuple[Setting | None, str | None]:
        """The row and its raw stored string for one SECRET_KEY, or (row, None) when there is nothing
        worth inspecting."""
        row = self._session.get(Setting, key)
        value = self._unwrap(row, key) if row else None
        return row, value if value and isinstance(value, str) else None

    def undecryptable_secrets(self) -> list[str]:
        """SECRET_KEYS whose stored value IS a Fernet token but does not decrypt with the current key.

        Every one of these is a credential encrypted with a key we no longer hold — almost always a
        lost or regenerated `/config/secret.key`. They are unrecoverable without that file, so the
        only useful response is to tell the owner exactly which ones, loudly, and re-prompt for them.
        """
        if not self._secrets:
            return []
        bad = []
        for key in sorted(SECRET_KEYS):
            _row, value = self._stored_secret(key)
            if value is None or not _looks_like_fernet_token(value):
                continue
            try:
                self._secrets.decrypt(value)
            except Exception as e:
                logger.debug("stored secret {} does not decrypt ({})", key, type(e).__name__)
                bad.append(key)
        return bad

    def encrypt_plaintext_secrets(self) -> list[str]:
        """Re-store any SECRET_KEY still sitting in the clear, encrypted. Returns the keys healed.

        Runs at boot, idempotent, so a key added to SECRET_KEYS is encrypted on existing installs rather than
        failing to decrypt. A decrypt failure does not show that a value is plaintext: a lost
        `/config/secret.key` fails the same way, and re-encrypting then would overwrite the only copy the
        original key could recover. So the two are told apart by shape, and anything shaped like a Fernet
        token is left byte for byte and reported by `undecryptable_secrets()`.
        """
        if not self._secrets:
            return []
        healed = []
        for key in sorted(SECRET_KEYS):
            row, value = self._stored_secret(key)
            if value is None or _looks_like_fernet_token(value):
                continue  # already ours, or encrypted under a key we have lost — never overwrite it
            row.value = {"v": self._secrets.encrypt(value)}
            healed.append(key)
        if healed:
            self._session.commit()
        return healed

    def purge_legacy(self) -> None:
        """Delete rows for keys we no longer use (e.g. the old hash-only API-token fields), so stale
        data doesn't linger in the settings table across an upgrade."""
        rows = self._session.query(Setting).filter(Setting.key.in_(LEGACY_KEYS)).all()
        if rows:
            for row in rows:
                self._session.delete(row)
            self._session.commit()

    def seed_from_env(self, env: dict[str, str]) -> None:
        """One-time env → DB migration on first boot; env is ignored afterwards."""
        if self.get("setup.env_seeded", False):
            return
        for env_key, setting_key in ENV_SEEDS.items():
            if env.get(env_key):
                self.set(setting_key, env[env_key])
                logger.info("seeded {} from env {} (env ignored from now on)", setting_key, env_key)
        self.set("setup.env_seeded", True)


def row_recency(store: SettingsStore, own: float | None) -> float:
    """How much release date counts for a row: its own value, else the server's."""
    return float(store.get("recommendations.recency") or 0.0) if own is None else own
