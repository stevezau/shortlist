"""JSON shapes rendered by more than one router.

Anything two routers render belongs here, so that neither imports the other's private helpers.
"""

from __future__ import annotations

from shortlist.engine.models import UserType
from shortlist.server.db.models import PickRow, User, iso_utc
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.people import names


class UserPickOut(PassthroughModel):
    """One delivered pick as the person pages show it."""

    # Response shape of pick_dict. Not named PickOut: the run detail publishes its own narrower PickOut
    # (api/schemas_runs.py), and two models with one name make FastAPI use fully qualified schema names for both.

    rank: int
    title: str
    reason: str
    #: The item's Plex ratingKey, which `GET /api/picks/{rating_key}/poster` serves the artwork for.
    #: `0` means the pipeline never matched the title to a library item, and the SPA renders a
    #: placeholder tile rather than asking Plex about it.
    rating_key: int
    media_type: str
    collection_slug: str
    library: str
    section_key: str
    seed_title: str | None
    sources: list[str]
    affinity: float
    year: int | None
    rating: float | None


class CalledNameOut(PassthroughModel):
    name: str
    source: str  # "shown_name" | "nickname" | "tautulli" | "username"
    order: list[str]  # the sources in use there, first filled wins


class CalledOut(PassthroughModel):
    screens: CalledNameOut
    rows: CalledNameOut
    emails: CalledNameOut


class UserOut(PassthroughModel):
    """One person."""

    # Response shape of user_dict.

    id: int
    plex_account_id: int
    username: str
    slug: str
    nickname: str
    friendly_name: str
    display_name: str
    avatar_url: str
    #: The engine's own enum rather than a Literal repeated here: `users.user_type` is only ever
    #: written from `UserType`, so the two can never drift apart. It is a `StrEnum`, so the payload is
    #: still the plain word ("shared") the SPA already reads.
    user_type: UserType
    restricted: bool
    restriction_profile: str
    enabled: bool
    manage_sharing: bool
    email_picks: bool | None  # missing picks email: null follows who gets it, true chosen, false never
    email_address: str  # where their email goes instead of the Plex address; "" for the Plex one
    shown_name: str  # the name they see on rows and in emails; "" leaves it to the two settings
    called: CalledOut  # worked out by `services/people/names`
    cold_start: bool
    request_tag: str
    requested_by_tag: str
    seerr_user_id: int
    # Free-form JSON, deliberately left untyped here: which keys exist varies by DATA, not by branch
    # (`history_depth` appears after the first watch sync, `paused` only once someone is paused), and
    # a model with defaults would INVENT the absent ones into every payload. `UserPrefs` in
    # `api/users.py` is the shape a client may WRITE; what is stored is whatever an install accrued.
    prefs: dict
    history_depth: int
    last_run_at: str | None
    picks_watched_30d: int | None
    last_pick_watched_at: str | None
    unhidden_rows: int
    departed: bool


def run_pick_dict(pick: PickRow) -> dict:
    """One delivered pick from the picks table, in the run page's shape."""
    return {
        "rank": pick.rank,
        "title": pick.title,
        "reason": pick.reason,
        # What the poster proxy is keyed on. Non-null in the column, but `picker.py` stores
        # `c.rating_key or 0`, so `0` is a real value meaning "never matched to a library item".
        "rating_key": pick.rating_key or 0,
        "seed_title": pick.seed_title,
        # Provenance: which source(s) surfaced it, and how strongly they vouched. Blank/1.0 on rows
        # written before 0035, which the UI renders as "not recorded" rather than "a perfect match".
        "sources": pick.source_list,
        "affinity": pick.affinity,
        # Release year and the TMDB score recorded at pick time. Both are null on rows written
        # before they were stored, and `year` is legitimately null on a cold-start pick, which comes
        # from the library's top-rated list rather than from a TMDB candidate.
        "year": pick.year,
        "rating": pick.rating,
    }


