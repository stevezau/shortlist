"""SQLAlchemy models: the whole database schema."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import ClassVar, Literal

from sqlalchemy import (
    JSON,
    Boolean,
    ColumnElement,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from shortlist.engine.timestamps import as_utc, naive_utc


def utcnow() -> datetime:
    return datetime.now(UTC)


class UtcDateTime(TypeDecorator):
    """A time column that reads back aware, in UTC.

    SQLite keeps no zone, so the text stored is naive UTC: an aware value is converted on the way in (in a
    comparison too), and UTC is put back on the way out. `func.max`, `min` and `coalesce` keep the type.
    """

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        return None if value is None else naive_utc(value)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        return as_utc(value)


def iso_utc(value: datetime | None) -> str | None:
    """Serialize a DB datetime with an explicit UTC offset.

    Without one, browsers parse the text as local time and shift the audit trail by the viewer's UTC offset.
    """
    return None if value is None else as_utc(value).isoformat()


# The seeded "Picked for You" row. It is the one row whose name, size and curation
# style come from the global Settings rather than its own columns, so that the wizard and Settings
# stay the single place to change them. Every module that special-cases it uses this constant.
DEFAULT_SLUG = "picked"


class Base(DeclarativeBase):
    type_annotation_map: ClassVar = {dict: JSON, list: JSON}


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)


class Server(Base):
    __tablename__ = "server"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    machine_id: Mapped[str] = mapped_column(String(64), unique=True)
    url: Mapped[str] = mapped_column(String(512))
    owner_account_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class User(Base):
    """A person on the server.

    **FK cascade policy for everything keyed to a user.** The question is what a row is worth without the
    person. `tests/unit/server/db/test_user_delete_policy.py` pins the answer per table, so a new one has to pick
    a side.

    * ``ondelete="CASCADE"`` — rows that mean nothing without them. `watched_titles` and `watch_sync_state`
      are a CACHE of what the PMS already knows, rebuilt by one full read. `collection_audience`,
      `collection_user_overrides` and `theme_history` are the owner's settings for this person's rows and
      which theme each row is on. `agent_runs`, `pick_offers`, `row_refreshes`, `watchlist_titles`,
      `trailer_choices` and `missing_picks` describe only this person.
    * ``ondelete="RESTRICT"`` — the ONLY copy of something. `picks`, `run_users`, `row_delivery_snapshots`
      and `shared_row_watches` record what happened, and every lifetime dashboard metric is built on them.
      `restriction_snapshots` and `watch_state_snapshots` hold an account as it was BEFORE Shortlist changed
      it: the share filters uninstall reads (plex-safety rule 2), and the watch history an undone
      transfer restores from. Cascading those away would silently destroy an irreplaceable record.

    So a `DELETE FROM users` fails loudly for anyone with such a row, by design: nothing in the codebase
    deletes a user (they are disabled instead), and the first code that wants to must state, per RESTRICT
    table, what happens to its rows.

    **The one sanctioned exception**, stating it as that rule requires: `DELETE /api/users/{id}`
    ("Remove", for someone plex.tv no longer lists). It does not delete the users row — it sets `removed_at`
    — so the account, slug and group codes that rows and share filters on the server resolve through stay, as
    do the owner's settings (`manage_sharing`, request tags) and both before-state snapshots' anchor (uninstall
    skips any share-filter snapshot whose user has gone). `api/users.py` states which side each table is on:

    * `ERASED_BY_USER_ID`: what was recorded about them, the RESTRICT history and the CASCADE caches and
      settings alike, since with the users row kept no cascade would ever fire.
    * `KEPT_BY_USER_ID`: the two before-state snapshots, and `collection_audience`, the owner's choice of who
      a shared row is for.

    Their plays, sessions, run log lines, name in request candidates and personal columns go too. The cost is
    deliberate: lifetime dashboard figures change retroactively for the whole server, and past run pages lose
    a user that `runs.stats` still counts. The app's engine sets `PRAGMA foreign_keys=ON` (`db/session.py`), so
    the RESTRICT half of this policy is actually enforced.

    RESTRICT is spelled out rather than left to SQLite's default NO ACTION, which behaves the same here but
    says nothing.
    """

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plex_account_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    username: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    avatar_url: Mapped[str] = mapped_column(String(512), default="")
    # What to call this person in a row title. `nickname` is the owner's own override and always
    # wins; `friendly_name` is whatever Tautulli knows them as, refreshed on each user sync. Neither
    # touches `slug`, so the `shortlist_<slug>` label every share filter excludes never moves —
    # renaming someone is cosmetic by construction and can't strand their privacy exclusions.
    nickname: Mapped[str] = mapped_column(String(255), default="", server_default=text("''"))
    friendly_name: Mapped[str] = mapped_column(String(255), default="", server_default=text("''"))
    user_type: Mapped[str] = mapped_column(String(16), default="shared")  # shared | managed | owner
    restricted: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # The Plex parental PRESET on a managed account — "little_kid" | "older_kid" | "teen", "" for none.
    # `restricted` alone cannot tell a parental-controlled Home user from a plain one (plex.tv sets it
    # for both), and the difference decides whether Plex will accept a label restriction at all.
    restriction_profile: Mapped[str] = mapped_column(String(32), default="", server_default=text("''"))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    # May Shortlist edit this person's Plex sharing settings? A separate axis from `enabled`, not a
    # third value of it: `enabled` decides whether they get a ROW, this decides whether we touch THEIR
    # share filters, and the four combinations are all meaningful. False means the owner has told us to
    # leave the account alone — no excludes merged in, ours taken back out — which they do when the
    # account's own Plex restrictions conflict with ours (an "allow only" label list, discussion #92).
    # The cost is stated where it is set: the account can then see other people's rows.
    manage_sharing: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # plex.tv stopped listing this account — set by the roster sweep, CLEARED the moment it lists them
    # again, so a re-invite heals on the next sync. Distinct from `enabled=0`, which the owner also
    # sets by hand: without it the Users list cannot say why somebody is switched off.
    departed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    # The owner filed them away: picks and run history dropped, row hidden from the Users list. Never
    # a DELETE — `restriction_snapshots` is RESTRICT-keyed here and holds the only copy of their
    # pre-Shortlist filters, which uninstall reads (plex-safety rule 2).
    removed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, default=None)
    cold_start: Mapped[bool] = mapped_column(Boolean, default=False)
    label: Mapped[str] = mapped_column(String(255), default="")  # as stored by Plex (title-cased)
    request_tag: Mapped[str] = mapped_column(String(64), default="")  # tag added to titles requested for them
    # The tag Overseerr/Radarr/Sonarr put on what THIS person asked for (issue #127) — wins over a row's
    # `requests_tag_pattern` for them. "" -> the pattern, or no tag match at all.
    requested_by_tag: Mapped[str] = mapped_column(String(64), default="", nullable=False, server_default=text("''"))
    # The Overseerr user the owner chose for this person (issue #181); 0 = automatic, by Plex sign-in.
    seerr_user_id: Mapped[int] = mapped_column(Integer, default=0, nullable=False, server_default="0")
    # What identified that account when it was chosen: ``{"created_at", "plex_id"}`` as Overseerr reported them.
    # NULL for a choice made before this was recorded; the first complete Overseerr read of a run fills it in.
    seerr_identity: Mapped[dict | None] = mapped_column(JSON, default=None, nullable=True)
    prefs: Mapped[dict] = mapped_column(JSON, default=dict)
    # The 7-bit code (0..127) this person's private rows carry as `shortlistgroup_<bit>_<value>` labels. NULL until
    # one is claimed; unique, so two people never share one. Kept for removed and disabled people too: their rows
    # persist on the server and must still read as theirs.
    group_code: Mapped[int | None] = mapped_column(Integer, nullable=True, unique=True, index=True)
    # The code the server saw this account's share filter hide, from the account's own collections listing. NULL
    # until verified; cleared when `group_code` changes or `manage_sharing` goes off.
    group_verified_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The owner's opt-in per person: nobody is mailed until switched on. Server default only, like
    # `Collection.watchlist_row`.
    email_picks: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # An address the owner typed, replacing the Plex account's. Only the owner's own screens may read it: never
    # logged, audited or given to the assistant.
    email_address: Mapped[str | None] = mapped_column(String(254), nullable=True)
    # The name they see on their rows and in emails, over `row.user_name` and `email.user_name`. Apart from
    # `nickname`, which may hold a note they must not read.
    shown_name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # When they pressed the link that stops the emails. Cleared when the owner changes `email_picks`.
    email_stopped_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)

    run_users: Mapped[list[RunUser]] = relationship(back_populates="user")

    # One Overseerr account belongs to one person; 0 ("automatic") is shared by everybody who hasn't chosen.
    __table_args__ = (
        Index("ux_users_seerr_user_id", "seerr_user_id", unique=True, sqlite_where=text("seerr_user_id != 0")),
    )

    @property
    def display_name(self) -> str:
        """What to call this person in the UI: owner's nickname, else the Tautulli friendly name,
        else the bare Plex username. For the owner's eyes; what the person sees is `services/people/names`.
        `names.OWNER_ORDER` states the same order, and a test holds the two together."""
        return self.nickname or self.friendly_name or self.username


class Collection(Base):
    """A curated-row definition, combining a build mode, an audience, and a recipe.

    The default ``picked`` collection is seeded on migration and reproduces today's single
    per-user "Picked for You" row, so an upgrade changes nothing until the owner adds more.
    """

    __tablename__ = "collections"
    # Permissions and durable history retain row IDs after deletion.
    __table_args__: ClassVar[dict[str, bool]] = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    build: Mapped[str] = mapped_column(String(16), default="per_person")  # per_person | shared
    audience: Mapped[str] = mapped_column(String(16), default="everyone")  # everyone | subset
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # This row's own run schedule as a 5-field cron string; "" = never runs on a schedule (only
    # manual "run now"). There is NO global schedule — each row runs on its own cron, or not at all.
    schedule: Mapped[str] = mapped_column(String(64), default="")
    size: Mapped[int] = mapped_column(Integer, default=15)
    media: Mapped[str] = mapped_column(String(16), default="both")  # movie | show | both
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    name_template: Mapped[str] = mapped_column(String(255), default="")  # per_person display name
    # What to call this row for someone whose name cannot be filled in — a `{top_seed}` row for a
    # person with nothing watched. NULL/"" means there is no such name, and the row is simply NOT
    # built for them: Shortlist never invents one (issue #84). NOT backfilled — 0070 adds the column
    # and nothing else, and its docstring says why. So on upgrade a `{top_seed}` row stops being built
    # for anyone who cannot be named until the operator names it; nothing is deleted, their existing
    # collection keeps its label, stays hidden from everyone else, and simply stops being updated.
    fallback_name: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    # Per-row override of which discovery sources feed this row; [] -> inherit global candidates.sources.
    candidate_sources: Mapped[list] = mapped_column(JSON, default=list)
    # Per-row cap on already-finished titles, as a fraction (0.0 all fresh .. 1.0 no filtering).
    # NULL -> inherit the global recommendations.watched_pct.
    watched_pct: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    # A REWATCH row: already-finished titles lead it, unwatched ones only fill what's left. Not
    # expressible with `watched_pct`, which is a ceiling that never PROMOTES a finished title.
    rewatch: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="0")
    # Rewatch rows only: leave out titles finished within this many days (0 = no cooldown), so the
    # shelf holds old favourites rather than last night's film.
    rewatch_cooldown_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False, server_default="30")
    # Shows only: drop any series this person has STARTED, however little. Stricter than the normal
    # filter, which only drops FINISHED ones — so this is what makes "a series to start" true.
    unstarted_only: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="0")
    # Per-row refresh cadence in DAYS: 0 = never once built, 1 = nightly, N = every N days. NULL ->
    # inherit the global recommendations.refresh_days. Was `freshness`, a 0..1 fraction a curve
    # stretched onto 1..14 days; migration 0065 converted every value through that same curve.
    refresh_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    # How long this row may wait when the person it belongs to has watched nothing since it was last
    # built, in days. None -> inherit the global `recommendations.idle_hold_days`; an explicit 0 means
    # "always rebuild this row on cadence", which is how one row stays lively on a server that holds
    # the rest. Same inheritance shape as `refresh_days` above, because it is the other half of the
    # same decision.
    idle_hold_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    # Per-row weight on a title's RELEASE DATE when ranking it (0.0 ignore age .. 1.0 strongly prefer
    # new). NULL -> inherit the global recommendations.recency. Nullable rather than defaulting to
    # 0.0 because "never touched" and "deliberately off" must stay distinguishable: every row that
    # predates this column reads NULL and follows the global, while a Hidden Gems row can pin 0.0.
    recency: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    # How many of a person's most recent watches the web-search source searches for this row (one
    # cached search each). NULL -> inherit the global recommendations.recent_count.
    recent_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    # How many long-time favourites and older watches it searches too (#152). NULL -> inherit the global
    # recommendations.favourite_count / older_count.
    # No `default=None`: an unset column is left out of the INSERT, so tests that insert a row at an older
    # migration revision keep working.
    favourite_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    older_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # How many watched titles SEED this row — what every source searches from, not just the web one.
    # NULL -> inherit the engine default (30).
    max_seeds: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    # Optional limits on what this row may pick (#138). NULL = no limit; there is no global default.
    max_runtime: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)  # minutes
    min_year: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    max_year: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    min_rating: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)  # TMDB 0..10
    # What this row does for someone with too little watch history: "popular" (the server's top-rated
    # titles) or "skip" (don't build it for them; remove any copy they already have).
    # NULL -> inherit the global recommendations.cold_start.
    cold_start: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)
    # How many of a person's most recent watches this row may be built from, of which ONE is chosen per
    # day so the row advances instead of sitting on their newest watch for ever. 1 = always the most
    # recent (the original behaviour). Not nullable and not inheritable, like pick_order: whether a row
    # rotates belongs to what that row IS, not to a server-wide default.
    seed_window: Mapped[int] = mapped_column(Integer, default=1, nullable=False, server_default="1")
    # How the delivered collection is ORDERED: best | rating | newest | shuffle. Not nullable and not
    # inheritable — unlike refresh_days/max_seeds there is no global default to fall back to, because the
    # right order belongs to what a row IS rather than to the server.
    pick_order: Mapped[str] = mapped_column(String(16), default="best", server_default="best")
    # Who SORTS the delivered collection: "shortlist" (the order above, written item by item) or "plex" (a
    # Plex smart collection over a fixed id list, sorted by Plex; only rating, newest and shuffle map to a
    # Plex sort). Not nullable and not inheritable, like pick_order.
    # Server default only, like `watchlist_row`: an insert at an older revision (migration tests) must not name it.
    sorted_by: Mapped[str] = mapped_column(String(16), nullable=False, server_default="shortlist")
    # Specific Plex library section keys this row builds in; [] -> every library of its media type.
    library_keys: Mapped[list] = mapped_column(JSON, default=list)
    min_watchers: Mapped[int] = mapped_column(Integer, default=2)  # shared: aggregate-privacy threshold
    request_tag: Mapped[str] = mapped_column(String(64), default="")  # tag added to titles requested via this row
    # Where the row shows for the owner / home users: "both" (Home + Library), "home", or "library".
    placement: Mapped[str] = mapped_column(String(16), default="both")
    # Where the row shows for friends (shared users): "both" (Friends Home + Library), "home", or "library".
    placement_friends: Mapped[str] = mapped_column(String(16), default="both", server_default="both")
    # Which weekdays this row is SHOWN, as ISO weekday numbers (1=Mon .. 7=Sun). [] -> every day,
    # which is what every row carries after migration 0088, so an upgrade changes nothing.
    #
    # Distinct from `schedule`, and the pair is the whole feature: `schedule` is when this row
    # REBUILDS, this is when people can SEE it. A row can rebuild nightly and show on Fridays.
    # There is no way to spell "never" — `enabled` already means that.
    show_days: Mapped[list] = mapped_column(JSON, default=list, nullable=False, server_default="[]")
    # The seasons this row follows (discussion #124), as `engine/themes/seasons.py` slugs in calendar order.
    # [] -> not a seasonal row. The two day counts are how early and how late it shows each season.
    seasons: Mapped[list] = mapped_column(JSON, default=list, nullable=False, server_default="[]")
    season_lead_days: Mapped[int] = mapped_column(Integer, default=30, nullable=False, server_default="30")
    season_after_days: Mapped[int] = mapped_column(Integer, default=0, nullable=False, server_default="0")
    # Per-library override of where THIS row sits in the Recommended shelf: {sectionKey: {anchor, before}}.
    # {} -> the default for every library this row builds in, which is the top of the shelf. A
    # library absent here gets that default too; `{"enabled": false}` is how a row opts out.
    hub_anchor: Mapped[dict] = mapped_column(JSON, default=dict)
    # This row's own Sonarr/Radarr request settings. NULL -> inherit the global `requests.*` setting,
    # the same convention `watched_pct` / `recency` / `refresh_days` / `cold_start` already use, so an
    # upgrade changes nothing until the owner sets one.
    #
    # Only PROFILE and ROOT FOLDER are per row; URL and API key stay global. The case this serves is
    # one Radarr filing a kids row into /data/Kids at a lower profile, not a second Radarr.
    #
    # `max_per_run` and the rating source are deliberately absent: they are the run's ceiling and its
    # one MDBList account, and a row able to raise either would make the global setting a suggestion.
    # `req_max_per_row` may only ever RESTRICT below it (`resolve_request_config` clamps).
    #
    # Meaningless on a shared row, which is built from titles people have already WATCHED and so are
    # already on the server — it surfaces nothing missing to request. The editor hides the section.
    req_min_rating: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    req_min_votes: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    req_min_demand: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    req_min_year: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    req_max_year: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    req_auto_send: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    req_auto_min_demand: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    req_auto_min_rating: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    req_max_per_row: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    req_radarr_quality_profile_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    req_radarr_root_folder: Mapped[str | None] = mapped_column(String(512), nullable=True, default=None)
    req_sonarr_quality_profile_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    req_sonarr_root_folder: Mapped[str | None] = mapped_column(String(512), nullable=True, default=None)
    # How much of a show Sonarr monitors for THIS row's requests (Sonarr's Add Series "Monitor"
    # choice). NULL -> inherit the global `requests.sonarr.monitor`. A kids row can take season 1
    # only while everything else keeps the whole run of a show.
    req_sonarr_monitor: Mapped[str | None] = mapped_column(String(32), nullable=True, default=None)
    # How many seasons "firstSeason"/"lastSeason" take for THIS row. NULL -> inherit `requests.season_count`.
    req_season_count: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    # This row's language preference for requests. NULL -> inherit the global `requests.language_mode`
    # / `requests.preferred_languages` / `requests.min_rating_other`. A kids row can be English-only
    # while an anime row stays on "any".
    #
    # `req_preferred_languages` is JSON rather than a comma string so an empty LIST stays distinct
    # from NULL: [] is a row that cleared its languages (in "only" mode, requests nothing), where NULL
    # is a row that inherits the owner's list. Collapsing the two would silently turn one into the
    # other on a path that decides what gets added to Radarr.
    req_language_mode: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)
    req_preferred_languages: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    req_min_rating_other: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    # Keys of this row's libraries it must NOT request for (#169). An exclusion list, not an allow list,
    # so a library added to Plex later is on by default. NULL and [] both mean nothing is skipped.
    req_skip_library_keys: Mapped[list | None] = mapped_column(JSON, nullable=True, default=None)
    # Tag this row's requests with the wanting person's slug, so the owner can see in Sonarr/Radarr
    # who a title was added for. NULL -> inherit the global `requests.auto_user_tag`.
    #
    # Meaningless on a shared row, which is built from what the whole server watched and belongs to
    # nobody in particular — there is no one person to name. The editor hides it there, exactly as it
    # already hides `request_tag`.
    req_auto_user_tag: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    # AI web search instructions for this row (#138): {} or {"mode": "add"|"own", "text": str}.
    prompt: Mapped[dict] = mapped_column(JSON, default=dict)
    # Custom collection poster for this row. {} -> Plex's own artwork. Shape:
    # {"mode": "upload"|"text"|"ai", "title", "subtitle", "style"}. No image bytes live here — an
    # uploaded/generated image is stored in the `poster_assets` table, keyed by collection id / prompt.
    poster: Mapped[dict] = mapped_column(JSON, default=dict)
    # The collection's Plex summary, with the row name's placeholders (issue #120). "" -> Shortlist leaves
    # the summary on Plex alone, so a value another tool set survives.
    description: Mapped[str] = mapped_column(Text, default="", nullable=False, server_default=text("''"))
    # Put before the row's name to make its Plex sort title, e.g. "!010_" — orders the row in the
    # library's Collections tab, not on Home. "" -> the sort title is left alone.
    sort_title_prefix: Mapped[str] = mapped_column(String(64), default="", nullable=False, server_default=text("''"))
    # A "Your requests" row (issue #127): built from what each person asked for in Overseerr/Radarr/
    # Sonarr, never from the candidate pool. Always per-person, never rewatch, never seasonal.
    requests_row: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="0")
    # Keep a request on the row this many days after it lands; 0 = until watched.
    requests_window_days: Mapped[int] = mapped_column(Integer, default=90, nullable=False, server_default="90")
    # How the *arrs tag a person's requests, e.g. "req-{username}"; "" -> only `users.requested_by_tag`.
    requests_tag_pattern: Mapped[str] = mapped_column(
        String(128), default="", nullable=False, server_default=text("''")
    )
    # Rebuild this row early when one of its requests lands (#191); only meaningful with `requests_row`.
    requests_early_refresh: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="1")
    # A "From your watchlist" row: each person's own Plex watchlist (plex.tv, else Seerr) that is in the library
    # and unwatched. Always per-person, never rewatch, never seasonal, never an AI row. No Python-side default,
    # like `requests_early_refresh`: an insert at an older revision (migration tests) must not name the column.
    watchlist_row: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    # The AI theme this row is built from; deleting the theme unlinks the row instead of deleting it.
    theme_id: Mapped[int | None] = mapped_column(
        ForeignKey("themes.id", ondelete="SET NULL", name="fk_collections_theme_id_themes"), nullable=True, default=None
    )
    ai_paused: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, server_default="0")
    ai_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False, server_default="0")
    # Explore mode and over-time controls (#138 phase 4); every default is today's behaviour. `theme_mode` is
    # fixed, explore or agent.
    theme_mode: Mapped[str] = mapped_column(String(16), default="fixed", nullable=False, server_default="fixed")
    explore_brief: Mapped[str] = mapped_column(String(500), default="", nullable=False, server_default=text("''"))
    # Days a theme stays on the row; NULL = 7.
    theme_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    refresh_share: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    repeat_cooldown_days: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    # JSON list of collection slugs whose titles this row avoids.
    avoid_rows: Mapped[list[str] | None] = mapped_column(JSON, nullable=True, default=None)
    # Every column from here to `trailer_row` has no Python-side default, like `watchlist_row`: an insert at an
    # older revision must not name it. Unflushed objects therefore read None, which readers treat as off or empty.
    # Explore rows: the row is not shown in a library where fewer titles than this fit. NULL = off.
    min_titles: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # What the owner asked an agent row to do; with `agent_changes` it is all the agent knows about the row.
    agent_prompt: Mapped[str] = mapped_column(Text, nullable=False, server_default=text("''"))
    # Who one list is for: "everyone" reads nobody's viewing, "person" makes one from each person's own.
    agent_scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default="everyone")
    # What the owner lets it look at besides the library: "trending", "web", "popular", "similar", "watchlist".
    agent_tools: Mapped[list] = mapped_column(JSON, nullable=False, server_default="[]")
    # [{"text", "added_at"}]: the owner's later corrections, kept so the next list does not forget them.
    agent_changes: Mapped[list] = mapped_column(JSON, nullable=False, server_default="[]")
    # Ceilings on one agent run, because each step is a paid call.
    agent_max_steps: Mapped[int] = mapped_column(Integer, nullable=False, server_default="10")
    agent_max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="150000")
    agent_max_searches: Mapped[int] = mapped_column(Integer, nullable=False, server_default="6")
    # How many of a person's newest watched titles it reads, when the list is for one person.
    agent_history: Mapped[int] = mapped_column(Integer, nullable=False, server_default="50")
    # Whether it may also name titles no library holds; they wait on the Requests page.
    agent_ask_missing: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    # A popular row counts only watches this recent; NULL = all time, which existing rows keep.
    popular_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Lets Plex filter a row it sorts for whoever is looking, so a finished title leaves without a run.
    hide_watched: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    # [{"event", "genres", "genre_rule", "libraries", "any_library", "in_row"}] (`rows.models.RowTriggerIn`): which
    # watches refresh this row early; [] = none.
    triggers: Mapped[list] = mapped_column(JSON, nullable=False, server_default="[]")
    # Least time between those refreshes; NULL = the default for the kind of row.
    trigger_gap_minutes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # A one-off shared row for a chosen group, removed again once `ends_at` passes (NULL = it stays).
    movie_night: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    ends_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    # A row of stand-in trailers for titles the server lacks; its items must never count as being in the library.
    trailer_row: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="0")
    # Where such a row's titles come from: "rows" (what everyone's rows found missing), "ai" or "both".
    titles_from: Mapped[str] = mapped_column(String(8), nullable=False, server_default="rows")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)

    @property
    def has_person_themes(self) -> bool:
        """Whether each person wears a theme of their own here (`theme_history`): Explore, or an agent row
        made for one person."""
        if self.theme_mode == "agent":
            return self.agent_scope == "person"
        return self.theme_mode == "explore" and self.theme_id is not None


class ThemeHistory(Base):
    """Which theme a row showed a person, and when; drives "avoid the last N" and the repeat cooldown."""

    __tablename__ = "theme_history"
    __table_args__ = (Index("ix_theme_history_target", "collection_id", "user_id", "state"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    theme_id: Mapped[int | None] = mapped_column(ForeignKey("themes.id", ondelete="SET NULL"), nullable=True)
    # Copied at write time so the history survives a deleted theme.
    theme_name: Mapped[str] = mapped_column(String(255), default="", server_default=text("''"))
    state: Mapped[str] = mapped_column(String(16))  # current | next | past — a closed set the DB does not enforce
    started_at: Mapped[datetime] = mapped_column(UtcDateTime)
    due_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class Theme(Base):
    """A named, resolved set of titles (from a brief, AI-named or hand-built) that a row can draw on."""

    __tablename__ = "themes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    emoji: Mapped[str | None] = mapped_column(String(16), nullable=True)
    brief: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    # ai | manual | assistant
    origin: Mapped[str] = mapped_column(String(16), default="manual", server_default="manual")
    media: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # [{"id": int, "name": str}] — TMDB keywords.
    tags: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    genres: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    excluded_genres: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    collections: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # [{"tmdb_id", "media", "origin", "reason", "title", "year"}]
    picks: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # {"max_runtime", "min_year", "max_year", "min_rating", "min_votes"}; a missing or null value is no limit.
    rules: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    content_hash: Mapped[str] = mapped_column(String(64), default="", server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, server_default=func.current_timestamp())
    ai_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    # {"named", "resolved", "in_library", "after_rules"} counts from the last build.
    stats: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    # When the one extra AI call that extends this theme's list was made; NULL until then.
    topped_up_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class CollectionAudience(Base):
    """Who a subset-audience collection is built for / visible to. Empty for audience='everyone'."""

    __tablename__ = "collection_audience"

    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class SeasonDef(Base):
    """An owner-defined season (issue #137). Built-ins live in code (`seasons.BUILTIN_SEASONS`).

    Rows reference a season by `slug`, and its recipe carries it, so the slug is made from the name once,
    at creation, and never changes. The rule columns hold every `DateRule` field whatever `rule_kind` is;
    the kind decides which of them mean anything.
    """

    __tablename__ = "seasons"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(40))
    emoji: Mapped[str] = mapped_column(String(16))
    rule_kind: Mapped[str] = mapped_column(String(8))
    month: Mapped[int] = mapped_column(Integer, server_default="1")
    day: Mapped[int] = mapped_column(Integer, server_default="1")
    nth: Mapped[int] = mapped_column(Integer, server_default="1")
    weekday: Mapped[int] = mapped_column(Integer, server_default="0")
    easter_offset: Mapped[int] = mapped_column(Integer, server_default="0")
    lead_days: Mapped[int] = mapped_column(Integer, server_default="7")
    after_days: Mapped[int] = mapped_column(Integer, server_default="0")
    # [{"id": int, "name": str}] — TMDB keywords; the name is kept so the editor can show it without TMDB.
    tags: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    genre: Mapped[int | None] = mapped_column(Integer, nullable=True)
    excluded_genres: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # [{"section_key", "section_title", "title"}] — by title, never ratingKey: Kometa recreates its
    # seasonal collections under a new key every year (D5).
    collections: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # [{"tmdb_id", "media_type", "title", "year"}]
    picks: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    # The preset this season was added from, so the editor stops offering it (D9).
    preset: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)


class PosterAsset(Base):
    """Binary image storage for row posters: uploaded originals and cached generated images.

    Kept in the DB (which lives under /config) rather than on the filesystem so a poster survives a
    container recreate and travels with a config backup. ``key`` namespaces the two kinds:
    ``upload:<collection_id>`` for a user's uploaded image, ``gen:<prompt_hash>`` for a generated one
    (so an identical prompt across users/runs is generated once, not every night per person). ``updated_at`` is
    the last use of a generated image, which is what retention ages it by."""

    __tablename__ = "poster_assets"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    image: Mapped[bytes] = mapped_column(LargeBinary)
    content_type: Mapped[str] = mapped_column(String(64), default="image/png")
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)


class CollectionUserOverride(Base):
    """One person's tweaks to one row: mute it for them, resize it, or restyle its curation.

    Absence of a row means "use the collection's own settings". A row a person is not in the
    audience of has no override and is simply never built for them.
    """

    __tablename__ = "collection_user_overrides"

    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    muted: Mapped[bool] = mapped_column(Boolean, default=False)  # this person doesn't get this row
    row_size: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None -> the row's own size
    # How many recent watches the AI web-search source searches for THIS person on THIS row (1..25).
    # None -> fall through to the row's own recent_count, then the global recommendations.recent_count.
    recent_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The same for long-time favourites and older watches (#152); None -> the row's own, then the global.
    favourite_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    older_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)


#: What started a run. `schedule` is the APScheduler tick, `manual` is POST /runs, `resume` is a run started
#: again after a restart, `assistant` the durable MCP queue, `request_landed` a landed request, `arrival` a title on
#: someone's Watchlist that came into a library and `watch` a contents-only refresh after someone finished something.
#: `wizard` remains for legacy rows.
RunTrigger = Literal["schedule", "manual", "wizard", "resume", "assistant", "request_landed", "arrival", "watch"]


class Run(Base):
    __tablename__ = "runs"
    #: A cleared run's id still names it in the paid-call ledger and the change log, so it is never reissued.
    __table_args__: ClassVar[dict[str, bool]] = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trigger: Mapped[str] = mapped_column(String(16))  # a `RunTrigger`
    #: When the run was QUEUED — this row is created the moment someone presses Run.
    started_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    #: When the engine actually began, which is not the same moment: a run waits here behind whatever
    #: holds the Plex writer lock. NULL means it never got that far — cancelled or reaped while still
    #: queued — and such a run has no duration, having done nothing.
    began_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="queued")  # queued | running | ok | error | aborted
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    stats: Mapped[dict] = mapped_column(JSON, default=dict)

    users: Mapped[list[RunUser]] = relationship(back_populates="run", cascade="all, delete-orphan")
    shared_rows: Mapped[list[RunSharedRow]] = relationship(back_populates="run", cascade="all, delete-orphan")


class RunUser(Base):
    __tablename__ = "run_users"
    # `unique_slug` looks through every row's `rows_considered` while it holds the write lock. The index holds that
    # column alone, so SQLite need not read the traces stored beside it.
    __table_args__ = (Index("ix_run_users_rows_considered", "rows_considered"),)

    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id"), primary_key=True)
    # RESTRICT: run history is the only copy of what happened. See User's cascade policy.
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Why a non-failing outcome happened (a `skipped` row that could not build). NOT an error: the
    # UI counts every non-null `error` as a failed user, which is how "skipped" ended up on screen
    # with no explanation at all (issue #3). NULL on legacy rows.
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    llm_tokens: Mapped[int] = mapped_column(Integer, default=0)
    # `llm_tokens` split by WHERE it went: {"llm_web": M}. {} on legacy rows (and on rows written
    # before the curate step was removed, which may still carry a "curate"/"llm_library" key). Exa is
    # counted apart from tokens — it bills per search request, not per token.
    llm_tokens_by_step: Mapped[dict] = mapped_column(JSON, default=dict)
    exa_searches: Mapped[int] = mapped_column(Integer, default=0)
    diff: Mapped[dict] = mapped_column(JSON, default=dict)
    # Per-(row, library) delivery breakdown for the run detail UI; [] on legacy rows (falls back to
    # the merged `diff` + `picks`). Each entry: row_slug/row_title, library_key/library_title,
    # added/removed/kept/deleted, created, and that library's own picks.
    breakdown: Mapped[list] = mapped_column(JSON, default=list)
    # Full per-user pipeline trace (seeds, per-source queries+returns, web-search/RAG prompts) so the
    # UI can show "exactly what happened for this person". {} on legacy rows and skipped/cold users.
    # Deferred: about 100 KB, and only the trace views and a dry run's picks read it.
    trace: Mapped[dict] = mapped_column(JSON, default=dict, deferred=True, server_default="{}")
    # What this run decided about each per-person row FOR THIS PERSON:
    # {row_slug: "due" | "not_due" | "muted" | "not_in_audience" | "out_of_season" | "sources_unusable"}.
    # `reason` is one sentence about the
    # PERSON and cannot be attributed to a row, so without this a rows-first view had nowhere to put
    # a skipped user — and on a run where nothing was due, that is everybody. A cold start records it too.
    # {} on legacy rows and for a person the run never decided about (cancelled first, or failed before
    # the decision); the UI must render that as "not recorded", never as "no rows were considered".
    rows_considered: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    # What each ROW cost this person, and what the shared setup cost:
    # {"setup_ms": int, "rows": {slug: {"duration_ms": int, "blocked_ms": int}},
    #  "pools": [{"label", "tokens", "exa_searches", "duration_ms", "rows": [slug, ...]}]}.
    #
    # NULL on a legacy run — "not recorded", which the UI must never render as 0s. `duration_ms` is
    # wall clock INCLUDING `blocked_ms` (time waiting on the shared Plex write lock); work time is
    # the difference. Tokens live on the POOL, never on a row: pools are shared between rows, so a
    # per-row token figure would be an allocation invented by the UI rather than a measurement.
    cost: Mapped[dict | None] = mapped_column(JSON, nullable=True, default=None)

    run: Mapped[Run] = relationship(back_populates="users")
    user: Mapped[User] = relationship(back_populates="run_users")


class RunSharedRow(Base):
    """One SHARED row's outcome in one run — the per-row twin of `RunUser`.

    A shared row is built once for the whole server from pooled history, so it belongs to no user and
    could not have a `run_users` row. It therefore had NO run record at all: `persist_report` files
    reports by user slug, a shared row's is `shared_<slug>`, and the lookup miss `continue`d. Its
    trace, breakdown, token spend and picks were all discarded, leaving only the `run.shared` audit
    event's status and diff-titles — so "why did this row pick that" was unanswerable, and a run whose
    only work was a shared row showed nothing but a wall of skipped people.

    Picks are JSON here rather than `picks` rows. `PickRow.user_id` is non-nullable and RESTRICT-keyed
    to a real account (see `User`'s cascade policy), and inventing nullable-user pick rows would put
    rows nobody watched into every per-user hit-rate and history query.

    Cascades with its run, unlike `run_users`: there is no irreplaceable account record on the other
    end of this key, so the policy that makes a user's history un-deletable does not apply.
    """

    __tablename__ = "run_shared_rows"

    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), primary_key=True)
    #: The COLLECTION's own slug, not the `shared_`-prefixed report slug the engine files under.
    collection_slug: Mapped[str] = mapped_column(String(255), primary_key=True)
    #: As rendered at run time — a row renamed later must not rewrite what a past run says it built.
    row_title: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    status: Mapped[str] = mapped_column(String(16), default="pending", server_default="pending")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: Why a non-failing outcome happened, same meaning as `RunUser.reason` (issue #3).
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    #: The engine's `SkipReason` for a skip; NULL otherwise, and on runs stored before it was kept.
    reason_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    llm_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    llm_tokens_by_step: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    exa_searches: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    diff: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    breakdown: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    #: Deferred for the same reason as `RunUser.trace`.
    trace: Mapped[dict] = mapped_column(JSON, default=dict, deferred=True, server_default="{}")
    #: The delivered picks, same field set the API renders for a user's picks.
    picks: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    #: When this row's contents actually landed on Plex — NOT `Run.started_at`.
    #:
    #: The per-person path learned this the hard way and wrote it down: a run persists each row as it
    #: finishes, so the run's start trails the delivery by minutes to tens of minutes (a TV collection
    #: write alone costs ~16.5s, times 47 people). Judging a play against the run's START means
    #: judging it against the row the run was BUILDING rather than the one Plex was still serving —
    #: which drops a credit for a title this run removed, and invents one for a title it added.
    #: A person's row derives its equivalent from `min(picks.created_at)`; a shared row writes no
    #: picks, so it has to be stamped here. NULL on rows written before this column existed has no
    #: exact delivery clock; readers must not infer one from the parent run's start time.
    delivered_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)

    run: Mapped[Run] = relationship(back_populates="shared_rows")


class PickRow(Base):
    __tablename__ = "picks"
    __table_args__ = (
        # One person's picks of a few titles (`pick_outcomes._apply_outcomes`), then each person's first pick
        # (`report_service._viewing_share`).
        Index("ix_picks_user_title_dates", "user_id", "tmdb_id", "media_type", "created_at", "watched_at", "sources"),
        Index("ix_picks_user_created", "user_id", "created_at"),
        # The dashboard looks a few titles up across everyone. `watched_at` is held so that grouping by title reads
        # the index alone, not every row.
        Index("ix_picks_title", "tmdb_id", "media_type", "watched_at"),
        # One row's results (`report_service.row_effectiveness`) and its delivery dates. It holds every column they
        # read, because this table is never pruned and most of it can belong to one row. Not `run_id`: clearing the
        # run history empties it on every pick, and rewriting this index too held the write lock past `busy_timeout`.
        Index(
            "ix_picks_row_results",
            "collection_slug",
            "created_at",
            "user_id",
            "tmdb_id",
            "media_type",
            "watched_at",
            "finished_at",
            "library",
            "sources",
        ),
        # Which runs built a row (`report_service.runs_that_built`), and one run's picks.
        Index("ix_picks_run_row", "run_id", "collection_slug"),
        # The few picks somebody started (`report_service.resolve_outcomes`), out of a table that is never pruned.
        Index("ix_picks_max_percent", "max_percent", sqlite_where=text("max_percent IS NOT NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("runs.id"), nullable=True)
    # RESTRICT: the impact ledger is the only copy of what was recommended. See User's cascade policy.
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    tmdb_id: Mapped[int] = mapped_column(Integer)
    # A TMDB id is unique only within its namespace, so the pair (tmdb_id, media_type) is what
    # identifies a title — the staleness guard reads these back and would otherwise let a movie
    # suppress the show that shares its number.
    media_type: Mapped[str] = mapped_column(String(16))  # no default: a forgotten one is the bug
    rating_key: Mapped[int] = mapped_column(Integer, index=True)
    rank: Mapped[int] = mapped_column(Integer)
    # Which row this pick belongs to (Collection.slug). The user page groups a person's picks by this so each
    # row shows its own titles.
    collection_slug: Mapped[str] = mapped_column(String(255), default="")
    # The library this pick was delivered into: `section_key` is the stable Plex section key,
    # `library` its display name ("Movies"). A row spanning >1 library is one Plex collection PER
    # library, so the effectiveness report splits it into one line per library. Blank means
    # the library was not recorded.
    section_key: Mapped[str] = mapped_column(String(64), default="")
    library: Mapped[str] = mapped_column(String(255), default="")
    title: Mapped[str] = mapped_column(String(512), default="")
    reason: Mapped[str] = mapped_column(String(255), default="")
    # Provenance, so "why is this here?" is answerable from the UI: which source(s) surfaced the
    # title, and how strongly they vouched for it (1.0 = top of TMDB's list for that seed, or a
    # source with no ranking of its own). Comma-separated source ids; blank on pre-0035 rows.
    sources: Mapped[str] = mapped_column(String(255), default="", server_default=text("''"))
    affinity: Mapped[float] = mapped_column(Float, default=1.0, server_default="1.0")
    seed_tmdb_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    seed_title: Mapped[str | None] = mapped_column(String(512), nullable=True)
    # TMDB score and release year, carried so a row ordered by either can sort its CARRIED-FORWARD
    # picks too — those are rebuilt from this table, so without them a "highest rated" row would sort
    # every surviving pick as unrated. NULL on rows delivered before 0056; such picks sort last and
    # keep their relative order until the row next rebuilds.
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # The row_recipe (settings fingerprint) this pick was built under; NULL on picks written
    # before recipes existed, which reads as "unknown" and does not force a rebuild.
    recipe: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    # When this row's CONTENTS were last chosen. Distinct from `created_at` below, which is stamped on
    # every run because a carried-forward row is re-persisted each time: that one says "last
    # delivered", this one says "last decided". The idle hold (`rows.cadence.held_for_idle`) measures both
    # the row's age and "have they watched anything since" against it, so a stamp that moved with
    # delivery would make the ceiling unreachable. NULL on picks written before 0086 — read as
    # "unknown", which falls back to the plain refresh cadence.
    built_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, default=None)
    # The watch this pick's `{top_seed}` row was built from (`Pick.lead_seed_*`). It names a row whose
    # picks carry no seed and tells the next run whether that watch has moved on (issue #133). NULL on
    # rows that name no seed and on picks written before 0093 — read as "unknown".
    lead_seed_tmdb_id: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    lead_seed_title: Mapped[str | None] = mapped_column(String(512), nullable=True, default=None)
    # Both indexed: the effectiveness report is windowed, so every aggregate on it filters by one of
    # these two, over the largest table in this schema (retention prunes it, but only by whole runs).
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, index=True)
    watched_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, index=True)  # hit-rate
    # When they finished it, as opposed to merely starting it. `watched_at` is Plex's binary flag,
    # which for a SERIES flips on the first finished episode — so one episode of a 60-episode show
    # has always scored identically to a whole film, and 87% of this server's credited show picks
    # were people who had not finished the series (measured 2026-08-16: 21 of 158 finished).
    #
    # A movie has no middle state, so this is stamped with the same value as `watched_at`. A series
    # gets it only once every episode is watched — the wording the user page already uses. It is
    # deliberately NOT the engine's "already seen" bar: that one is `min(80%, max(3, 15%))` episodes
    # (`rows.watched.watched_titles`), which answers "engaged enough not to re-recommend?", a different
    # question from "did they finish it?". Two thresholds, on purpose.
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True, index=True)
    # The furthest they got, 0-100, from `watch_sessions`. Denormalised so the report does not join
    # sessions on every read, and NULL where we never saw a live session — which is not 0%: "we did
    # not watch them watch it" and "they bailed immediately" are different facts.
    max_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)

    @property
    def source_list(self) -> list[str]:
        """The source ids in `sources`; empty when none were recorded."""
        return [source for source in (self.sources or "").split(",") if source]


class RestrictionSnapshotRow(Base):
    __tablename__ = "restriction_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # RESTRICT, and this is the one that must never become a cascade: these are the person's share
    # filters as they were BEFORE Shortlist, and uninstall reads them (plex-safety rule 2).
    # There is no second copy anywhere. See User's cascade policy.
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    taken_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    reason: Mapped[str] = mapped_column(String(32), default="initial")  # only "initial" is written
    filters_before: Mapped[dict] = mapped_column(JSON, default=dict)
    #: Always `{}` and never read: it does not say the person's filters were cleared. The column stays so that
    #: this table, the only copy of `filters_before`, is not altered for tidiness.
    filters_after: Mapped[dict] = mapped_column(JSON, default=dict)


class WatchStateSnapshot(Base):
    """One account's complete watch state, taken before a transfer changed it.

    The watching-account transfer MIRRORS: it un-marks whatever the source has not watched, so it is
    the only path in Shortlist that can remove someone's watch history. Rule 2 governs exactly this
    shape — snapshot before the first mutation, restore from the snapshot on undo — and it is here for
    the same reason it exists for share filters: there is no second copy anywhere, and Plex keeps no
    history of what a `viewCount` used to be.

    Restoring must put back the COUNTS and OFFSETS, not merely watched/unwatched. Re-marking a
    rewatched film once, or re-marking a part-watched episode as finished, produces a third state that
    never existed on either account — which is worse than not restoring at all, because it looks like
    it worked.

    `state` is a compact list of `[rating_key, view_count, view_offset_ms, media_type,
    show_rating_key]`, not a dict of objects: a heavy account runs to ~11,000 leaves and this row is
    read whole or not at all. The fifth element is what lets a restore tell a show it has emptied from
    one it still holds episodes of — rows written before it exists carry four, and `undo_transfer`
    withholds show clearing entirely for any snapshot that is not uniformly five.
    """

    __tablename__ = "watch_state_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # RESTRICT, for the same reason as `restriction_snapshots`: this is the only record of what the
    # account looked like before we touched it. See User's cascade policy.
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), index=True)
    taken_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    #: Which job wrote it, so an undo restores the snapshot for THAT transfer rather than the newest.
    job_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    #: Set when this snapshot has been restored, so an undo cannot silently run twice and a second
    #: press reports "already restored" rather than replaying against a state it no longer describes.
    restored_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    #: Whether the read behind this snapshot saw every library. False means a library 403'd, so the
    #: snapshot describes LESS than the account held — and since the restore is a mirror of it, acting
    #: on one would un-mark every watch it never recorded. `undo_transfer` refuses instead.
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=text("1"))
    state: Mapped[list] = mapped_column(JSON, default=list)


class RowDeliverySnapshot(Base):
    """Confirmed row contents and audience, independent of disposable run logs.

    Intervals are half open: delivered_at <= play < ended_at. The current interval survives
    retention indefinitely; removing a collection closes it without inventing new contents.
    Personal pick IDs are references to the retained impact ledger, validated by readers.
    """

    __tablename__ = "row_delivery_snapshots"
    __table_args__ = (
        Index("ix_row_delivery_identity_time", "user_slug", "collection_slug", "library_key", "delivered_at"),
        # The current rows are `ended_at IS NULL`, among a table that is mostly ended ones.
        Index("ix_row_delivery_current", "ended_at", "user_id"),
        # When a shared row last delivered, without reading the titles of every snapshot.
        Index("ix_row_delivery_shared", "shared", "collection_slug", "source_key", "delivered_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_key: Mapped[str] = mapped_column(String(255), unique=True)
    collection_slug: Mapped[str] = mapped_column(String(255))
    user_slug: Mapped[str] = mapped_column(String(255))
    library_key: Mapped[str] = mapped_column(String(64))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), nullable=True)
    shared: Mapped[bool] = mapped_column(Boolean, default=False)
    rating_key: Mapped[int] = mapped_column(Integer)
    delivered_at: Mapped[datetime] = mapped_column(UtcDateTime)
    ended_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    picks: Mapped[list] = mapped_column(JSON, default=list)
    audience: Mapped[list | None] = mapped_column(JSON, nullable=True)
    muted: Mapped[list] = mapped_column(JSON, default=list)


class Delivery(Base):
    """Which Plex collection Shortlist built for one (row, user, library) — the delivery ledger.

    Answers the one question nothing else in the schema can: *which object on the server is this
    row, for this person, in this library?* Every reconcile needs it, and every other way of asking
    is a guess:

    * **By title from the row's template** — works for a static, `{library_name}` or `{user}` name,
      and cannot work for `{top_seed}`, which renders differently every single run.
    * **By the last run's breakdown** — what this replaced. Rows have their own crons, so the latest
      run is routinely scoped to ONE row; delete row B the morning after row A ran and there was
      nothing to find. `DELETE /api/runs` erased it outright while claiming to change nothing on Plex.

    Keyed by SLUG, not by foreign key, deliberately: the row it describes is usually being deleted
    when this is read, and a cascade would take the ledger with it. Rows are upserted per delivery and
    swept when their collection is removed, so the table stays the size of "collections that exist".
    """

    __tablename__ = "deliveries"

    # (row, user, library) is the identity — one collection per row per person per library.
    collection_slug: Mapped[str] = mapped_column(String(255), primary_key=True)
    user_slug: Mapped[str] = mapped_column(String(255), primary_key=True)
    library_key: Mapped[str] = mapped_column(String(32), primary_key=True)
    rating_key: Mapped[int] = mapped_column(Integer, index=True)
    # The title as delivered, marker-stripped. NOT an addressing key — `rating_key` is the only thing
    # read back — it is here so the ledger is legible in an audit ("which row was this?") without
    # joining anything. Deliberately not used as a fallback: a title match is exactly the mechanism
    # this table replaced, and having two answers would hide which one was wrong.
    # It IS read as a CLAIM, though: `collection_reconcile._claimed_titles` uses a `{top_seed}` row's
    # recorded title to stop ANOTHER row's removal, rename or poster reset matching it in that library
    # (issue #121). It narrows a match and never selects a collection — but blanking it drops that guard.
    title: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    # What Shortlist last wrote to this collection's summary and sort title; NULL = nothing (issue #120).
    # Clearing a row's field hands a value back only while Plex still holds exactly this, so a value a
    # person or another tool put there since is never wiped.
    summary_written: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    title_sort_written: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # The season this collection's films were last chosen for, ``slug@anchor`` (`RowSeason.built_for`); "" for
    # a row that was not seasonal. NULL = delivered before this was recorded (#137 C-1). A seasonal row's
    # collection built for another season is kept hidden rather than promoted.
    season: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class CacheRow(Base):
    __tablename__ = "caches"

    kind: Mapped[str] = mapped_column(String(32), primary_key=True)  # tmdb | trakt | library_index
    key: Mapped[str] = mapped_column(String(512), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON, default=dict)
    expires_at: Mapped[float] = mapped_column(Float)  # unix timestamp


class WatchedTitle(Base):
    """One title a person has watched, as Plex last reported it.

    The watched set drives every recommendation and the dashboard's hit rate, and the pages that show it must
    work while Plex is down, so they read it from here. Every sync and every run reads each library in FULL and
    writes the result here, so an un-watch lands on the next one. `WatchCache` decides when a title the read
    did not return may be deleted.
    """

    __tablename__ = "watched_titles"
    __table_args__ = (
        UniqueConstraint("user_id", "section_key", "rating_key", name="uq_watched_title"),
        Index("ix_watched_titles_user_viewed", "user_id", "viewed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # CASCADE: this is a cache of what the PMS already knows. See User's cascade policy.
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    section_key: Mapped[str] = mapped_column(String(64))
    # The library's DISPLAY name ("4K Movies"), beside the stable key — the same pair `Pick` carries.
    # Stored rather than resolved on read because the name lives on the PMS, and the watched page is
    # deliberately a pure DB read: looking it up would make the page fail whenever Plex is down.
    # "" on rows written before 0087 and on any row whose sync did not know the name; the page shows
    # no library for those rather than a guess, and the next sync fills them in.
    library: Mapped[str] = mapped_column(String(255), default="", server_default=text("''"))
    # Plex's own id for the item in this library — the stable key within a section, and what the
    # upsert matches on.
    rating_key: Mapped[int] = mapped_column(Integer)
    tmdb_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    media_type: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(512), default="")
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    watch_count: Mapped[int] = mapped_column(Integer, default=1)
    # A show's finished fraction, straight from Plex (viewedLeafCount / leafCount) rather than
    # reconstructed from play counts — so a bulk-marked season counts correctly. NULL for movies and
    # for anything that reports no episode totals: 0 would read as "none of it watched", which is a
    # different claim from "there are no episodes to count".
    viewed_leaf_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    leaf_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    viewed_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    # When this watch REALLY happened, for a row transferred from another account. NULL for
    # everything Plex reported directly, which is almost every row.
    #
    # This exists because Plex cannot backdate a watch. Marking a title played is a scrobble, and a
    # scrobble is stamped `now` — so transferring an owner's history onto their new watching account
    # leaves the PMS believing 2,000 titles were all watched today. `viewed_at` then faithfully
    # records that lie on the next sync, and every seed the engine picks comes from a set with one
    # timestamp, i.e. an arbitrary order. Recommendations quietly become noise.
    #
    # So the transfer writes the true date HERE, and everything asking "how recently?" reads it first. It holds
    # while Plex's date is the copy's own write: `watching.cache._upsert` clears it when Plex reports a newer one.
    # A row whose two dates are equal is one Plex was never told of (versions 1.2 to 1.7 could copy without
    # scrobbling), which no read can return, so a sync never drops it.
    source_viewed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    # What THIS person rated the title in Plex, 0..10, or NULL if they never rated it — which is the
    # overwhelming majority (0.27% of watched rows carried one on a real 50-account server). NULL is
    # therefore the load-bearing value and must stay distinguishable from 0.0, an actual rating.
    #
    # Every sync reads each library in full and upserts the current `userRating`, so a rating lands on the
    # next one. A rating change does NOT move `lastViewedAt`, so a read that stopped at a cursor would miss one
    # on an older title.
    user_rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)

    @hybrid_property
    def true_viewed_at(self) -> datetime:
        """When this was really watched, on a row or in a query: copied history has it in `source_viewed_at`
        (see that column's comment), so `viewed_at` alone is the wrong answer to "how recently?"."""
        return self.source_viewed_at or self.viewed_at

    @true_viewed_at.inplace.expression
    @classmethod
    def _true_viewed_at_in_a_query(cls) -> ColumnElement[datetime]:
        return func.coalesce(cls.source_viewed_at, cls.viewed_at, type_=cls.viewed_at.type)


class WatchSyncState(Base):
    """When one (person, library) was last read into the watched-title cache.

    `last_full_at` is stamped by a read that proved it covered the whole library and `last_incremental_at`
    by one that could not (the name predates that). `cursor_viewed_at` is no longer read or written; dropping
    it needs a migration.
    """

    __tablename__ = "watch_sync_state"
    __table_args__ = (UniqueConstraint("user_id", "section_key", name="uq_watch_sync_state"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # CASCADE: this describes a cache, rebuilt by one full read. See User's cascade policy.
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    section_key: Mapped[str] = mapped_column(String(64))
    cursor_viewed_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    last_full_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    last_incremental_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    item_count: Mapped[int] = mapped_column(Integer, default=0)


class RunLogLine(Base):
    """One line of a run's activity feed, kept.

    Deliberately NOT the `events` table. `events` is the audit trail — "what changed on whose share
    at 03:31" (rule 10) — with its own retention and a scope-indexed query shape. This is narration:
    high-volume, per-stage, only ever read as one run's chronological feed. Merging them makes both
    queries worse and the retention rules contradictory.

    This used to live only in a bounded in-memory deque for the last 10 runs, wiped on restart, so
    opening any older run's log showed nothing at all.
    """

    __tablename__ = "run_log_lines"
    __table_args__ = (UniqueConstraint("run_id", "seq", name="uq_run_log_line_seq"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("runs.id", ondelete="CASCADE"), index=True)
    # Monotonic within a run. The client merges a seeded fetch with the live SSE tail, and a
    # timestamp is not unique enough to dedupe on — several lines land in the same millisecond.
    seq: Mapped[int] = mapped_column(Integer)
    ts: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    # The user slug, or "Shortlist" for the server-wide phases. Blank only on a line the run's own work
    # logged at WARNING/ERROR (`runs.log.capture_warnings`): a log record names no person.
    user_slug: Mapped[str] = mapped_column(String(255), default="")
    stage: Mapped[str] = mapped_column(String(64), default="")
    counts: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(String(1024), default="")
    level: Mapped[str] = mapped_column(String(8), default="info")


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, index=True)
    level: Mapped[str] = mapped_column(String(8), default="info")
    scope: Mapped[str] = mapped_column(String(64), index=True)  # e.g. run.user, privacy.sync, collection
    message: Mapped[dict] = mapped_column(JSON, default=dict)  # structured diff/audit payload


class RequestCandidate(Base):
    """A wanted-but-missing title in the approval inbox: surfaced by a run, awaiting the owner's call.

    One row per (tmdb_id, media_type): a title re-surfaced by a later run refreshes its demand and
    rating in place rather than duplicating. ``status`` is suggested (people are shown it, nobody asked:
    `services/requests/suggestions.py`), pending (waiting on the owner), sent (asked of Sonarr/Radarr), or
    rejected (dismissed — never re-queued, so a "no" can't nag every night).
    """

    __tablename__ = "request_candidates"
    __table_args__ = (
        UniqueConstraint("tmdb_id", "media_type", name="uq_request_candidate_title"),
        # Send and Reject name a request by id alone, so a removed one's id must never pass to another title.
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, index=True)
    media_type: Mapped[str] = mapped_column(String(16))  # movie | show
    title: Mapped[str] = mapped_column(String(512))
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    imdb_id: Mapped[str] = mapped_column(String(16), default="")  # "tt…" -> inbox deep-links to IMDb
    # TMDB's poster path ("/abc.jpg"), NOT a URL: the image host and size buckets are TMDB's to
    # change, so the UI builds the URL. Empty on pre-0044 rows and for titles TMDB has no art for —
    # the inbox draws a placeholder tile rather than a broken image.
    poster_path: Mapped[str] = mapped_column(String(255), default="", server_default=text("''"))
    # TMDB's synopsis, so the inbox can be triaged without opening a tab per unfamiliar title
    # (discussion #87). Text, not String(n): TMDB does not publish a length bound, and a truncated
    # synopsis is worse than a long one the UI clamps. Empty on pre-0071 rows and for titles TMDB has
    # no synopsis for — the inbox omits the paragraph rather than drawing an empty gap.
    overview: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    # Which ROW claimed this title, so an approval months later can resolve that row's Sonarr/Radarr
    # target. `why[].row` is the rendered name ("Because you watched Bluey") and carries the person's
    # display name and their own seed, so it identifies nothing stable. NULL on rows queued before
    # per-row settings existed; those fall back to the global config, which is what they were queued
    # under anyway.
    row_slug: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    rating: Mapped[float] = mapped_column(Float, default=0.0)  # on the chosen source (TMDB, or IMDb)
    vote_count: Mapped[int] = mapped_column(Integer, default=0)  # vote count on that same source
    # TMDB's `original_language` (ISO 639-1, lowercase), so the inbox can show WHICH language a title
    # held back by the language bar is in — otherwise "rating below the bar for other languages" names
    # a rule without naming the fact that triggered it. Empty on pre-0085 rows and on titles a
    # non-TMDB source surfaced; the inbox simply omits the chip.
    language: Mapped[str] = mapped_column(String(16), default="", server_default=text("''"))
    demand: Mapped[int] = mapped_column(Integer, default=1)  # distinct users whose picks wanted it
    tags: Mapped[list] = mapped_column(JSON, default=list)  # per-user/per-row tags to apply when sent
    wanters: Mapped[list] = mapped_column(JSON, default=list)  # usernames whose picks wanted it (the "who")
    # Full provenance: [{user, row, seed, source}] — which person, in which row, and why (the seed
    # "because you watched …") each request got here. Richer than `wanters`; drives the inbox detail.
    why: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    detail: Mapped[str] = mapped_column(String(512), default="")  # send outcome, or why it's queued
    # `detail` is a send that was attempted and failed, not a note on why nothing was sent: a note never replaces it.
    send_failed: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))
    # The arr's titleSlug, captured when the title is sent, so the inbox deep-links straight to its
    # Sonarr/Radarr page (Sonarr has only `/series/<slug>`, no id URL). None for titles queued/sent
    # before this was recorded — the inbox falls back to the arr's home page for those — and always
    # None on the Overseerr route, which addresses both media types by TMDB id and needs no slug.
    arr_slug: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # On Sonarr/Radarr's import-exclusion list (usually from a past delete): surfaced in the inbox so
    # the owner knows approving it is a no-op until they remove the exclusion in the Arr. On the
    # Overseerr route it carries the same fact from that instance's BLOCKLIST, which is what it calls
    # the same list — so the flag means "the app was told never to fetch this" on both routes.
    excluded: Mapped[bool] = mapped_column(Boolean, default=False)
    # Owner cleared this from the Sent log. The row STAYS `status="sent"` — a load-bearing tombstone
    # that stops a still-downloading title being re-requested (see delete_requests / persist_request_queue)
    # — so we hide it from the UI instead of deleting it. Excluded from the inbox list; engine unaffected.
    hidden: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    first_seen_run_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # which run first surfaced it
    # When this title was actually asked of Sonarr/Radarr. Stamped ONCE, when status flips to "sent".
    #
    # `updated_at` was used as a proxy and is wrong in both directions: it has `onupdate`, so clearing
    # an old title from the Sent log bumps it and pulls a months-old request into a recent window,
    # while an edit after the send pushes it out. The dashboard's "watched since sent" needs a
    # timestamp that means what it says. NULL on rows sent before this column existed — the report
    # falls back to `updated_at` for those, which is the best clock those rows have.
    sent_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, onupdate=utcnow)


class Job(Base):
    """One unit of background maintenance — a cleanup, a filter write, a sync check.

    Runs are NOT jobs: a run is a long, rich, user-facing operation with its own page, live progress,
    per-user results and a cancel button. A job is a short mechanical fix-up. They stay separate on
    purpose; what they share is that neither may write to Plex while the other is.

    The table exists so background work survives a restart. Before this, every maintenance action was
    a fire-and-forget executor call: if the container died — or Plex was simply down — the work was
    lost with no record and nothing ever retried it. A user disabled during a Plex outage kept their
    rows on Plex for ever, because no later run revisits a disabled user.
    """

    __tablename__ = "jobs"
    __table_args__ = (Index("uq_jobs_operation_effect", "operation_id", "effect_key", unique=True),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(48), index=True)
    # What the job needs to do its work — a user slug, a row slug, a set of account ids. Kept as
    # data, never as a closure, so a job is still runnable after the process that queued it is gone.
    payload: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    # An operation's owed work commits beside its configuration; null for existing job callers.
    operation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    effect_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # queued -> running -> done | failed. `running` at boot means the process died mid-job; startup
    # recovery requeues those (every job kind is written to be idempotent, so a partial replay is safe).
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True, server_default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default="3")
    # Human-readable one-liner for the Tools list ("Removed 2 rows for sarah"), set on completion.
    detail: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    error: Mapped[str | None] = mapped_column(Text, nullable=True)  # redacted (rule 9)
    result: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class WatchEvent(Base):
    """One play Plex's own history log recorded — who, what, and exactly when.

    The log (`/status/sessions/history/all`) is the signal Shortlist never read. It is server-side and
    deep (101,604 rows back to 2020-10-26 on a real server), it carries the plex.tv
    `accountID` rather than a display name, and `viewedAt>` filtering works on it — which the library
    read's equivalent does not. So it survives our downtime completely: whatever we miss is still
    there on the next sweep, with the right timestamps.

    It records COMPLETIONS, not starts. Verified against a live server: an episode being played at 73%
    with no `viewCount` had no entry. Starts live in :class:`WatchSession`.
    """

    __tablename__ = "watch_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: The plex.tv account id, deliberately NOT a FK to `users.id`: an event can arrive for an account
    #: with no user row yet, and dropping it would lose history the moment someone is invited.
    plex_account_id: Mapped[int] = mapped_column(Integer, index=True)
    #: The movie, or the EPISODE that was played.
    rating_key: Mapped[int] = mapped_column(Integer, index=True)
    #: The SHOW, for an episode — parsed out of `grandparentKey`'s path, because history entries carry
    #: no `grandparentRatingKey` attribute. This is what actually matches a pick: a pick for a series
    #: stores the show's key, and over 30 days of real history 46 of 78 matches were reachable ONLY
    #: through this column.
    show_rating_key: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    media_type: Mapped[str] = mapped_column(String(16))
    viewed_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
    source: Mapped[str] = mapped_column(String(16), default="history", server_default="history")
    #: Plex's own row id. Unique, because the log repeats itself — the same item for the same account
    #: seconds apart, and twice within one second on one device (both observed live). Deduping on this
    #: needs no time-window heuristic and cannot drop a genuine rewatch.
    history_key: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow, server_default=func.current_timestamp())