def stored_pick_dict(pick: dict) -> dict:
    """A pick kept as JSON (a shared row's, or a dry run's) in the run page's shape.

    Normalized on read: nothing in the database enforces `PickOut`'s shape on a JSON column, and a blob
    missing one key would fail response validation and 500 the whole run page.
    """
    return {
        "rank": pick.get("rank", 0),
        "title": pick.get("title", ""),
        "reason": pick.get("reason") or "",
        # 0 when the run stored none: the SPA reads that as "no artwork to ask for".
        "rating_key": pick.get("rating_key") or 0,
        "seed_title": pick.get("seed_title"),
        "sources": list(pick.get("sources") or []),
        "affinity": pick.get("affinity", 1.0),
        "year": pick.get("year"),
        "rating": pick.get("rating"),
    }


def pick_dict(pick: PickRow) -> dict:
    """One delivered pick, as the Users and per-user-rows pages render it.

    Args:
        pick: The stored pick row.

    Returns:
        The run page's fields plus the pick's media type and row/library placement.
    """
    return {
        **run_pick_dict(pick),
        "media_type": pick.media_type,
        "collection_slug": pick.collection_slug,
        "library": pick.library or "",
        "section_key": pick.section_key or "",
    }


def user_dict(
    user: User,
    history_depth: int,
    last_run_at,
    picks_watched_30d: int | None,
    last_pick_watched_at,
    unhidden_rows: int = 0,
    *,
    name_choices: tuple[str, str],
) -> dict:
    """One person, as the Users list and the user-detail page render them.

    Args:
        user: The user row.
        history_depth: How many distinct watched titles we last read for them.
        last_run_at: When the most recent run that included them finished, or None.
        picks_watched_30d: Distinct picked titles they watched in the last 30 days, or None with no picks yet.
        last_pick_watched_at: When they last watched any pick, all time, or None.
        name_choices: The saved ``row.user_name`` and ``email.user_name``.
        unhidden_rows: How many of OTHER people's rows the last run measured this account as able to
            see. Non-zero only for an account Plex refuses a hide-list for; 0 both when there is
            nothing to see and when no run has measured yet, because the UI must not render an
            unmeasured account as an exposed one.

    Returns:
        The serialized user.
    """
    return {
        "id": user.id,
        "plex_account_id": user.plex_account_id,
        "username": user.username,
        "slug": user.slug,
        "nickname": user.nickname or "",
        # What Tautulli calls them, when it has its own name for them — the default a blank
        # nickname falls back to, shown in the UI so the field's placeholder can be honest.
        "friendly_name": user.friendly_name or "",
        "display_name": user.display_name,
        "avatar_url": user.avatar_url,
        "user_type": user.user_type,
        "restricted": user.restricted,
        # "" when no parental preset is set. A managed account WITHOUT one is an ordinary user that
        # gets rows and privacy filters; one WITH a preset usually sees no collections and Plex refuses
        # to filter it either way. The UI needs the difference to say anything true (#20).
        "restriction_profile": user.restriction_profile or "",
        "enabled": user.enabled,
        # False = the owner asked Shortlist to leave this account's Plex sharing settings alone. Not a
        # variant of `enabled`: that decides whether they get a row, this decides whether we touch
        # their share filters, and an account can be on with its sharing untouched.
        "manage_sharing": user.manage_sharing,
        "email_picks": user.email_picks,
        "email_address": user.email_address or "",
        "shown_name": user.shown_name or "",
        "called": names.called(user, *name_choices),
        "cold_start": user.cold_start,
        "request_tag": user.request_tag or "",
        "requested_by_tag": user.requested_by_tag or "",
        "seerr_user_id": user.seerr_user_id or 0,
        "prefs": user.prefs or {},
        "history_depth": history_depth,
        "last_run_at": iso_utc(last_run_at),
        "picks_watched_30d": picks_watched_30d,
        "last_pick_watched_at": iso_utc(last_pick_watched_at),
        "unhidden_rows": unhidden_rows,
        # Plex no longer lists this account. Distinct from `enabled=False`, which the owner also sets
        # by hand — without the difference the list cannot explain why somebody is switched off, nor
        # offer the Remove that only makes sense for someone who has actually gone.
        "departed": user.departed_at is not None,
    }