class SharedRowWatch(Base):
    """One person's outcome for one title on one SHARED row.

    The shared-row twin of the `watched_at`/`finished_at`/`max_percent` stamps on `picks`. A shared row
    is built once for the whole server and has no per-user pick row to stamp, so without this a title
    that lived only on a shared row credited nothing, and the feature quietly measured per-person rows
    only. See migration 0078 for why it is neither a `picks` row nor a field on `run_shared_rows`.

    Keyed by SLUG rather than by foreign key, like `deliveries` and for the same reason: the row this
    describes may be deleted while the watch remains true.
    """

    __tablename__ = "shared_row_watches"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"), primary_key=True)
    collection_slug: Mapped[str] = mapped_column(String(255), primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: Part of the key: TMDB ids are namespaced per type, so movie 1399 is not show 1399.
    media_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    title: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    # Same `UtcDateTime` type as the `picks` columns: `_recent_watches` sorts one list keyed from this column and
    # `picks.watched_at`, and `deleted_rows` takes min/max across this and `picks.created_at`.
    watched_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    #: Films only, same rule as `picks.max_percent` — an episode's progress is not the series'.
    max_percent: Mapped[int | None] = mapped_column(Integer, nullable=True)


class WatchSession(Base):
    """One playback session as it happened — the only place a PARTIAL watch exists.

    Plex publishes no partial-play API. The notification websocket pushes position
    (`PlaySessionStateNotification`: `sessionKey`, `ratingKey`, `viewOffset`, `state`) and nothing
    else — no user, no runtime — so this row is assembled: identity by resolving `session_key` against
    `/status/sessions` on the first PLAYING event, runtime from metadata, progress from `viewOffset`.
    That assembly is why Tautulli keeps its own database, and it is what we are doing here.

    Measured on a live server before this existed: events arrive per session about every 10s, roughly
    one a second across the whole server, and `viewOffset` advances 1:1 with wall clock. So state is
    held in memory and flushed on a throttle — a write per event would be a write per second to record
    that ten seconds passed.
    """

    __tablename__ = "watch_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plex_account_id: Mapped[int] = mapped_column(Integer, index=True)
    #: Plex's session key — unique only while the session is LIVE, and reused afterwards. The open
    #: session is the one with `ended_at IS NULL`, never "the newest row with this key".
    session_key: Mapped[str] = mapped_column(String(32), index=True)
    rating_key: Mapped[int] = mapped_column(Integer, index=True)
    show_rating_key: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    media_type: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(UtcDateTime, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(UtcDateTime)
    ended_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    max_offset_ms: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    #: NULL until the runtime is known. A percentage of an unknown runtime is worse than none.
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: stopped | timeout | replaced | orphaned (a restart left it open; closed at boot at its last
    #: sighting, kept apart from a real timeout). `timeout` is recorded rather than dressed up as a stop: a client
    #: that crashes or drops off the network never sends one, which is why Tautulli schedules a
    #: force-stop instead of waiting for it, and why we do too.
    end_reason: Mapped[str | None] = mapped_column(String(16), nullable=True)

    @property
    def percent(self) -> int | None:
        """How far they got, 0-100, or None when the runtime is unknown.

        Capped at 100: a re-scanned library or a bulk mark can leave an offset past the runtime, and
        `test_a_series_watched_beyond_its_episode_count_is_finished` records the same shape being
        observed live at 145%.
        """
        if not self.duration_ms:
            return None
        return min(100, round(100 * self.max_offset_ms / self.duration_ms))


class AgentRun(Base):
    """One attempt by the agent to make a row's list, kept so the owner can see what it looked up and spent."""

    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # NULL for a "Try it", which is about no saved row.
    collection_id: Mapped[int | None] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"), nullable=True)
    # NULL for a list made for everyone.
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    theme_id: Mapped[int | None] = mapped_column(ForeignKey("themes.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(16))  # running | ok | failed | capped
    cause: Mapped[str] = mapped_column(String(16))  # schedule | try | event | owner
    idea: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    steps: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    error: Mapped[str | None] = mapped_column(String(255), nullable=True)
    started_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class AiSimilarList(Base):
    """The AI's "if you loved this" list for one title, saved so it is paid for once and reused by everyone."""

    __tablename__ = "ai_similar_lists"
    __table_args__ = (UniqueConstraint("tmdb_id", "media", name="uq_ai_similar_list_title"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer)
    media: Mapped[str] = mapped_column(String(16))  # movie | show
    model: Mapped[str] = mapped_column(String(128), default="", server_default=text("''"))
    titles: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")  # [{"tmdb_id", "media", "reason"}]
    tokens: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    made_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class Suggestion(Base):
    """A change to the rows offered to the owner. Declined ones are kept so they are not offered again at once."""

    __tablename__ = "suggestions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    # NULL for a suggestion about a row that does not exist yet.
    collection_id: Mapped[int | None] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"), nullable=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    title: Mapped[str] = mapped_column(String(255), default="", server_default=text("''"))
    reason: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    status: Mapped[str] = mapped_column(String(16), default="open", server_default="open")  # open | accepted | declined
    made_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class PickOffer(Base):
    """A missing title put in front of one person, so it is not offered to them again too soon."""

    __tablename__ = "pick_offers"
    __table_args__ = (Index("ix_pick_offers_user_title", "user_id", "tmdb_id", "media"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    tmdb_id: Mapped[int] = mapped_column(Integer)
    media: Mapped[str] = mapped_column(String(16))  # movie | show
    title: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    channel: Mapped[str] = mapped_column(String(16))  # email | trailer
    reason: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    offered_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class RowRefresh(Base):
    """One early refresh of a row after a watch; the latest one is what the minimum gap is measured from."""

    __tablename__ = "row_refreshes"
    __table_args__ = (Index("ix_row_refreshes_target", "collection_id", "user_id", "at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"))
    # NULL for a shared row.
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    cause: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    status: Mapped[str] = mapped_column(String(16))
    added: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    removed: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


#: The `TrailerFile` states whose clip is on disk: "new" until Plex has matched it, then "ready".
TRAILER_ON_DISK = ("new", "ready")


class TrailerFile(Base):
    """A stand-in clip Shortlist wrote to disk. It may delete only files recorded here."""

    __tablename__ = "trailer_files"
    __table_args__ = (UniqueConstraint("tmdb_id", "media", name="uq_trailer_file_title"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tmdb_id: Mapped[int] = mapped_column(Integer)
    media: Mapped[str] = mapped_column(String(16))  # movie | show
    title: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    section_key: Mapped[str] = mapped_column(String(64))
    # The trailer folder it was written in, as Shortlist and as Plex see it, so changing the setting strands no clip.
    root: Mapped[str] = mapped_column(String(1024), default="", server_default=text("''"))
    plex_root: Mapped[str] = mapped_column(String(1024), default="", server_default=text("''"))
    # The title's own folder, below `root`.
    folder: Mapped[str] = mapped_column(String(512))
    rating_key: Mapped[int | None] = mapped_column(Integer, nullable=True)  # NULL until Plex has matched it
    # new | ready | leaving (deleted, but Plex may still list it) | gone | failed (Plex matched it to something else)
    # | later (not written, or not listed in time)
    state: Mapped[str] = mapped_column(String(16), default="new", server_default="new")
    made_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    last_used_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class TrailerPick(Base):
    """A title chosen for one person's trailer row. It stays until it has been offered for a while."""

    __tablename__ = "trailer_picks"
    __table_args__ = (UniqueConstraint("collection_id", "user_id", "tmdb_id", "media", name="uq_trailer_pick"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    tmdb_id: Mapped[int] = mapped_column(Integer)
    media: Mapped[str] = mapped_column(String(16))  # movie | show
    title: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reason: Mapped[str] = mapped_column(String(255), default="", server_default=text("''"))
    chosen_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class TrailerChoice(Base):
    """What the AI last picked for one person's trailer row, best first. The row is filled from it until it runs out."""

    __tablename__ = "trailer_choices"
    __table_args__ = (UniqueConstraint("collection_id", "user_id", name="uq_trailer_choice"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("collections.id", ondelete="CASCADE"))
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    recency: Mapped[float] = mapped_column(Float)  # the row's lean on release date the AI was told
    titles: Mapped[list] = mapped_column(JSON, default=list)  # [media, tmdb id, reason]
    # The row was filled without the AI, so the next pass chooses all of it again from these.
    whole_row: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    chosen_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)


class WatchlistTitle(Base):
    """A title on one person's Plex Watchlist, as last read."""

    __tablename__ = "watchlist_titles"
    __table_args__ = (UniqueConstraint("user_id", "tmdb_id", "media", name="uq_watchlist_title"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    tmdb_id: Mapped[int] = mapped_column(Integer)
    media: Mapped[str] = mapped_column(String(16))  # movie | show
    title: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    first_seen_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    gone_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    # Already listed when watchlist requests were switched on: such a title is never sent without the owner.
    before_switch: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Already listed the first time this person's list was read, so `first_seen_at` is not when they added it.
    already_listed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Whether a library has it (`services/requests/arrivals.py`): "" until looked up, "awaited", "arrived" until the
    # person is told, then "done". One a library had from the start goes straight to "done".
    arrival: Mapped[str] = mapped_column(String(8), default="", server_default=text("''"))
    # When it turned "arrived", and when the email about that was sent. None when none was.
    arrived_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    arrived_told_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    # When the email that says their request came in was sent, or was not needed.
    asked_told_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)


class MissingPick(Base):
    """A title one person's rows wanted that no library holds: the pool a missing-picks email chooses from."""

    __tablename__ = "missing_picks"
    __table_args__ = (UniqueConstraint("user_id", "tmdb_id", "media", name="uq_missing_pick"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    tmdb_id: Mapped[int] = mapped_column(Integer)
    media: Mapped[str] = mapped_column(String(16))  # movie | show
    title: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    year: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rating: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    votes: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    poster_path: Mapped[str] = mapped_column(String(255), default="", server_default=text("''"))
    overview: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    genres: Mapped[list] = mapped_column(JSON, default=list, server_default="[]")
    seed_title: Mapped[str] = mapped_column(String(512), default="", server_default=text("''"))
    score: Mapped[float] = mapped_column(Float, default=0.0, server_default="0")
    #: The row of theirs that found it, empty when only an AI did. A request for it goes where that row's requests go.
    row_slug: Mapped[str] = mapped_column(String(64), default="", server_default=text("''"))
    seen_at: Mapped[datetime] = mapped_column(UtcDateTime, default=utcnow)
    #: The Titles to ask for row an AI found it for, and when. Empty and NULL: only their rows found it.
    ai_row_slug: Mapped[str] = mapped_column(String(64), default="", server_default=text("''"))
    ai_found_at: Mapped[datetime | None] = mapped_column(UtcDateTime, nullable=True)
    #: The original language of a title an AI found, as TMDB has it. Empty for a title only their rows found.
    language: Mapped[str] = mapped_column(String(8), default="", server_default=text("''"))


# Register extension tables on the shared metadata used by migrations and test schemas.
from shortlist.server.assistant_auth import models as _assistant_auth_models  # noqa: E402,F401
from shortlist.server.db import assistant_models as _assistant_models  # noqa: E402,F401
